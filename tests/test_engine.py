from __future__ import annotations

import sys
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from supervisor_public import (  # noqa: E402
    HoldCause,
    PauseCause,
    Project,
    ProjectState,
    RunMode,
    demo_engine,
)


class SupervisorEngineTests(unittest.TestCase):
    def test_priority_and_capacity_prevent_start_storm(self) -> None:
        engine = demo_engine()
        first = engine.schedule()
        second = engine.schedule()
        self.assertEqual(first.name, "worker-alpha")
        self.assertEqual(second.name, "worker-beta")
        self.assertIsNone(engine.schedule())
        self.assertLessEqual(engine.running_weight, engine.capacity)

    def test_disconnect_pauses_without_marking_complete(self) -> None:
        engine = demo_engine()
        project = engine.schedule()
        engine.disconnect()
        self.assertEqual(project.state, ProjectState.PAUSED)
        self.assertNotEqual(project.state, ProjectState.STOPPED)

    def test_recovery_requires_explicit_release(self) -> None:
        engine = demo_engine()
        project = engine.schedule()
        engine.fail(project.name, repair_required=False)
        self.assertEqual(project.state, ProjectState.COOLDOWN)
        engine.release_cooldown(project.name)
        self.assertEqual(project.state, ProjectState.READY)

    def test_repair_required_is_not_auto_retried(self) -> None:
        engine = demo_engine()
        project = engine.schedule()
        engine.fail(project.name, repair_required=True)
        self.assertEqual(project.state, ProjectState.REPAIR_REQUIRED)
        next_project = engine.schedule()
        self.assertIsNotNone(next_project)
        self.assertNotEqual(next_project.name, project.name)

    def test_acknowledge_repair_clears_latch(self) -> None:
        engine = demo_engine()
        project = engine.schedule()
        engine.fail(project.name, repair_required=True)
        engine.acknowledge_repair(project.name)
        self.assertEqual(project.state, ProjectState.READY)
        self.assertEqual(project.attempts, 0)

    def test_attempt_budget_exhaustion(self) -> None:
        engine = demo_engine()
        project = engine.project("worker-alpha")
        project.attempts = project.max_attempts
        result = engine.schedule()
        self.assertIsNone(result)
        self.assertEqual(project.state, ProjectState.REPAIR_REQUIRED)

    def test_graceful_stop_transaction(self) -> None:
        engine = demo_engine()
        engine.schedule()
        engine.request_stop("worker-alpha")
        self.assertEqual(engine.project("worker-alpha").state, ProjectState.STOPPING)
        engine.confirm_stop("worker-alpha")
        self.assertEqual(engine.project("worker-alpha").state, ProjectState.STOPPED)

    def test_unclean_shutdown_recovery(self) -> None:
        engine = demo_engine()
        engine.schedule()
        engine.schedule()
        held = engine.recover_from_unclean_shutdown()
        self.assertIn("worker-alpha", held)
        self.assertIn("worker-beta", held)
        for name in held:
            engine.reconcile_recovering(name, alive=False)
        self.assertEqual(engine.project("worker-alpha").state, ProjectState.STOPPED)
        self.assertEqual(engine.project("worker-beta").state, ProjectState.STOPPED)

    def test_recovery_re_adopts_live_process(self) -> None:
        engine = demo_engine()
        engine.schedule()
        engine.recover_from_unclean_shutdown()
        engine.reconcile_recovering("worker-alpha", alive=True)
        self.assertEqual(engine.project("worker-alpha").state, ProjectState.RUNNING)

    def test_legal_transition_validation(self) -> None:
        engine = demo_engine()
        engine.schedule()
        with self.assertRaises(ValueError):
            engine._transition(
                engine.project("worker-alpha"),
                ProjectState.READY,
                "illegal jump from RUNNING directly to READY",
            )
        with self.assertRaises(ValueError):
            engine._transition(
                engine.project("worker-alpha"),
                ProjectState.STARTING,
                "illegal jump from RUNNING back to STARTING",
            )


