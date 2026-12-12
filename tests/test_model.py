from __future__ import annotations

import sys
import unittest
from dataclasses import FrozenInstanceError
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from supervisor_public.engine import SupervisorEngine  # noqa: E402
from supervisor_public.model import (  # noqa: E402
    LEGAL_RUN_MODE_TRANSITIONS,
    LEGAL_TRANSITIONS,
    Event,
    HoldCause,
    PauseCause,
    Project,
    ProjectState,
    RunMode,
)


class ProjectStateTests(unittest.TestCase):
    def test_values_form_the_closed_lifecycle_vocabulary(self) -> None:
        self.assertEqual(
            {member.name: member.value for member in ProjectState},
            {
                "READY": "ready",
                "STARTING": "starting",
                "RUNNING": "running",
                "STOPPING": "stopping",
                "STOPPED": "stopped",
                "COOLDOWN": "cooldown",
                "REPAIR_REQUIRED": "repair_required",
                "PAUSED": "paused",
                "RECOVERING": "recovering",
                "HELD": "held",
            },
        )
        values = [member.value for member in ProjectState]
        self.assertEqual(len(values), len(set(values)))
        self.assertEqual(len(ProjectState.__members__), len(ProjectState))

    def test_lookup_by_name_and_value_returns_canonical_member(self) -> None:
        for member in ProjectState:
            with self.subTest(member=member):
                self.assertIs(ProjectState[member.name], member)
                self.assertIs(ProjectState(member.value), member)

    def test_members_are_string_compatible(self) -> None:
        for member in ProjectState:
            with self.subTest(member=member):
                self.assertIsInstance(member, str)
                self.assertEqual(member, member.value)

    def test_value_lookup_rejects_malformed_values(self) -> None:
        invalid_values = ["", None, "READY", "unknown", "réady", "ready" * 1000]
        for value in invalid_values:
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    ProjectState(value)

    def test_name_lookup_is_case_sensitive_and_rejects_missing_names(self) -> None:
        for name in ["", "ready", "UNKNOWN", "RÉADY"]:
            with self.subTest(name=name):
                with self.assertRaises(KeyError):
                    ProjectState[name]


class PauseCauseTests(unittest.TestCase):
    def test_values_form_the_closed_pause_cause_vocabulary(self) -> None:
        self.assertEqual(
            {member.name: member.value for member in PauseCause},
            {
                "NETWORK": "network",
                "OPERATOR": "operator",
            },
        )
        values = [member.value for member in PauseCause]
        self.assertEqual(len(values), len(set(values)))
        self.assertEqual(len(PauseCause.__members__), len(PauseCause))

    def test_lookup_by_name_and_value_returns_canonical_member(self) -> None:
        for member in PauseCause:
            with self.subTest(member=member):
                self.assertIs(PauseCause[member.name], member)
                self.assertIs(PauseCause(member.value), member)
                self.assertIsInstance(member, str)
                self.assertEqual(member, member.value)

    def test_value_lookup_rejects_malformed_values(self) -> None:
        invalid_values = ["", None, "NETWORK", "unknown", "réseau", "network" * 1000]
        for value in invalid_values:
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    PauseCause(value)


