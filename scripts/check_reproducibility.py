#!/usr/bin/env python3
"""Offline reproducibility check for the public examples and release artifacts.

The check copies tracked files into two clean synthetic directories, runs the
public examples, builds the sdist and wheel through the declared PEP 517
backend, installs the wheel into fresh virtual environments, and compares the
observable outputs.  It intentionally uses canonical archive digests: gzip/tar
timestamps and ownership are known volatile packaging metadata, while ordered
member names, types, modes, link targets, and content are compared exactly.
"""

from __future__ import annotations

import hashlib
import json
import os
import platform
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import tomllib
import zipfile
import zlib
from pathlib import Path
from typing import Any, Callable


CONTROLLED_ENV = {
    "LC_ALL": "C",
    "PYTHONDONTWRITEBYTECODE": "1",
    "PYTHONHASHSEED": "0",
    "PYTHONNOUSERSITE": "1",
    "SOURCE_DATE_EPOCH": "0",
    "TZ": "UTC",
}

PASSTHROUGH_ENV = (
    "PATH",
    "HOME",
    "TMPDIR",
    "TEMP",
    "TMP",
    "SystemRoot",
    "ComSpec",
    "PATHEXT",
    "USERPROFILE",
)

MINIMUM_SETUPTOOLS_MAJOR = 70
EXAMPLE_COMMANDS = (
    ("demo", "demo.py --dry-run (controlled Python)"),
    ("monitor", "monitor.py --once (controlled Python)"),
    ("installed_demo", "supervisor-demo (installed wheel)"),
)
SDIST_COMPARISON_SCOPE = (
    "ordered member names, types, modes, link targets, sizes, and content SHA-256; "
    "gzip/tar timestamps and ownership are excluded"
)
WHEEL_COMPARISON_SCOPE = (
    "ordered member names, types, modes, compression metadata, sizes, and content SHA-256; "
    "zip timestamps are excluded"
)

BUILD_SNIPPET = """
import os
from setuptools import build_meta as backend
os.makedirs("dist", exist_ok=True)
print(backend.build_sdist("dist"))
print(backend.build_wheel("dist"))
"""


class CheckError(RuntimeError):
    """Raised when the reproducibility check cannot complete."""