class RunModeTests(unittest.TestCase):
    """The supervisor run mode (network_ready x automation_paused) is one
    declared state with validated transitions, not two loose booleans."""

    def test_operator_pause_blocks_scheduling(self) -> None:
        engine = demo_engine()
        engine.pause_automation()
        self.assertEqual(engine.run_mode, RunMode.OPERATOR_HOLD)
        self.assertTrue(engine.automation_paused)
        self.assertIsNone(engine.schedule())

    def test_operator_pause_parks_running_projects(self) -> None:
        engine = demo_engine()
        project = engine.schedule()
        engine.pause_automation()
        self.assertEqual(project.state, ProjectState.PAUSED)
        self.assertEqual(project.paused_by, {PauseCause.OPERATOR})

    def test_resume_automation_releases_projects(self) -> None:
        engine = demo_engine()
        project = engine.schedule()
        engine.pause_automation()
        engine.resume_automation()
        self.assertEqual(engine.run_mode, RunMode.NORMAL)
        self.assertEqual(project.state, ProjectState.READY)
        self.assertIsNotNone(engine.schedule())

    def test_recover_network_honors_operator_hold(self) -> None:
        # Regression: a network flap-and-recovery must not release a
        # project the operator parked.
        engine = demo_engine()
        project = engine.schedule()
        engine.pause_automation()
        engine.disconnect()
        self.assertEqual(engine.run_mode, RunMode.DUAL_HOLD)
        engine.recover_network()
        self.assertEqual(engine.run_mode, RunMode.OPERATOR_HOLD)
        self.assertTrue(engine.automation_paused)
        self.assertEqual(project.state, ProjectState.PAUSED)
        self.assertIsNone(engine.schedule())

    def test_operator_hold_stacks_over_network_pause(self) -> None:
        engine = demo_engine()
        project = engine.schedule()
        engine.disconnect()
        engine.pause_automation()
        self.assertEqual(engine.run_mode, RunMode.DUAL_HOLD)
        self.assertEqual(project.paused_by, {PauseCause.NETWORK, PauseCause.OPERATOR})
        engine.recover_network()
        self.assertEqual(project.state, ProjectState.PAUSED)
        self.assertIsNone(engine.schedule())
        engine.resume_automation()
        self.assertEqual(project.state, ProjectState.READY)
        self.assertIsNotNone(engine.schedule())

    def test_network_hold_stacks_over_operator_pause(self) -> None:
        engine = demo_engine()
        project = engine.schedule()
        engine.pause_automation()
        engine.disconnect()
        self.assertEqual(project.paused_by, {PauseCause.OPERATOR, PauseCause.NETWORK})
        engine.resume_automation()
        self.assertEqual(engine.run_mode, RunMode.NETWORK_HOLD)
        self.assertEqual(project.state, ProjectState.PAUSED)
        engine.recover_network()
        self.assertEqual(project.state, ProjectState.READY)

    def test_run_mode_rejects_illegal_transitions(self) -> None:
        engine = demo_engine()
        with self.assertRaises(ValueError):
            engine.recover_network()
        with self.assertRaises(ValueError):
            engine.resume_automation()
        engine.disconnect()
        with self.assertRaises(ValueError):
            engine.disconnect()
        with self.assertRaises(ValueError):
            engine.resume_automation()
        engine.recover_network()
        engine.pause_automation()
        with self.assertRaises(ValueError):
            engine.pause_automation()

    def test_run_mode_flags_are_derived_and_read_only(self) -> None:
        engine = demo_engine()
        self.assertTrue(engine.network_ready)
        self.assertFalse(engine.automation_paused)
        with self.assertRaises(AttributeError):
            engine.automation_paused = True
        with self.assertRaises(AttributeError):
            engine.network_ready = False
        engine.disconnect()
        self.assertFalse(engine.network_ready)
        self.assertFalse(engine.automation_paused)

    def test_unknown_run_mode_fails_loudly(self) -> None:
        engine = demo_engine()
        engine.run_mode = "bogus"
        with self.assertRaises(ValueError):
            engine.schedule()

    def test_paused_requires_recorded_cause(self) -> None:
        engine = demo_engine()
        project = engine.schedule()
        with self.assertRaises(ValueError):
            engine._transition(project, ProjectState.PAUSED, "no cause recorded")
        with self.assertRaises(ValueError):
            Project("p", priority=1, weight=1, state=ProjectState.PAUSED)


class AttemptBudgetTests(unittest.TestCase):
    def test_temporary_failures_spend_budget_until_latched(self) -> None:
        engine = demo_engine()
        project = engine.project("worker-alpha")
        for expected in (1, 2, 3):
            engine.schedule()
            engine.fail("worker-alpha", repair_required=False)
            self.assertEqual(project.attempts, expected)
            engine.release_cooldown("worker-alpha")
        engine.schedule()
        self.assertEqual(project.state, ProjectState.REPAIR_REQUIRED)

    def test_verified_completion_refills_budget(self) -> None:
        engine = demo_engine()
        engine.schedule()
        engine.fail("worker-alpha", repair_required=False)
        engine.release_cooldown("worker-alpha")
        engine.schedule()
        engine.complete("worker-alpha")
        self.assertEqual(engine.project("worker-alpha").attempts, 0)


