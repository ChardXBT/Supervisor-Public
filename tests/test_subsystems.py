from __future__ import annotations

import sys
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from supervisor_public.commands import CommandState, CommandStore, RemotePolicy  # noqa: E402
from supervisor_public.deployment import (  # noqa: E402
    DeploymentBoundary,
    LatchState,
    ShutdownEvidence,
    can_cross,
    latch_state,
    project_held,
)
from supervisor_public.emergency import (  # noqa: E402
    EmergencyKind,
    EmergencyMonitor,
    HostSnapshot,
    ProjectSnapshot,
    classify,
)
from supervisor_public.fleet import (  # noqa: E402
    HeartbeatReceiver,
    MemberReport,
    MemberState,
    compute_holds,
    derive_member_state,
    sign,
    start_allowed,
)
from supervisor_public.host_gate import (  # noqa: E402
    BatteryAction,
    HostGate,
    battery_action,
    relaunch_scope,
)


class FleetTests(unittest.TestCase):
    def test_member_states_follow_recency_and_last_word(self) -> None:
        now = 1_000.0
        self.assertEqual(derive_member_state(MemberReport(), now), MemberState.NEVER_SEEN)
        self.assertEqual(
            derive_member_state(MemberReport(last_heartbeat_at=now - 10, last_lifecycle="started"), now),
            MemberState.ONLINE,
        )
        self.assertEqual(
            derive_member_state(MemberReport(last_heartbeat_at=now - 10, draining=True), now),
            MemberState.DRAINING,
        )
        self.assertEqual(
            derive_member_state(MemberReport(last_heartbeat_at=now - 600, last_lifecycle="started"), now),
            MemberState.LOST,
        )

    def test_clean_stop_is_believed_after_heartbeat_ages_out(self) -> None:
        report = MemberReport(last_heartbeat_at=0, last_lifecycle="stopped", lifecycle_at=0,
                              stop_reason="operator_shutdown")
        self.assertEqual(derive_member_state(report, 10_000), MemberState.STOPPED)

    def test_restart_that_never_returns_becomes_overdue(self) -> None:
        report = MemberReport(last_heartbeat_at=0, last_lifecycle="stopped", lifecycle_at=0,
                              stop_reason="operator_restart")
        self.assertEqual(derive_member_state(report, 60), MemberState.RESTARTING)
        self.assertEqual(derive_member_state(report, 10_000), MemberState.RESTART_OVERDUE)

    def test_receiver_rejects_bad_signature_stale_and_replay(self) -> None:
        key = b"k" * 32
        receiver = HeartbeatReceiver({"member-a": key})
        body = b'{"state":"ok"}'
        good = sign(key, 100, body)
        self.assertEqual(receiver.admit("member-a", "s1", 1, 100, body, good, now=120), "accepted")
        self.assertEqual(receiver.admit("member-a", "s1", 1, 100, body, good, now=120), "replayed")
        self.assertEqual(receiver.admit("member-a", "s1", 2, 100, body, "0" * 64, now=120), "bad_signature")
        self.assertEqual(receiver.admit("member-a", "s1", 3, 100, body, good, now=5_000), "stale_timestamp")
        self.assertEqual(receiver.admit("member-x", "s1", 1, 100, body, good, now=120), "unknown_member")
        self.assertEqual(receiver.admit("member-a", "s2", 0, 100, body, good, now=120), "accepted")

    def test_receiver_session_memory_is_bounded(self) -> None:
        key = b"k" * 32
        receiver = HeartbeatReceiver({"member-a": key}, sessions_per_member=2)
        for session in ("s1", "s2", "s3"):
            receiver.admit("member-a", session, 1, 100, b"x", sign(key, 100, b"x"), now=100)
        self.assertEqual(sorted(k[1] for k in receiver._last_sequence), ["s2", "s3"])

    def test_unknown_claims_refuse_starts(self) -> None:
        holds = compute_holds(None, {"job-a"})
        self.assertTrue(holds.holds_unknown)
        allowed, reason = start_allowed("job-a", holds)
        self.assertFalse(allowed)
        self.assertIn("not yet verified", reason)

    def test_verified_empty_claims_release_everything(self) -> None:
        holds = compute_holds(set(), {"job-a"})
        self.assertFalse(holds.holds_unknown)
        self.assertTrue(start_allowed("job-a", holds)[0])

    def test_override_lifts_hold_and_reports_both_may_run(self) -> None:
        holds = compute_holds({"job-a", "job-remote"}, {"job-a", "job-b"}, {"job-a"})
        self.assertEqual(holds.held, frozenset())
        self.assertEqual(holds.both_may_run, frozenset({"job-a"}))
        self.assertEqual(holds.unknown_claims, frozenset({"job-remote"}))
        held = compute_holds({"job-a"}, {"job-a"})
        self.assertFalse(start_allowed("job-a", held)[0])