class HoldCauseTests(unittest.TestCase):
    def test_closed_vocabulary_and_canonical_round_trip(self) -> None:
        self.assertEqual(
            {member.name: member.value for member in HoldCause},
            {
                "FLEET_OWNERSHIP": "fleet_ownership",
                "DEPLOYMENT_BOUNDARY": "deployment_boundary",
            },
        )
        self.assertEqual(len(HoldCause.__members__), len(HoldCause))
        for member in HoldCause:
            with self.subTest(member=member):
                self.assertIs(HoldCause[member.name], member)
                self.assertIs(HoldCause(member.value), member)
                self.assertIsInstance(member, str)

    def test_invalid_holds_are_rejected(self) -> None:
        for value in ("", None, "DEPLOYMENT_BOUNDARY", "déploiement"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                HoldCause(value)


class RunModeTests(unittest.TestCase):
    def test_values_form_the_closed_run_mode_vocabulary(self) -> None:
        self.assertEqual(
            {member.name: member.value for member in RunMode},
            {
                "NORMAL": "normal",
                "NETWORK_HOLD": "network_hold",
                "OPERATOR_HOLD": "operator_hold",
                "DUAL_HOLD": "dual_hold",
            },
        )
        values = [member.value for member in RunMode]
        self.assertEqual(len(values), len(set(values)))
        self.assertEqual(len(RunMode.__members__), len(RunMode))

    def test_lookup_by_name_and_value_returns_canonical_member(self) -> None:
        for member in RunMode:
            with self.subTest(member=member):
                self.assertIs(RunMode[member.name], member)
                self.assertIs(RunMode(member.value), member)
                self.assertIsInstance(member, str)
                self.assertEqual(member, member.value)

    def test_value_lookup_rejects_malformed_values(self) -> None:
        invalid_values = ["", None, "NORMAL", "unknown", "normál", "normal" * 1000]
        for value in invalid_values:
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    RunMode(value)


class ProjectTransitionTableTests(unittest.TestCase):
    def test_transition_table_matches_lifecycle_contract(self) -> None:
        self.assertEqual(
            LEGAL_TRANSITIONS,
            {
                ProjectState.READY: {
                    ProjectState.HELD,
                    ProjectState.STARTING,
                    ProjectState.PAUSED,
                    ProjectState.REPAIR_REQUIRED,
                },
                ProjectState.STARTING: {
                    ProjectState.RUNNING,
                    ProjectState.COOLDOWN,
                    ProjectState.REPAIR_REQUIRED,
                    ProjectState.STOPPED,
                    ProjectState.STOPPING,
                },
                ProjectState.RUNNING: {
                    ProjectState.STOPPING,
                    ProjectState.COOLDOWN,
                    ProjectState.REPAIR_REQUIRED,
                    ProjectState.PAUSED,
                    ProjectState.STOPPED,
                    ProjectState.RECOVERING,
                },
                ProjectState.STOPPING: {
                    ProjectState.HELD,
                    ProjectState.STOPPED,
                    ProjectState.RECOVERING,
                },
                ProjectState.STOPPED: {
                    ProjectState.HELD,
                    ProjectState.RECOVERING,
                    ProjectState.READY,
                },
                ProjectState.COOLDOWN: {
                    ProjectState.HELD,
                    ProjectState.READY,
                    ProjectState.REPAIR_REQUIRED,
                    ProjectState.PAUSED,
                },
                ProjectState.REPAIR_REQUIRED: {
                    ProjectState.HELD,
                    ProjectState.RECOVERING,
                    ProjectState.READY,
                    ProjectState.PAUSED,
                },
                ProjectState.PAUSED: {
                    ProjectState.STOPPING,
                    ProjectState.READY,
                    ProjectState.STOPPED,
                },
                ProjectState.RECOVERING: {
                    ProjectState.READY,
                    ProjectState.STOPPED,
                    ProjectState.REPAIR_REQUIRED,
                    ProjectState.RUNNING,
                },
                ProjectState.HELD: {ProjectState.READY},
            },
        )

    def test_documented_recovery_readoption_edge_is_legal(self) -> None:
        self.assertIn(
            ProjectState.RUNNING,
            LEGAL_TRANSITIONS[ProjectState.RECOVERING],
        )

    def test_transition_table_covers_every_state_without_self_loops(self) -> None:
        self.assertEqual(set(LEGAL_TRANSITIONS), set(ProjectState))
        for source, targets in LEGAL_TRANSITIONS.items():
            with self.subTest(source=source):
                self.assertIsInstance(source, ProjectState)
                self.assertTrue(targets)
                self.assertNotIn(source, targets)
                for target in targets:
                    self.assertIsInstance(target, ProjectState)


class RunModeTransitionTableTests(unittest.TestCase):
    def test_run_mode_transition_table_matches_hold_contract(self) -> None:
        self.assertEqual(
            LEGAL_RUN_MODE_TRANSITIONS,
            {
                RunMode.NORMAL: {RunMode.NETWORK_HOLD, RunMode.OPERATOR_HOLD},
                RunMode.NETWORK_HOLD: {RunMode.NORMAL, RunMode.DUAL_HOLD},
                RunMode.OPERATOR_HOLD: {RunMode.NORMAL, RunMode.DUAL_HOLD},
                RunMode.DUAL_HOLD: {RunMode.NETWORK_HOLD, RunMode.OPERATOR_HOLD},
            },
        )

    def test_each_run_mode_transition_flips_exactly_one_hold_axis(self) -> None:
        hold_axes = {
            RunMode.NORMAL: frozenset(),
            RunMode.NETWORK_HOLD: frozenset({"network"}),
            RunMode.OPERATOR_HOLD: frozenset({"operator"}),
            RunMode.DUAL_HOLD: frozenset({"network", "operator"}),
        }
        self.assertEqual(set(LEGAL_RUN_MODE_TRANSITIONS), set(RunMode))
        for source, targets in LEGAL_RUN_MODE_TRANSITIONS.items():
            self.assertTrue(targets)
            self.assertNotIn(source, targets)
            for target in targets:
                with self.subTest(source=source, target=target):
                    self.assertIsInstance(target, RunMode)
                    changed_axes = hold_axes[source].symmetric_difference(hold_axes[target])
                    self.assertEqual(len(changed_axes), 1)


class ProjectTests(unittest.TestCase):
    def test_minimal_project_uses_documented_defaults(self) -> None:
        project = Project("worker", priority=1, weight=1)

        self.assertEqual(project.name, "worker")
        self.assertEqual(project.priority, 1)
        self.assertEqual(project.weight, 1)
        self.assertIs(project.state, ProjectState.READY)
        self.assertEqual(project.paused_by, set())
        self.assertEqual(project.attempts, 0)
        self.assertEqual(project.max_attempts, 3)
        self.assertEqual(project.cooldown_seconds, 30.0)
        self.assertEqual(project.last_reason, "waiting for scheduler")
        self.assertEqual(project.metadata, {})

    def test_explicit_project_fields_are_stored(self) -> None:
        metadata = {
            "purpose": "unicode-Ω🚀",
            "tags": ["unicode", "🚀"],
            "empty": None,
        }
        project = Project(
            "worker-Ω",
            priority=10**30,
            weight=2,
            state=ProjectState.READY,
            paused_by=set(),
            attempts=2,
            max_attempts=5,
            cooldown_seconds=0.0,
            last_reason="",
            metadata=metadata,
        )

        self.assertEqual(project.name, "worker-Ω")
        self.assertEqual(project.priority, 10**30)
        self.assertEqual(project.weight, 2)
        self.assertIs(project.state, ProjectState.READY)
        self.assertEqual(project.attempts, 2)
        self.assertEqual(project.max_attempts, 5)
        self.assertEqual(project.cooldown_seconds, 0.0)
        self.assertEqual(project.last_reason, "")
        self.assertEqual(project.metadata, metadata)

    def test_empty_and_unicode_names_are_preserved(self) -> None:
        empty_name = Project("", priority=1, weight=1)
        unicode_name = Project("démonstración-🚀", priority=1, weight=1)

        self.assertEqual(empty_name.name, "")
        self.assertEqual(unicode_name.name, "démonstración-🚀")

    def test_default_metadata_and_pause_sets_are_not_shared(self) -> None:
        first = Project("first", priority=1, weight=1)
        second = Project("second", priority=1, weight=1)

        first.metadata["key"] = "value"
        first.paused_by.add(PauseCause.NETWORK)

        self.assertEqual(second.metadata, {})
        self.assertEqual(second.paused_by, set())
        self.assertIsNot(first.metadata, second.metadata)
        self.assertIsNot(first.paused_by, second.paused_by)

    def test_zero_and_negative_priority_are_rejected(self) -> None:
        for priority in [0, -1, -(10**30)]:
            with self.subTest(priority=priority):
                with self.assertRaisesRegex(ValueError, "priority must be positive"):
                    Project("worker", priority=priority, weight=1)

    def test_zero_and_negative_weight_are_rejected(self) -> None:
        for weight in [0, -1, -(10**30)]:
            with self.subTest(weight=weight):
                with self.assertRaisesRegex(ValueError, "weight must be positive"):
                    Project("worker", priority=1, weight=weight)

    def test_none_priority_and_weight_are_rejected(self) -> None:
        with self.assertRaises((TypeError, ValueError)):
            Project("worker", priority=None, weight=1)
        with self.assertRaises((TypeError, ValueError)):
            Project("worker", priority=1, weight=None)

    def test_huge_positive_priority_and_weight_are_accepted(self) -> None:
        huge = 10**100
        project = Project("huge", priority=huge, weight=huge)

        self.assertEqual(project.priority, huge)
        self.assertEqual(project.weight, huge)

    def test_pause_causes_are_normalized_and_deduplicated(self) -> None:
        project = Project(
            "worker",
            priority=1,
            weight=1,
            state=ProjectState.PAUSED,
            paused_by=[
                PauseCause.NETWORK,
                "network",
                PauseCause.OPERATOR,
                "operator",
            ],
        )

        self.assertIsInstance(project.paused_by, set)
        self.assertEqual(project.paused_by, {PauseCause.NETWORK, PauseCause.OPERATOR})

    def test_pause_cause_validation_rejects_malformed_causes(self) -> None:
        invalid_causes = ["", None, "NETWORK", "unknown", "réseau"]
        for cause in invalid_causes:
            with self.subTest(cause=cause):
                with self.assertRaises(ValueError):
                    Project(
                        "worker",
                        priority=1,
                        weight=1,
                        state=ProjectState.PAUSED,
                        paused_by={cause},
                    )

    def test_none_pause_cause_collection_is_rejected(self) -> None:
        with self.assertRaises(TypeError):
            Project(
                "worker",
                priority=1,
                weight=1,
                state=ProjectState.PAUSED,
                paused_by=None,
            )

    def test_paused_state_requires_a_recorded_cause(self) -> None:
        for state in [ProjectState.PAUSED, "paused"]:
            with self.subTest(state=state):
                with self.assertRaisesRegex(ValueError, "PAUSED requires"):
                    Project("worker", priority=1, weight=1, state=state)

    def test_nonpaused_states_reject_recorded_causes(self) -> None:
        for state in ProjectState:
            if state is ProjectState.PAUSED:
                continue
            with self.subTest(state=state):
                with self.assertRaisesRegex(ValueError, "non-PAUSED"):
                    Project(
                        "worker",
                        priority=1,
                        weight=1,
                        state=state,
                        paused_by={PauseCause.NETWORK},
                    )

    def test_valid_state_strings_are_normalized_before_invariant_checks(self) -> None:
        ready = Project("ready", priority=1, weight=1, state="ready")
        paused = Project(
            "paused",
            priority=1,
            weight=1,
            state="paused",
            paused_by={"network"},
        )

        self.assertIs(ready.state, ProjectState.READY)
        self.assertIs(paused.state, ProjectState.PAUSED)
        self.assertEqual(paused.paused_by, {PauseCause.NETWORK})

    def test_invalid_state_values_are_rejected(self) -> None:
        invalid_states = ["", None, "READY", "unknown", "réady", "ready ", "ready" * 1000]
        for state in invalid_states:
            with self.subTest(state=state):
                with self.assertRaises(ValueError):
                    Project("worker", priority=1, weight=1, state=state)

    def test_held_state_requires_cause_even_when_constructed_from_text(self) -> None:
        for state in (ProjectState.HELD, "held"):
            with self.subTest(state=state), self.assertRaisesRegex(ValueError, "hold cause"):
                Project("worker", priority=1, weight=1, state=state)

    def test_hold_causes_normalize_for_held_and_pending_stop(self) -> None:
        for state in (ProjectState.HELD, ProjectState.STOPPING):
            with self.subTest(state=state):
                project = Project(
                    "worker", priority=1, weight=1, state=state.value,
                    held_by=["fleet_ownership", HoldCause.FLEET_OWNERSHIP,
                             "deployment_boundary"],
                )
                self.assertIs(project.state, state)
                self.assertEqual(
                    project.held_by, {HoldCause.FLEET_OWNERSHIP, HoldCause.DEPLOYMENT_BOUNDARY}
                )
                self.assertTrue(all(isinstance(cause, HoldCause) for cause in project.held_by))
        with self.assertRaisesRegex(ValueError, "neither HELD nor stopping"):
            Project("worker", priority=1, weight=1, state="ready", held_by=["fleet_ownership"])

    def test_raw_running_state_enters_recovery_before_scheduling(self) -> None:
        project = Project("worker", priority=1, weight=1, state="running")
        engine = SupervisorEngine(projects=[project])
        self.assertEqual(engine.recover_from_unclean_shutdown(), ["worker"])
        self.assertIs(project.state, ProjectState.RECOVERING)
        engine.reconcile_recovering("worker", alive=True)
        self.assertIs(project.state, ProjectState.RUNNING)

    def test_missing_required_fields_are_rejected(self) -> None:
        with self.assertRaises(TypeError):
            Project("worker")
        with self.assertRaises(TypeError):
            Project("worker", priority=1)


class EventTests(unittest.TestCase):
    def test_event_stores_required_fields_and_defaults(self) -> None:
        event = Event(1, "INFO", "worker", "schedule", "selected by priority")

        self.assertEqual(event.sequence, 1)
        self.assertEqual(event.level, "INFO")
        self.assertEqual(event.project, "worker")
        self.assertEqual(event.action, "schedule")
        self.assertEqual(event.reason, "selected by priority")
        self.assertEqual(event.state, "")
        self.assertEqual(event.attempt, 0)

    def test_event_preserves_empty_unicode_zero_negative_and_huge_values(self) -> None:
        huge = 10**100
        event = Event(
            sequence=huge,
            level="",
            project="worker-Ω",
            action="démonstración-🚀",
            reason="",
            state="recovering",
            attempt=-5,
        )
        zero = Event(0, "", "", "", "")

        self.assertEqual(event.sequence, huge)
        self.assertEqual(event.level, "")
        self.assertEqual(event.project, "worker-Ω")
        self.assertEqual(event.action, "démonstración-🚀")
        self.assertEqual(event.reason, "")
        self.assertEqual(event.state, "recovering")
        self.assertEqual(event.attempt, -5)
        self.assertEqual(zero.sequence, 0)
        self.assertEqual(zero.attempt, 0)

    def test_event_is_frozen(self) -> None:
        event = Event(1, "INFO", "worker", "schedule", "selected")

        with self.assertRaises(FrozenInstanceError):
            event.sequence = 2
        with self.assertRaises(FrozenInstanceError):
            event.reason = "changed"

    def test_equal_events_are_hashable_and_deduplicate(self) -> None:
        first = Event(1, "INFO", "worker", "schedule", "selected")
        second = Event(1, "INFO", "worker", "schedule", "selected")

        self.assertEqual(first, second)
        self.assertEqual(hash(first), hash(second))
        self.assertEqual(len({first, second}), 1)

    def test_missing_required_fields_are_rejected(self) -> None:
        with self.assertRaises(TypeError):
            Event()
        with self.assertRaises(TypeError):
            Event(1, "INFO", "worker", "schedule")


if __name__ == "__main__":
    unittest.main()