def sha256_bytes(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def sha256_file(path: Path) -> str:
    return sha256_bytes(path.read_bytes())


def digest_entries(entries: list[dict[str, Any]]) -> str:
    encoded = json.dumps(entries, ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return sha256_bytes(encoded)


def canonical_tar_digest(path: Path) -> tuple[str, list[dict[str, Any]]]:
    """Digest ordered tar members while excluding volatile time/owner metadata."""
    entries: list[dict[str, Any]] = []
    with tarfile.open(path, mode="r:*") as archive:
        for member in archive.getmembers():
            linkname = ""
            if member.isfile():
                kind = "file"
                extracted = archive.extractfile(member)
                if extracted is None:
                    raise CheckError(f"cannot read tar member {member.name!r}")
                payload = extracted.read()
            elif member.isdir():
                kind = "directory"
                payload = b""
            elif member.issym() or member.islnk():
                kind = "symlink" if member.issym() else "hardlink"
                linkname = member.linkname
                payload = member.linkname.encode("utf-8", "surrogateescape")
            else:
                raise CheckError(f"unsupported tar member type for {member.name!r}: {member.type!r}")

            entries.append({
                "linkname": linkname,
                "mode": member.mode & 0o7777,
                "name": member.name,
                "sha256": sha256_bytes(payload),
                "size": len(payload),
                "type": kind,
            })
    return digest_entries(entries), entries


def canonical_zip_digest(path: Path) -> tuple[str, list[dict[str, Any]]]:
    """Digest ordered zip members while excluding volatile timestamps."""
    entries: list[dict[str, Any]] = []
    with zipfile.ZipFile(path) as archive:
        for info in archive.infolist():
            payload = b"" if info.is_dir() else archive.read(info.filename)
            entries.append({
                "compress_type": info.compress_type,
                "create_system": info.create_system,
                "mode": (info.external_attr >> 16) & 0xFFFF,
                "name": info.filename,
                "sha256": sha256_bytes(payload),
                "size": len(payload),
                "type": "directory" if info.is_dir() else "file",
            })
    return digest_entries(entries), entries


def tar_file_map(path: Path) -> dict[str, bytes]:
    files: dict[str, bytes] = {}
    with tarfile.open(path, mode="r:*") as archive:
        for member in archive.getmembers():
            if member.isfile():
                extracted = archive.extractfile(member)
                if extracted is None:
                    raise CheckError(f"cannot read tar member {member.name!r}")
                files[member.name] = extracted.read()
    return files


def zip_file_map(path: Path) -> dict[str, bytes]:
    with zipfile.ZipFile(path) as archive:
        return {
            info.filename: archive.read(info.filename)
            for info in archive.infolist()
            if not info.is_dir()
        }


def select_one(files: dict[str, bytes], label: str, predicate: Callable[[str], bool]) -> bytes:
    matches = [name for name in files if predicate(name)]
    if len(matches) != 1:
        raise CheckError(f"expected exactly one {label}, found {len(matches)}")
    return files[matches[0]]


def selected_metadata_digest(
    files: dict[str, bytes],
    selectors: list[tuple[str, Callable[[str], bool]]],
) -> tuple[str, dict[str, str]]:
    selected: dict[str, str] = {}
    for label, predicate in selectors:
        selected[label] = sha256_bytes(select_one(files, label, predicate))
    return digest_entries([{"label": key, "sha256": selected[key]} for key in sorted(selected)]), selected


def is_root_sdist_member(name: str, filename: str) -> bool:
    return name.count("/") == 1 and name.endswith(f"/{filename}")


def is_egg_info_member(name: str, filename: str) -> bool:
    return ".egg-info/" in name and name.endswith(f"/{filename}")


SDIST_METADATA_SELECTORS = [
    ("PKG-INFO", lambda name: is_root_sdist_member(name, "PKG-INFO")),
    ("pyproject.toml", lambda name: is_root_sdist_member(name, "pyproject.toml")),
    ("setup.cfg", lambda name: is_root_sdist_member(name, "setup.cfg")),
    ("egg-info/SOURCES.txt", lambda name: is_egg_info_member(name, "SOURCES.txt")),
    ("egg-info/dependency_links.txt", lambda name: is_egg_info_member(name, "dependency_links.txt")),
    ("egg-info/entry_points.txt", lambda name: is_egg_info_member(name, "entry_points.txt")),
    ("egg-info/top_level.txt", lambda name: is_egg_info_member(name, "top_level.txt")),
]

WHEEL_METADATA_SELECTORS = [
    ("METADATA", lambda name: name.endswith(".dist-info/METADATA")),
    ("WHEEL", lambda name: name.endswith(".dist-info/WHEEL")),
    ("entry_points.txt", lambda name: name.endswith(".dist-info/entry_points.txt")),
    ("top_level.txt", lambda name: name.endswith(".dist-info/top_level.txt")),
    ("RECORD", lambda name: name.endswith(".dist-info/RECORD")),
]


def inspect_sdist(path: Path) -> dict[str, Any]:
    canonical, entries = canonical_tar_digest(path)
    metadata_digest, metadata = selected_metadata_digest(tar_file_map(path), SDIST_METADATA_SELECTORS)
    return {
        "canonical_sha256": canonical,
        "member_count": len(entries),
        "metadata": metadata,
        "metadata_sha256": metadata_digest,
        "name": path.name,
    }


def inspect_wheel(path: Path) -> dict[str, Any]:
    canonical, entries = canonical_zip_digest(path)
    metadata_digest, metadata = selected_metadata_digest(zip_file_map(path), WHEEL_METADATA_SELECTORS)
    return {
        "canonical_sha256": canonical,
        "member_count": len(entries),
        "metadata": metadata,
        "metadata_sha256": metadata_digest,
        "name": path.name,
        "raw_sha256": sha256_file(path),
    }


def build_controlled_env() -> dict[str, str]:
    """Build a minimal child environment without forwarding credentials."""
    env = {key: os.environ[key] for key in PASSTHROUGH_ENV if key in os.environ}
    env.update(CONTROLLED_ENV)
    return env


def run_capture(command: list[str], cwd: Path, env: dict[str, str]) -> bytes:
    completed = subprocess.run(
        command,
        cwd=cwd,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )
    if completed.returncode != 0:
        stderr = completed.stderr.decode("utf-8", "replace")[-4000:]
        stdout = completed.stdout.decode("utf-8", "replace")[-1000:]
        raise CheckError(
            f"command failed ({completed.returncode}): {command!r}\n"
            f"stdout tail:\n{stdout}\nstderr tail:\n{stderr}"
        )
    return completed.stdout


def git_output(root: Path, arguments: list[str]) -> str:
    completed = subprocess.run(
        ["git", *arguments],
        cwd=root,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )
    if completed.returncode != 0:
        raise CheckError(completed.stderr.decode("utf-8", "replace").strip())
    return completed.stdout.decode("utf-8", "replace").strip()


def copy_tracked_files(root: Path, destination: Path) -> int:
    root = root.resolve()
    completed = subprocess.run(
        ["git", "ls-files", "-z"],
        cwd=root,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )
    if completed.returncode != 0:
        raise CheckError(completed.stderr.decode("utf-8", "replace").strip())

    relative_names = [os.fsdecode(part) for part in completed.stdout.split(b"\0") if part]
    for relative_name in relative_names:
        source = root / relative_name
        target = destination / relative_name
        if source.is_symlink() or source.resolve() != source or not source.is_file():
            raise CheckError(f"tracked file is missing or not a regular file: {relative_name}")
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)
        os.chmod(target, stat.S_IMODE(source.stat().st_mode))
        os.utime(target, (0, 0))
    return len(relative_names)


def require_supported_setuptools() -> str:
    try:
        import setuptools
    except ImportError as exc:
        raise CheckError("setuptools is required to run the declared build backend") from exc
    version = getattr(setuptools, "__version__", "0")
    match = re.match(r"(\d+)", version)
    if match is None or int(match.group(1)) < MINIMUM_SETUPTOOLS_MAJOR:
        raise CheckError(
            f"pyproject.toml declares setuptools>=70; active setuptools is {version}. "
            "Use a controlled build environment satisfying the declared requirement."
        )
    return version


def build_release(copy: Path, env: dict[str, str]) -> tuple[Path, Path]:
    run_capture([sys.executable, "-c", BUILD_SNIPPET], copy, env)
    dist = copy / "dist"
    sdists = sorted(dist.glob("*.tar.gz"))
    wheels = sorted(dist.glob("*.whl"))
    if len(sdists) != 1 or len(wheels) != 1:
        raise CheckError(f"expected one sdist and one wheel, found {len(sdists)} and {len(wheels)}")
    return sdists[0], wheels[0]


def venv_python(venv_dir: Path) -> Path:
    candidates = [
        venv_dir / "bin" / "python",
        venv_dir / "Scripts" / "python.exe",
    ]
    for candidate in candidates:
        if candidate.exists():
            return candidate
    raise CheckError(f"cannot find Python in virtual environment {venv_dir}")


def console_script(venv_dir: Path) -> Path:
    candidates = [
        venv_dir / "bin" / "supervisor-demo",
        venv_dir / "Scripts" / "supervisor-demo.exe",
        venv_dir / "Scripts" / "supervisor-demo",
    ]
    for candidate in candidates:
        if candidate.exists():
            return candidate
    raise CheckError("installed console script supervisor-demo was not found")


def install_and_run_console_script(copy: Path, wheel: Path, env: dict[str, str]) -> bytes:
    venv_dir = copy / "install-venv"
    run_capture([sys.executable, "-m", "venv", str(venv_dir)], copy, env)
    python = venv_python(venv_dir)
    run_capture([
        str(python),
        "-m",
        "pip",
        "--isolated",
        "install",
        "--disable-pip-version-check",
        "--no-cache-dir",
        "--no-deps",
        str(wheel),
    ], copy, env)
    return run_capture([str(console_script(venv_dir))], copy, env)


def summarize_bytes(payload: bytes) -> dict[str, Any]:
    return {
        "bytes": len(payload),
        "lines": len(payload.splitlines()),
        "sha256": sha256_bytes(payload),
    }


def compare_examples(first: dict[str, bytes], second: dict[str, bytes]) -> dict[str, Any]:
    examples: dict[str, Any] = {}
    labels: dict[str, str] = {}
    for key, label in EXAMPLE_COMMANDS:
        first_summary = summarize_bytes(first[key])
        second_summary = summarize_bytes(second[key])
        examples[label] = {
            "copy_a": first_summary,
            "copy_b": second_summary,
            "match": first_summary == second_summary,
        }
        labels[key] = label
    examples[labels["installed_demo"]]["matches_source_demo"] = (
        first["installed_demo"] == first["demo"] and second["installed_demo"] == second["demo"]
    )
    return examples


def analyze_copy(root: Path, copy: Path, tracked_count: int) -> dict[str, Any]:
    copied = copy_tracked_files(root, copy)
    if copied != tracked_count:
        raise CheckError(f"copied {copied} tracked files, expected {tracked_count}")
    env = build_controlled_env()
    sdist, wheel = build_release(copy, env)
    demo = run_capture([sys.executable, "demo.py", "--dry-run"], copy, env)
    monitor = run_capture([sys.executable, "monitor.py", "--once"], copy, env)
    installed_demo = install_and_run_console_script(copy, wheel, env)
    return {
        "demo": demo,
        "installed_demo": installed_demo,
        "monitor": monitor,
        "sdist": inspect_sdist(sdist),
        "wheel": inspect_wheel(wheel),
    }


def artifact_matches(first: dict[str, Any], second: dict[str, Any], *, include_raw: bool) -> dict[str, bool]:
    matches = {
        "canonical_sha256": first["canonical_sha256"] == second["canonical_sha256"],
        "member_count": first["member_count"] == second["member_count"],
        "metadata_sha256": first["metadata_sha256"] == second["metadata_sha256"],
        "name": first["name"] == second["name"],
    }
    if include_raw:
        matches["raw_sha256"] = first["raw_sha256"] == second["raw_sha256"]
    return matches


def project_dependency_metadata(root: Path) -> dict[str, Any]:
    payload = (root / "pyproject.toml").read_bytes()
    parsed = tomllib.loads(payload.decode("utf-8"))
    project = parsed["project"]
    return {
        "build_system_requires": parsed["build-system"]["requires"],
        "project": {
            "dependencies": project.get("dependencies", []),
            "name": project["name"],
            "optional_dependencies": project.get("optional-dependencies", {}),
            "requires_python": project["requires-python"],
            "scripts": project.get("scripts", {}),
            "version": project["version"],
        },
        "pyproject_sha256": sha256_bytes(payload),
    }


def make_report(root: Path) -> tuple[dict[str, Any], bool]:
    setuptools_version = require_supported_setuptools()
    tracked_count = len(git_output(root, ["ls-files"]).splitlines())
    head = git_output(root, ["rev-parse", "HEAD"])
    dirty = bool(git_output(root, ["status", "--porcelain"]))

    with tempfile.TemporaryDirectory(prefix="supervisor-public-repro-") as temporary:
        temporary_root = Path(temporary)
        copies: dict[str, dict[str, Any]] = {}
        for label, directory in (("a", "a"), ("copy-b", "copy-b")):
            copy = temporary_root / directory
            copy.mkdir()
            copies[label] = analyze_copy(root, copy, tracked_count)

    first = copies["a"]
    second = copies["copy-b"]
    examples = compare_examples(first, second)

    sdist_matches = artifact_matches(first["sdist"], second["sdist"], include_raw=False)
    wheel_matches = artifact_matches(first["wheel"], second["wheel"], include_raw=True)
    installed_label = dict(EXAMPLE_COMMANDS)["installed_demo"]
    example_passed = all(item["match"] for item in examples.values()) and examples[installed_label]["matches_source_demo"]
    artifacts_passed = all(sdist_matches.values()) and all(wheel_matches.values())
    passed = example_passed and artifacts_passed

    report: dict[str, Any] = {
        "check": "supervisor-public-example-release-reproducibility",
        "schema": 1,
        "result": "PASS" if passed else "FAIL",
        "source": {
            "dirty": dirty,
            "head": head,
            "tracked_files": tracked_count,
        },
        "controlled_variables": dict(sorted(CONTROLLED_ENV.items())),
        "controlled_tools": {
            "build_frontend": "setuptools.build_meta direct PEP 517 hooks",
            "python": platform.python_version(),
            "setuptools": setuptools_version,
        },
        "environment": {
            "machine": platform.machine(),
            "platform": platform.platform(),
            "python_implementation": platform.python_implementation(),
            "zlib": zlib.ZLIB_VERSION,
        },
        "dependency_metadata": project_dependency_metadata(root),
        "examples": examples,
        "release_bundle": {
            "sdist": {
                "comparison_scope": SDIST_COMPARISON_SCOPE,
                "copy_a": first["sdist"],
                "copy_b": second["sdist"],
                "matches": sdist_matches,
            },
            "wheel": {
                "comparison_scope": WHEEL_COMPARISON_SCOPE,
                "copy_a": first["wheel"],
                "copy_b": second["wheel"],
                "matches": wheel_matches,
            },
        },
    }
    return report, passed


def main() -> int:
    os.umask(0o022)
    root = Path(__file__).resolve().parents[1]
    try:
        report, passed = make_report(root)
    except (CheckError, OSError, subprocess.SubprocessError) as exc:
        print(f"reproducibility check could not complete: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(report, ensure_ascii=True, indent=2, sort_keys=True))
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
