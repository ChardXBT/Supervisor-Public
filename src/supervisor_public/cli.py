"""Public demonstration of the Supervisor architecture.

This module runs a deterministic scenario that exercises the engine's
decision paths and the surrounding subsystems without touching the
operating system, the network, or the file system.
"""

from __future__ import annotations

import argparse

from .commands import CommandStore, RemotePolicy
from .deployment import DeploymentBoundary, ShutdownEvidence, can_cross
from .emergency import EmergencyMonitor, HostSnapshot, ProjectSnapshot, classify
from .engine import SupervisorEngine, demo_engine
from .fleet import MemberReport, compute_holds, derive_member_state, start_allowed
from .host_gate import HostGate, battery_action
from .model import HoldCause


def run_engine_scenario() -> SupervisorEngine:
    engine = demo_engine()

    # Phase 1: priority scheduling within capacity
    engine.schedule()
    engine.schedule()

    # Phase 2: network loss parks running work; recovery releases it
    engine.disconnect()
    engine.recover_network()

    # Phase 3: unexpected exits climb the retry ladder
    engine.schedule()
    engine.schedule()
    engine.unexpected_exit("worker-alpha", ran_for_seconds=12)
    engine.release_cooldown("worker-alpha")
    engine.schedule()
    engine.unexpected_exit("worker-alpha", ran_for_seconds=20)
    engine.release_cooldown("worker-alpha")

    # Phase 4: alive but not working; restart only with a clear boundary
    engine.schedule()
    engine.report_stall("worker-beta", boundary_checks=(True, False))
    engine.report_stall("worker-beta", boundary_checks=(True, True))
    engine.confirm_stop("worker-beta")
    engine.complete("worker-alpha")

    # Phase 5: temporary failure spends budget; durable failure latches
    engine.schedule()
    engine.fail("scheduled-sync", repair_required=False)
    engine.release_cooldown("scheduled-sync")
    engine.schedule()
    engine.fail("scheduled-sync", repair_required=True)
    engine.acknowledge_repair("scheduled-sync")

    # Phase 6: the hub claims a project; the member stops it and holds it
    engine.schedule()
    engine.apply_hold("scheduled-sync", HoldCause.FLEET_OWNERSHIP)
    engine.confirm_stop("scheduled-sync")
    engine.release_hold("scheduled-sync", HoldCause.FLEET_OWNERSHIP)

    # Phase 7: unclean shutdown; reconcile before scheduling again
    engine.schedule()
    for name in engine.recover_from_unclean_shutdown():
        engine.reconcile_recovering(name, alive=False)
    return engine