class DeploymentTests(unittest.TestCase):
    boundary = DeploymentBoundary("release-1", staged_at=100)

    def evidence(self, **overrides) -> ShutdownEvidence:
        values = dict(reason="operator_shutdown", success=True, children_verified=True,
                      unverified_children=0, completed_at=200)
        values.update(overrides)
        return ShutdownEvidence(**values)

    def test_only_verified_deliberate_shutdown_after_staging_crosses(self) -> None:
        self.assertEqual(can_cross(self.boundary, self.evidence(), 300, crash_relaunch=False), (True, "crossed"))

    def test_refusals_name_their_reason(self) -> None:
        cases = {
            "crash_relaunch": (self.evidence(), True),
            "no_shutdown_result": (None, False),
            "shutdown_not_deliberate": (self.evidence(reason="low_battery"), False),
            "shutdown_not_verified": (self.evidence(unverified_children=1), False),
            "result_in_future": (self.evidence(completed_at=999), False),
            "result_predates_staging": (self.evidence(completed_at=50), False),
        }
        for reason, (evidence, crash) in cases.items():
            with self.subTest(reason=reason):
                self.assertEqual(can_cross(self.boundary, evidence, 300, crash_relaunch=crash), (False, reason))

    def test_latch_requires_two_identical_copies(self) -> None:
        latch = {"crossed": ["release-1"]}
        self.assertEqual(latch_state(None, None), LatchState.ABSENT)
        self.assertEqual(latch_state(latch, None), LatchState.INCOMPLETE)
        self.assertEqual(latch_state(None, latch), LatchState.CONFLICT)
        self.assertEqual(latch_state(latch, {"crossed": []}), LatchState.CONFLICT)
        self.assertEqual(latch_state(latch, dict(latch)), LatchState.VALID)
        self.assertTrue(project_held(self.boundary, latch, None))
        self.assertFalse(project_held(self.boundary, latch, dict(latch)))
        self.assertTrue(project_held(DeploymentBoundary("release-2", 100), latch, dict(latch)))


class EmergencyTests(unittest.TestCase):
    def test_four_kinds_and_nothing_else(self) -> None:
        host = HostSnapshot()
        self.assertEqual(classify(ProjectSnapshot(True, sign_in_required=True), host), EmergencyKind.SIGNED_OUT)
        self.assertEqual(classify(ProjectSnapshot(True, restart_scheduled=False), host), EmergencyKind.STOPPED)
        self.assertEqual(
            classify(ProjectSnapshot(True, running=True, work_stale=True, restart_policy_enabled=False), host),
            EmergencyKind.STALLED,
        )
        self.assertEqual(classify(ProjectSnapshot(True), HostSnapshot(supervisor_ticking=False)), EmergencyKind.SILENT)

    def test_quiet_conditions_never_page(self) -> None:
        host = HostSnapshot()
        self.assertIsNone(classify(ProjectSnapshot(True, restart_scheduled=True), host))
        self.assertIsNone(classify(ProjectSnapshot(False, restart_scheduled=False), host))
        self.assertIsNone(classify(ProjectSnapshot(True, fleet_held=True, restart_scheduled=False), host))
        self.assertIsNone(classify(ProjectSnapshot(True, restart_scheduled=False), HostSnapshot(quiet=True)))
        self.assertIsNone(classify(ProjectSnapshot(True, running=True, work_stale=True), host))

    def test_incident_opens_once_after_continuous_hold(self) -> None:
        monitor = EmergencyMonitor()
        kind = EmergencyKind.STALLED
        self.assertIsNone(monitor.observe("p", kind, 0))
        self.assertIsNone(monitor.observe("p", kind, 100))
        self.assertEqual(monitor.observe("p", kind, 180), kind)
        self.assertIsNone(monitor.observe("p", kind, 240))

    def test_condition_that_clears_inside_hold_sends_nothing(self) -> None:
        monitor = EmergencyMonitor()
        kind = EmergencyKind.STOPPED
        monitor.observe("p", kind, 0)
        monitor.observe("p", None, 600)
        self.assertIsNone(monitor.observe("p", kind, 900))
        self.assertIsNone(monitor.observe("p", kind, 1_400))
        self.assertEqual(monitor.observe("p", kind, 1_800), kind)


