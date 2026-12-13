from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import tomllib
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import supervisor_public.monitor as monitor_module  # noqa: E402
from supervisor_public import demo_engine  # noqa: E402
from supervisor_public.monitor import render_monitor  # noqa: E402


def run_example(
    script: str,
    args: list[str],
    *,
    cwd: str | Path | None = None,
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(ROOT / script), *args],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )


def module_env() -> dict[str, str]:
    env = os.environ.copy()
    existing = env.get("PYTHONPATH")
    env["PYTHONPATH"] = str(ROOT / "src") + (os.pathsep + existing if existing else "")
    return env


class DemoEntrypointTests(unittest.TestCase):
    def test_demo_output_is_deterministic_and_dry_run_is_explicit_alias(self) -> None:
        plain = run_example("demo.py", [])
        dry_run = run_example("demo.py", ["--dry-run"])
        repeat = run_example("demo.py", ["--dry-run"])

        for result in (plain, dry_run, repeat):
            self.assertEqual(result.returncode, 0)
            self.assertEqual(result.stderr, "")
        self.assertEqual(plain.stdout, dry_run.stdout)
        self.assertEqual(dry_run.stdout, repeat.stdout)
        self.assertEqual(len(dry_run.stdout.splitlines()), 90)
        self.assertIn("Unexpected-exit retry ladder and attempt budget", dry_run.stdout)
        self.assertRegex(dry_run.stdout, r"scheduled-sync\s+transition:recovering->stopped")
        self.assertIn("SUPERVISOR PUBLIC  |  safe dry-run demonstration", dry_run.stdout)
        self.assertIn("No processes are spawned, no network is used and no external state is modified.", dry_run.stdout)
        self.assertIn("worker-alpha     stopped", dry_run.stdout)
        self.assertIn("worker-beta      stopped", dry_run.stdout)
        self.assertIn("scheduled-sync   stopped", dry_run.stdout)

    def test_demo_scenario_actually_exercises_unclean_shutdown_recovery(self) -> None:
        result = run_example("demo.py", ["--dry-run"])
        self.assertEqual(result.returncode, 0)
        self.assertIn("held 1 project(s) for reconciliation", result.stdout)
        self.assertIn("process absent; cleared for relaunch", result.stdout)
        self.assertNotIn("all projects in clean state; no recovery needed", result.stdout)

    def test_demo_entrypoint_runs_outside_checkout_cwd(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            result = run_example("demo.py", ["--dry-run"], cwd=temp_dir)
        self.assertEqual(result.returncode, 0)
        self.assertEqual(result.stderr, "")
        self.assertIn("SUPERVISOR PUBLIC", result.stdout)

    def test_wrapper_imports_have_no_example_side_effects(self) -> None:
        result = subprocess.run(
            [sys.executable, "-c", "import demo; import monitor"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        self.assertEqual(result.returncode, 0)
        self.assertEqual(result.stdout, "")
        self.assertEqual(result.stderr, "")

    def test_demo_module_entrypoint_matches_source_wrapper(self) -> None:
        wrapper = run_example("demo.py", ["--dry-run"])
        module = subprocess.run(
            [sys.executable, "-m", "supervisor_public.cli", "--dry-run"],
            env=module_env(),
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        self.assertEqual(module.returncode, 0)
        self.assertEqual(module.stderr, "")
        self.assertEqual(module.stdout, wrapper.stdout)

    def test_demo_rejects_unknown_arguments(self) -> None:
        result = run_example("demo.py", ["--unexpected"])
        self.assertEqual(result.returncode, 2)
        self.assertEqual(result.stdout, "")
        self.assertIn("unrecognized arguments: --unexpected", result.stderr)


class MonitorEntrypointTests(unittest.TestCase):
    def test_monitor_once_is_deterministic_and_matches_renderer(self) -> None:
        first = run_example("monitor.py", ["--once"])
        repeat = run_example("monitor.py", ["--once"])
        for result in (first, repeat):
            self.assertEqual(result.returncode, 0)
            self.assertEqual(result.stderr, "")
        self.assertEqual(first.stdout, repeat.stdout)
        self.assertEqual(first.stdout, render_monitor() + "\n")
        self.assertEqual(len(first.stdout.splitlines()), 26)
        self.assertEqual({len(line) for line in first.stdout.splitlines()}, {96})

    def test_monitor_entrypoint_runs_outside_checkout_cwd(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            result = run_example("monitor.py", ["--once"], cwd=temp_dir)
        self.assertEqual(result.returncode, 0)
        self.assertEqual(result.stderr, "")
        self.assertEqual(result.stdout, render_monitor() + "\n")

    def test_monitor_help_exits_instead_of_starting_refresh_loop(self) -> None:
        try:
            result = run_example("monitor.py", ["--help"])
        except subprocess.TimeoutExpired as exc:
            self.fail(f"monitor --help did not exit within 10 seconds: {exc}")
        self.assertEqual(result.returncode, 0)
        self.assertIn("usage:", result.stdout)
        self.assertIn("--once", result.stdout)
        self.assertEqual(result.stderr, "")

    def test_monitor_rejects_unknown_arguments(self) -> None:
        result = run_example("monitor.py", ["--once", "unexpected"])
        self.assertEqual(result.returncode, 2)
        self.assertEqual(result.stdout, "")
        self.assertIn("unrecognized arguments: unexpected", result.stderr)

    def test_monitor_module_entrypoint_matches_source_wrapper(self) -> None:
        wrapper = run_example("monitor.py", ["--once"])
        module = subprocess.run(
            [sys.executable, "-m", "supervisor_public.monitor", "--once"],
            env=module_env(),
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        self.assertEqual(module.returncode, 0)
        self.assertEqual(module.stderr, "")
        self.assertEqual(module.stdout, wrapper.stdout)

    def test_monitor_once_does_not_require_term_environment(self) -> None:
        env = os.environ.copy()
        env.pop("TERM", None)
        result = run_example("monitor.py", ["--once"], env=env)
        self.assertEqual(result.returncode, 0)
        self.assertEqual(result.stderr, "")
        self.assertIn("MONITOR ONLY", result.stdout)

    def test_refresh_loop_renders_once_when_sleep_is_interrupted(self) -> None:
        output = StringIO()
        with (
            mock.patch.object(monitor_module, "clear_screen") as clear_screen,
            mock.patch.object(monitor_module.time, "sleep", side_effect=KeyboardInterrupt),
            redirect_stdout(output),
        ):
            monitor_module.main([])
        clear_screen.assert_called_once_with()
        self.assertEqual(output.getvalue(), render_monitor() + "\n")

    def test_posix_clear_uses_terminal_control_without_spawning_shell(self) -> None:
        output = StringIO()
        with (
            mock.patch.object(monitor_module.os, "name", "posix"),
            mock.patch.object(monitor_module.os, "system") as system,
            redirect_stdout(output),
        ):
            monitor_module.clear_screen()
        system.assert_not_called()
        self.assertEqual(output.getvalue(), "\x1b[2J\x1b[H")

    def test_windows_clear_delegates_to_cls(self) -> None:
        with (
            mock.patch.object(monitor_module.os, "name", "nt"),
            mock.patch.object(monitor_module.os, "system") as system,
        ):
            monitor_module.clear_screen()
        system.assert_called_once_with("cls")


class ExampleConfigurationTests(unittest.TestCase):
    def test_generated_demo_configuration_matches_reference_shape(self) -> None:
        engine = demo_engine()
        projects = {project.name: project for project in engine.projects}

        self.assertEqual(list(projects), ["worker-alpha", "worker-beta", "scheduled-sync"])
        self.assertEqual(
            {
                name: (project.priority, project.weight, project.cooldown_seconds)
                for name, project in projects.items()
            },
            {
                "worker-alpha": (100, 1, 600),
                "worker-beta": (30, 2, 30),
                "scheduled-sync": (20, 2, 60),
            },
        )
        self.assertEqual(engine.capacity, 3)
        self.assertEqual(sum(project.weight for project in projects.values()), 5)
        self.assertLessEqual(max(project.weight for project in projects.values()), engine.capacity)
        self.assertGreater(sum(project.weight for project in projects.values()), engine.capacity)
        self.assertTrue(all(project.max_attempts == 3 for project in projects.values()))

        monitor_frame = render_monitor()
        for name in projects:
            with self.subTest(project=name):
                self.assertIn(name, monitor_frame)

    def test_generated_capacity_fixture_rejects_third_start(self) -> None:
        engine = demo_engine()
        started = [project.name for _ in range(2) if (project := engine.schedule()) is not None]
        self.assertEqual(started, ["worker-alpha", "worker-beta"])
        self.assertIsNone(engine.schedule())
        self.assertEqual(engine.running_weight, 3)
        self.assertTrue(any(
            event.project == "scheduled-sync" and event.reason ==
            "capacity exceeded: running_weight=3 project_weight=2 capacity=3"
            for event in engine.events
        ))

    def test_installed_demo_entry_point_is_declared(self) -> None:
        pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
        self.assertEqual(
            pyproject["project"]["scripts"]["supervisor-demo"],
            "supervisor_public.cli:main",
        )

    def test_reference_checklist_documents_entry_points_caveats_and_consolidation(self) -> None:
        checklist = (ROOT / "docs" / "example-reference.md").read_text(encoding="utf-8")
        for required in (
            "python demo.py --dry-run",
            "supervisor-demo --dry-run",
            "python monitor.py --once",
            "python monitor.py",
            "Windows",
            "python3",
            "capture_monitor.ps1",
            "compatibility shim",
            "release-bundle",
        ):
            self.assertIn(required, checklist)


if __name__ == "__main__":
    unittest.main()