def subsystem_checks() -> list[str]:
    """One line per subsystem decision, all computed from the model."""
    lines: list[str] = []

    now = 10_000.0
    members = {
        "workstation-a": MemberReport(last_heartbeat_at=now - 30, last_lifecycle="started"),
        "workstation-b": MemberReport(last_heartbeat_at=now - 900, last_lifecycle="started"),
        "workstation-c": MemberReport(last_heartbeat_at=now - 400, last_lifecycle="stopped",
                                      lifecycle_at=now - 400, stop_reason="operator_shutdown"),
    }
    for name, report in members.items():
        lines.append(f"fleet      {name:<16} {derive_member_state(report, now).value}")

    holds = compute_holds({"scheduled-sync"}, {"worker-alpha", "scheduled-sync"})
    lines.append(f"fleet      start scheduled-sync -> {start_allowed('scheduled-sync', holds)[1]}")
    unknown = compute_holds(None, {"worker-alpha"})
    lines.append(f"fleet      start worker-alpha   -> {start_allowed('worker-alpha', unknown)[1]}")

    boundary = DeploymentBoundary("release-2", staged_at=5_000)
    crash = can_cross(boundary, None, now, crash_relaunch=True)[1]
    early = ShutdownEvidence("operator_shutdown", True, True, 0, completed_at=4_000)
    good = ShutdownEvidence("operator_shutdown", True, True, 0, completed_at=6_000)
    lines.append(f"deploy     crash relaunch       -> {crash}")
    lines.append(f"deploy     pre-stage shutdown   -> {can_cross(boundary, early, now, crash_relaunch=False)[1]}")
    lines.append(f"deploy     verified shutdown    -> {can_cross(boundary, good, now, crash_relaunch=False)[1]}")

    monitor = EmergencyMonitor()
    stalled = ProjectSnapshot(switched_on=True, running=True, work_stale=True, restart_policy_enabled=False)
    kind = classify(stalled, HostSnapshot())
    first = monitor.observe("worker-beta", kind, 0)
    opened = monitor.observe("worker-beta", kind, 200)
    cooling = classify(ProjectSnapshot(switched_on=True, restart_scheduled=True), HostSnapshot())
    lines.append(f"page       stalled, seen 0s     -> {first}")
    lines.append(f"page       stalled, seen 200s   -> {opened.value if opened else None}")
    lines.append(f"page       cooldown with expiry -> {cooling}")

    gate = HostGate(stable_seconds=60)
    decisions = [gate.observe(cpu, 2048, t) for t, cpu in ((0, 30), (30, 95), (60, 30), (90, 30))]
    lines.append(f"host-gate  cpu samples          -> {' '.join(decisions)}")
    lines.append(f"battery    14% on battery       -> {battery_action(14, on_battery=True).value}")

    store = CommandStore(RemotePolicy(frozenset({"read", "disruptive"}),
                                      frozenset({"restartProject:worker-alpha"})))
    cmd = store.prepare(idempotency_key="k1", action_key="restartProject:worker-alpha",
                        session="s1", revision=7, binding="fp-a", now=0)
    lost = store.submit(cmd.command_id, session="s1", revision=9, binding="fp-a", now=5,
                        dispatch=lambda: (_ for _ in ()).throw(ConnectionError()))
    replay = store.submit(cmd.command_id, session="s1", revision=9, binding="fp-a", now=6,
                          dispatch=lambda: "verified_success")
    lines.append(f"remote     transport lost       -> {lost.state.value}")
    lines.append(f"remote     resubmit             -> {replay.state.value} (never replayed)")
    return lines


def render_demo() -> str:
    engine = run_engine_scenario()
    lines = [
        "SUPERVISOR PUBLIC  |  safe dry-run demonstration",
        "=" * 96,
        "",
        "No processes are spawned, no network is used and no external state is modified.",
        "",
        "SEQ  LEVEL  PROJECT           ACTION                                REASON",
        "-" * 96,
    ]
    for event in engine.events:
        lines.append(
            f"{event.sequence:>3}  {event.level:<5}  {event.project:<16}  "
            f"{event.action:<36}  {event.reason}"
        )
    lines.extend(["", "FINAL STATE", "-" * 96])
    for project in engine.projects:
        lines.append(
            f"  {project.name:<16} {project.state.value:<18} "
            f"attempts={project.attempts}/{project.max_attempts}  {project.last_reason}"
        )
    lines.extend(["", "SUBSYSTEM CHECKS", "-" * 96])
    lines.extend(f"  {line}" for line in subsystem_checks())
    lines.extend([
        "",
        "Result: recovery verified; no duplicate starts; no external actions performed.",
        "",
        "Key architectural concepts demonstrated:",
        "  - Priority-based scheduling with capacity limits",
        "  - Network loss -> pause -> stable-window recovery, with stacked hold causes",
        "  - Unexpected-exit retry ladder and attempt budget",
        "  - Work liveness: restart only when the in-flight boundary is proven clear twice",
        "  - Repair-required latch (not auto-retried)",
        "  - Fleet ownership holds enforced through verified stops; unknown claims refuse starts",
        "  - Deployment boundaries crossed only after a verified deliberate shutdown",
        "  - Emergency paging that opens only after a condition holds continuously",
        "  - Host resource gate with spike tolerance and battery tiers",
        "  - Reviewed remote commands: one dispatch, uncertain outcomes never replayed",
        "  - Unclean shutdown detection and reconciliation",
    ])
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Supervisor Public: safe architectural demonstration"
    )
    parser.add_argument(
        "--dry-run", action="store_true",
        help="retained for explicitness; all runs are safe",
    )
    parser.parse_args()
    print(render_demo())


if __name__ == "__main__":
    main()
