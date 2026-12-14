from __future__ import annotations

import gzip
import importlib.util
import io
import os
import tarfile
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "check_reproducibility.py"


def load_reproducibility_module():
    spec = importlib.util.spec_from_file_location("check_reproducibility", SCRIPT)
    if spec is None or spec.loader is None:
        raise AssertionError(f"cannot load {SCRIPT}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


repro = load_reproducibility_module()


def write_tarball(
    path: Path,
    rows: list[dict[str, object]],
    *,
    gzip_mtime: int,
    gzip_filename: str = "volatile-name.tar",
) -> None:
    with path.open("wb") as raw:
        with gzip.GzipFile(filename=gzip_filename, mode="wb", fileobj=raw, mtime=gzip_mtime) as gz:
            with tarfile.open(fileobj=gz, mode="w") as archive:
                for row in rows:
                    info = tarfile.TarInfo(str(row["name"]))
                    info.mtime = int(row.get("mtime", 1000))
                    info.uid = int(row.get("uid", 1000))
                    info.gid = int(row.get("gid", 1000))
                    info.uname = str(row.get("uname", "owner"))
                    info.gname = str(row.get("gname", "group"))
                    info.mode = int(row.get("mode", 0o644))
                    kind = str(row.get("kind", "file"))
                    if kind == "file":
                        payload = row.get("payload", b"")
                        assert isinstance(payload, bytes)
                        info.size = len(payload)
                        archive.addfile(info, io.BytesIO(payload))
                    elif kind == "dir":
                        info.type = tarfile.DIRTYPE
                        archive.addfile(info)
                    elif kind == "symlink":
                        info.type = tarfile.SYMTYPE
                        info.linkname = str(row["linkname"])
                        archive.addfile(info)
                    else:
                        raise AssertionError(f"unknown fixture kind {kind}")


def write_wheelish_zip(path: Path, rows: list[tuple[str, bytes, int]], timestamp: tuple[int, int, int, int, int, int]) -> None:
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name, payload, mode in rows:
            info = zipfile.ZipInfo(name, date_time=timestamp)
            info.external_attr = mode << 16
            archive.writestr(info, payload)


class CanonicalTarDigestTests(unittest.TestCase):
    def test_ignores_timestamp_ownership_and_gzip_wrapper_metadata(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            first = Path(tmp) / "first.tar.gz"
            second = Path(tmp) / "second.tar.gz"
            base_rows = [
                {"name": "pkg-1.0", "kind": "dir", "mode": 0o755},
                {"name": "pkg-1.0/unicode-å.txt", "payload": b"\x00\xff\n", "mtime": 10},
            ]
            changed_metadata = [
                {**row, "mtime": 9999, "uid": 0, "gid": 0, "uname": "", "gname": ""}
                for row in base_rows
            ]
            write_tarball(first, base_rows, gzip_mtime=10, gzip_filename="first-name.tar")
            write_tarball(second, changed_metadata, gzip_mtime=9999, gzip_filename="second-name.tar")

            self.assertEqual(repro.canonical_tar_digest(first)[0], repro.canonical_tar_digest(second)[0])

    def test_detects_content_mode_order_and_member_set_changes(self) -> None:
        rows = [
            {"name": "pkg/a.txt", "payload": b"a", "mode": 0o644},
            {"name": "pkg/b.txt", "payload": b"b", "mode": 0o644},
        ]
        variants = [
            [{**rows[0], "payload": b"changed"}, rows[1]],
            [{**rows[0], "mode": 0o755}, rows[1]],
            [rows[1], rows[0]],
            [rows[0]],
        ]
        with tempfile.TemporaryDirectory() as tmp:
            baseline = Path(tmp) / "baseline.tar.gz"
            write_tarball(baseline, rows, gzip_mtime=10)
            baseline_digest = repro.canonical_tar_digest(baseline)[0]
            for index, variant in enumerate(variants):
                candidate = Path(tmp) / f"variant-{index}.tar.gz"
                write_tarball(candidate, variant, gzip_mtime=10)
                with self.subTest(index=index):
                    self.assertNotEqual(baseline_digest, repro.canonical_tar_digest(candidate)[0])

    def test_detects_symlink_target_changes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            first = Path(tmp) / "first.tar.gz"
            second = Path(tmp) / "second.tar.gz"
            write_tarball(first, [{"name": "pkg/link", "kind": "symlink", "linkname": "target-a"}], gzip_mtime=10)
            write_tarball(second, [{"name": "pkg/link", "kind": "symlink", "linkname": "target-b"}], gzip_mtime=10)
            self.assertNotEqual(repro.canonical_tar_digest(first)[0], repro.canonical_tar_digest(second)[0])


class CanonicalZipDigestTests(unittest.TestCase):
    def test_ignores_zip_timestamps_but_detects_content_and_order(self) -> None:
        rows = [("pkg/a.txt", b"a", 0o644), ("pkg/b.txt", b"b", 0o644)]
        with tempfile.TemporaryDirectory() as tmp:
            first = Path(tmp) / "first.whl"
            second = Path(tmp) / "second.whl"
            changed = Path(tmp) / "changed.whl"
            reordered = Path(tmp) / "reordered.whl"
            write_wheelish_zip(first, rows, (1980, 1, 1, 0, 0, 0))
            write_wheelish_zip(second, rows, (2026, 12, 4, 0, 0, 0))
            write_wheelish_zip(changed, [("pkg/a.txt", b"changed", 0o644), rows[1]], (1980, 1, 1, 0, 0, 0))
            write_wheelish_zip(reordered, [rows[1], rows[0]], (1980, 1, 1, 0, 0, 0))

            self.assertEqual(repro.canonical_zip_digest(first)[0], repro.canonical_zip_digest(second)[0])
            self.assertNotEqual(repro.canonical_zip_digest(first)[0], repro.canonical_zip_digest(changed)[0])
            self.assertNotEqual(repro.canonical_zip_digest(first)[0], repro.canonical_zip_digest(reordered)[0])


class ExampleComparisonTests(unittest.TestCase):
    def test_installed_entrypoint_comparison_uses_matching_report_key(self) -> None:
        first = {"demo": b"demo\n", "monitor": b"monitor\n", "installed_demo": b"demo\n"}
        second = dict(first)
        report = repro.compare_examples(first, second)
        self.assertTrue(report["supervisor-demo (installed wheel)"]["match"])
        self.assertTrue(report["supervisor-demo (installed wheel)"]["matches_source_demo"])

    def test_reports_divergent_example_output(self) -> None:
        first = {"demo": b"demo\n", "monitor": b"monitor\n", "installed_demo": b"demo\n"}
        second = {"demo": b"changed\n", "monitor": b"monitor\n", "installed_demo": b"changed\n"}
        report = repro.compare_examples(first, second)
        self.assertFalse(report["demo.py --dry-run (controlled Python)"]["match"])
        self.assertTrue(report["monitor.py --once (controlled Python)"]["match"])


class MetadataSelectionTests(unittest.TestCase):
    def test_missing_or_duplicate_generated_metadata_fails_loudly(self) -> None:
        files = {
            "pkg-1.0/PKG-INFO": b"metadata",
            "pkg-1.0/src/pkg.egg-info/PKG-INFO": b"generated copy",
        }
        with self.assertRaises(repro.CheckError):
            repro.select_one(files, "root metadata", lambda name: name.endswith("missing"))
        with self.assertRaises(repro.CheckError):
            repro.select_one(files, "ambiguous metadata", lambda name: name.endswith("PKG-INFO"))

    def test_metadata_digest_detects_generated_metadata_change(self) -> None:
        selectors = [("METADATA", lambda name: name.endswith(".dist-info/METADATA"))]
        first = {"pkg-1.0.dist-info/METADATA": b"Metadata-Version: 2.1\n"}
        second = {"pkg-1.0.dist-info/METADATA": b"Metadata-Version: 2.4\n"}
        self.assertNotEqual(
            repro.selected_metadata_digest(first, selectors)[0],
            repro.selected_metadata_digest(second, selectors)[0],
        )


class ControlledEnvironmentTests(unittest.TestCase):
    def test_reproducibility_controls_are_fixed(self) -> None:
        self.assertEqual(repro.CONTROLLED_ENV["SOURCE_DATE_EPOCH"], "0")
        self.assertEqual(repro.CONTROLLED_ENV["TZ"], "UTC")
        self.assertEqual(repro.CONTROLLED_ENV["LC_ALL"], "C")
        self.assertEqual(repro.CONTROLLED_ENV["PYTHONHASHSEED"], "0")
        self.assertEqual(repro.CONTROLLED_ENV["PYTHONDONTWRITEBYTECODE"], "1")
        self.assertEqual(repro.CONTROLLED_ENV["PYTHONNOUSERSITE"], "1")

    def test_controlled_environment_does_not_forward_credentials(self) -> None:
        with mock.patch.dict(os.environ, {"PATH": "/usr/bin", "GH_TOKEN": "not-forwarded"}, clear=True):
            env = repro.build_controlled_env()
        self.assertEqual(env["PATH"], "/usr/bin")
        self.assertNotIn("GH_TOKEN", env)


class TrackedCopyTests(unittest.TestCase):
    def test_copies_regular_tracked_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "source"
            root.mkdir()
            destination = Path(tmp) / "output"
            (root / "regular.txt").write_bytes(b"synthetic")
            completed = mock.Mock(returncode=0, stdout=b"regular.txt\0")
            with mock.patch.object(repro.subprocess, "run", return_value=completed):
                self.assertEqual(repro.copy_tracked_files(root, destination), 1)
            self.assertEqual((destination / "regular.txt").read_bytes(), b"synthetic")

    def test_accepts_only_regular_tracked_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "source"
            root.mkdir()
            destination = Path(tmp) / "output"
            (root / "regular.txt").write_bytes(b"synthetic")
            try:
                (root / "link.txt").symlink_to("regular.txt")
            except (OSError, NotImplementedError):
                self.skipTest("symlinks are not available in this environment")
            completed = mock.Mock(returncode=0, stdout=b"link.txt\0")
            with mock.patch.object(repro.subprocess, "run", return_value=completed):
                with self.assertRaisesRegex(repro.CheckError, "not a regular file"):
                    repro.copy_tracked_files(root, destination)
            self.assertFalse(destination.exists())


if __name__ == "__main__":
    unittest.main()