class HostGateTests(unittest.TestCase):
    def test_stable_window_and_memory_floor(self) -> None:
        gate = HostGate(stable_seconds=60, min_free_mb=768)
        self.assertEqual(gate.observe(20, 2048, 0), "wait")
        self.assertEqual(gate.observe(20, 2048, 60), "admit")
        gate = HostGate(stable_seconds=60, min_free_mb=768)
        gate.observe(20, 2048, 0)
        self.assertEqual(gate.observe(20, 500, 60), "wait")
        self.assertEqual(gate.observe(20, 900, 90, job_free_mb=1024), "wait")

    def test_single_spike_is_tolerated_but_sustained_load_resets(self) -> None:
        gate = HostGate(alpha=1.0, stable_seconds=60)
        gate.observe(20, 2048, 0)
        gate.observe(99, 2048, 30)
        self.assertEqual(gate.observe(20, 2048, 60), "admit")
        gate = HostGate(alpha=1.0, stable_seconds=60)
        gate.observe(20, 2048, 0)
        gate.observe(99, 2048, 30)
        gate.observe(99, 2048, 45)
        self.assertEqual(gate.observe(20, 2048, 60), "wait")

    def test_starvation_opens_guaranteed_window(self) -> None:
        gate = HostGate(alpha=1.0, starvation_seconds=3600)
        self.assertEqual(gate.observe(95, 2048, 0), "wait")
        self.assertEqual(gate.observe(95, 2048, 1800), "wait")
        self.assertEqual(gate.observe(95, 2048, 3600), "admit_guaranteed")
        self.assertEqual(gate.observe(95, 2048, 3700), "wait")

    def test_battery_tiers_are_strict_and_shutdown_only_on_battery(self) -> None:
        self.assertEqual(battery_action(20, on_battery=True), BatteryAction.NORMAL)
        self.assertEqual(battery_action(19.9, on_battery=True), BatteryAction.NO_NEW_SCHEDULED)
        self.assertEqual(battery_action(14, on_battery=True), BatteryAction.SAFE_SHUTDOWN)
        self.assertEqual(battery_action(9, on_battery=True), BatteryAction.QUICK_SHUTDOWN)
        self.assertEqual(battery_action(9, on_battery=False), BatteryAction.NO_NEW_SCHEDULED)
        self.assertEqual(relaunch_scope(25), "nothing")
        self.assertEqual(relaunch_scope(30), "live_only")
        self.assertEqual(relaunch_scope(40), "live_and_scheduled")


