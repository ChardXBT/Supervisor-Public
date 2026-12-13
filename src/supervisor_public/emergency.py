"""Emergency paging: speak only when a human has to act.

The production Supervisor has an ordinary notification stream for routine
events and a separate, deliberately quiet paging line.  The paging line is
tight by construction: it opens an incident for exactly four kinds of
condition, read only from the Supervisor's own structured state (never from
log text), and only after the condition has been seen continuously for a
hold period.

- SIGNED_OUT: a project needs a human sign-in that automatic sign-in failed.
- STOPPED: a project should be running, is not, and nothing is scheduled to
  start it again (no retry, no expiry, no restart pending).
- STALLED: a project is running but doing no work, and its restart policy
  is off, so the Supervisor will never restart it.
- SILENT: a Supervisor stopped ticking, or a fleet member went quiet.

When in doubt it is not an emergency.  Cooldowns and holds with an expiry,
retries in progress, planned stops, switched-off or fleet-held projects and
anything that clears by itself never page.  An unknown state never opens an
incident.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum


class EmergencyKind(str, Enum):
    SIGNED_OUT = "signed_out"
    STOPPED = "stopped"
    STALLED = "stalled"
    SILENT = "silent"


HOLD_SECONDS: dict[EmergencyKind, float] = {
    EmergencyKind.SIGNED_OUT: 20 * 60,
    EmergencyKind.STOPPED: 15 * 60,
    EmergencyKind.STALLED: 3 * 60,
    EmergencyKind.SILENT: 5 * 60,
}


@dataclass(frozen=True)
class ProjectSnapshot:
    """The structured facts the classifier reads for one project."""

    switched_on: bool
    fleet_held: bool = False
    session_disabled: bool = False
    running: bool = False
    stop_in_progress: bool = False
    sign_in_required: bool = False
    restart_scheduled: bool = True
    restart_policy_enabled: bool = True
    work_stale: bool = False


@dataclass(frozen=True)
class HostSnapshot:
    supervisor_ticking: bool = True
    quiet: bool = False
    """Paused, monitor-only, sleeping, draining or network not online."""


def classify(project: ProjectSnapshot, host: HostSnapshot) -> EmergencyKind | None:
    """Return the emergency kind this snapshot represents, or ``None``."""
    if not host.supervisor_ticking:
        return EmergencyKind.SILENT
    if not project.switched_on or project.fleet_held or project.session_disabled:
        return None
    if project.sign_in_required:
        return EmergencyKind.SIGNED_OUT
    if host.quiet:
        return None
    if project.running:
        if project.work_stale and not project.restart_policy_enabled and not project.stop_in_progress:
            return EmergencyKind.STALLED
        return None
    if not project.restart_scheduled and not project.stop_in_progress:
        return EmergencyKind.STOPPED
    return None


@dataclass
class EmergencyMonitor:
    """Opens an incident only after a condition holds continuously.

    A condition that clears inside its hold period sends nothing.  An open
    incident is reported once, not on every observation.
    """

    hold_seconds: dict[EmergencyKind, float] = field(default_factory=lambda: dict(HOLD_SECONDS))
    _first_seen: dict[tuple[str, EmergencyKind], float] = field(default_factory=dict)
    _open: set[tuple[str, EmergencyKind]] = field(default_factory=set)

    def observe(self, project: str, kind: EmergencyKind | None, now: float) -> EmergencyKind | None:
        """Feed one observation; returns a kind only when an incident opens."""
        for key in [k for k in self._first_seen if k[0] == project and k[1] is not kind]:
            del self._first_seen[key]
            self._open.discard(key)
        if kind is None:
            return None
        key = (project, kind)
        first = self._first_seen.setdefault(key, now)
        if key in self._open or now - first < self.hold_seconds[kind]:
            return None
        self._open.add(key)
        return kind