class RetryLadderTests(unittest.TestCase):
    def crash(self, engine, ran_for: float) -> float:
        engine.schedule()
        wait = engine.unexpected_exit("worker-alpha", ran_for_seconds=ran_for)
        engine.release_cooldown("worker-alpha")
        return wait

    def test_ladder_climbs_then_falls_back_to_cooldown(self) -> None:
        engine = demo_engine()
        waits = [self.crash(engine, 10) for _ in range(6)]
        self.assertEqual(waits, [30, 60, 120, 300, 600, 600])

    def test_stable_run_starts_streak_over(self) -> None:
        engine = demo_engine()
        self.crash(engine, 10)
        self.crash(engine, 10)
        self.assertEqual(self.crash(engine, 3600), 30)

    def test_operator_repair_clears_streak(self) -> None:
        engine = demo_engine()
        self.crash(engine, 10)
        self.crash(engine, 10)
        engine.schedule()
        engine.fail("worker-alpha", repair_required=True)
        engine.acknowledge_repair("worker-alpha")
        self.assertEqual(self.crash(engine, 10), 30)

    def test_ladder_validation(self) -> None:
        with self.assertRaises(ValueError):
            Project("p", priority=1, weight=1, retry_ladder_seconds=(10, 5))
        with self.assertRaises(ValueError):
            Project("p", priority=1, weight=1, cooldown_seconds=30, retry_ladder_seconds=(10, 60))
        with self.assertRaises(ValueError):
            Project("p", priority=1, weight=1, attempts=4)


class WorkLivenessTests(unittest.TestCase):
    def test_restart_requires_boundary_clear_twice(self) -> None:
        engine = demo_engine()
        engine.schedule()
        self.assertEqual(engine.report_stall("worker-alpha", boundary_checks=(True,)), "deferred")
        self.assertEqual(engine.report_stall("worker-alpha", boundary_checks=(True, False)), "deferred")
        self.assertEqual(engine.project("worker-alpha").state, ProjectState.RUNNING)
        self.assertEqual(engine.report_stall("worker-alpha", boundary_checks=(True, True)), "restarting")
        self.assertEqual(engine.project("worker-alpha").state, ProjectState.STOPPING)

    def test_restart_policy_off_only_raises_attention(self) -> None:
        engine = demo_engine()
        engine.schedule()
        result = engine.report_stall("worker-alpha", boundary_checks=(True, True), restart_enabled=False)
        self.assertEqual(result, "attention")
        self.assertEqual(engine.project("worker-alpha").state, ProjectState.RUNNING)


class HoldTests(unittest.TestCase):
    def test_running_project_gets_verified_stop_then_hold(self) -> None:
        engine = demo_engine()
        engine.schedule()
        engine.apply_hold("worker-alpha", HoldCause.FLEET_OWNERSHIP)
        project = engine.project("worker-alpha")
        self.assertEqual(project.state, ProjectState.STOPPING)
        engine.confirm_stop("worker-alpha")
        self.assertEqual(project.state, ProjectState.HELD)
        self.assertIsNot(engine.schedule(), project)

    def test_idle_project_is_held_directly_and_causes_stack(self) -> None:
        engine = demo_engine()
        engine.apply_hold("worker-alpha", HoldCause.FLEET_OWNERSHIP)
        engine.apply_hold("worker-alpha", HoldCause.DEPLOYMENT_BOUNDARY)
        project = engine.project("worker-alpha")
        engine.release_hold("worker-alpha", HoldCause.FLEET_OWNERSHIP)
        self.assertEqual(project.state, ProjectState.HELD)
        self.assertEqual(engine.schedule().name, "worker-beta")
        engine.release_hold("worker-alpha", HoldCause.DEPLOYMENT_BOUNDARY)
        self.assertEqual(project.state, ProjectState.READY)
        with self.assertRaises(ValueError):
            engine.release_hold("worker-alpha", HoldCause.DEPLOYMENT_BOUNDARY)

    def test_parked_project_is_stopped_not_dropped(self) -> None:
        engine = demo_engine()
        engine.schedule()
        engine.disconnect()
        engine.apply_hold("worker-alpha", HoldCause.FLEET_OWNERSHIP)
        self.assertEqual(engine.project("worker-alpha").state, ProjectState.STOPPING)

    def test_hold_released_before_exit_lands_in_stopped(self) -> None:
        engine = demo_engine()
        engine.schedule()
        engine.apply_hold("worker-alpha", HoldCause.FLEET_OWNERSHIP)
        engine.release_hold("worker-alpha", HoldCause.FLEET_OWNERSHIP)
        engine.confirm_stop("worker-alpha")
        self.assertEqual(engine.project("worker-alpha").state, ProjectState.STOPPED)

    def test_recovering_project_refuses_hold(self) -> None:
        engine = demo_engine()
        engine.schedule()
        engine.recover_from_unclean_shutdown()
        with self.assertRaises(ValueError):
            engine.apply_hold("worker-alpha", HoldCause.FLEET_OWNERSHIP)
        self.assertEqual(engine.project("worker-alpha").held_by, set())

    def test_hold_invariants(self) -> None:
        with self.assertRaises(ValueError):
            Project("p", priority=1, weight=1, state=ProjectState.HELD)
        with self.assertRaises(ValueError):
            Project("p", priority=1, weight=1, held_by={HoldCause.FLEET_OWNERSHIP})


if __name__ == "__main__":
    unittest.main()