class RemoteCommandTests(unittest.TestCase):
    def store(self, **policy) -> CommandStore:
        values = dict(enabled_tiers=frozenset({"read", "disruptive", "admin"}),
                      enabled_actions=frozenset({"restartProject:job-a", "restartSupervisor"}))
        values.update(policy)
        return CommandStore(RemotePolicy(**values))

    def prepare(self, store: CommandStore, key: str = "k", action: str = "restartProject:job-a", **kw):
        values = dict(session="s1", revision=1, binding="fp-1", now=0)
        values.update(kw)
        return store.prepare(idempotency_key=key, action_key=action, **values)

    def test_authorization_is_a_conjunction_of_exact_grants(self) -> None:
        policy = RemotePolicy(frozenset({"read", "disruptive"}), frozenset({"restartProject:job-a"}))
        self.assertTrue(policy.authorize("restartProject:job-a", dangerous=False)[0])
        self.assertEqual(policy.authorize("restartProject:job-b", dangerous=False)[1], "action_not_granted")
        self.assertEqual(policy.authorize("restartSupervisor", dangerous=False)[1], "tier_disabled:admin")
        self.assertEqual(policy.authorize("restartProject:job-a", dangerous=True)[1], "dangerous_not_granted")
        self.assertEqual(policy.authorize("rmrf", dangerous=False)[1], "unknown_action")
        with self.assertRaises(PermissionError):
            self.prepare(CommandStore(policy), action="restartProject:job-b")

    def test_idempotency_key_returns_same_or_refuses(self) -> None:
        store = self.store()
        first = self.prepare(store)
        self.assertIs(self.prepare(store), first)
        with self.assertRaises(ValueError):
            self.prepare(store, action="restartSupervisor")

    def test_project_command_survives_unrelated_revisions_but_not_target_change(self) -> None:
        store = self.store()
        command = self.prepare(store)
        done = store.submit(command.command_id, session="s1", revision=50, binding="fp-1", now=5,
                            dispatch=lambda: "verified_success")
        self.assertEqual(done.state, CommandState.VERIFIED_SUCCESS)
        changed = self.prepare(store, key="k2")
        result = store.submit(changed.command_id, session="s1", revision=2, binding="fp-2", now=5,
                              dispatch=lambda: "verified_success")
        self.assertEqual((result.state, result.detail), (CommandState.REJECTED, "target_changed"))

    def test_supervisor_command_binds_exact_revision_and_session(self) -> None:
        store = self.store()
        command = self.prepare(store, action="restartSupervisor", binding="1")
        result = store.submit(command.command_id, session="s1", revision=2, binding="1", now=5,
                              dispatch=lambda: "verified_success")
        self.assertEqual(result.detail, "state_changed")
        other = self.prepare(store, key="k3")
        result = store.submit(other.command_id, session="s2", revision=1, binding="fp-1", now=5,
                              dispatch=lambda: "verified_success")
        self.assertEqual(result.detail, "session_changed")

    def test_retention_is_bounded(self) -> None:
        store = self.store()
        store.retention = 2
        for index in range(4):
            self.prepare(store, key=f"r{index}")
        self.assertEqual(len(store.commands), 2)

    def test_expired_preparation_never_dispatches(self) -> None:
        store = self.store()
        command = self.prepare(store)
        calls: list[int] = []
        result = store.submit(command.command_id, session="s1", revision=1, binding="fp-1", now=61,
                              dispatch=lambda: calls.append(1) or "verified_success")
        self.assertEqual(result.state, CommandState.EXPIRED)
        self.assertEqual(calls, [])

    def test_uncertain_outcome_is_unknown_and_never_replayed(self) -> None:
        store = self.store()
        command = self.prepare(store)
        calls: list[int] = []

        def lost() -> str:
            calls.append(1)
            raise ConnectionError("transport lost")

        first = store.submit(command.command_id, session="s1", revision=1, binding="fp-1", now=1, dispatch=lost)
        self.assertEqual(first.state, CommandState.UNKNOWN)
        again = store.submit(command.command_id, session="s1", revision=1, binding="fp-1", now=2,
                             dispatch=lambda: calls.append(2) or "verified_success")
        self.assertEqual(again.state, CommandState.UNKNOWN)
        self.assertEqual(calls, [1])
        queued = self.prepare(store, key="k4")
        result = store.submit(queued.command_id, session="s1", revision=1, binding="fp-1", now=1,
                              dispatch=lambda: "queued")
        self.assertEqual(result.state, CommandState.UNKNOWN)


if __name__ == "__main__":
    unittest.main()
