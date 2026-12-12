"""Multi-host fleet model: one always-on hub, several part-time members.

The production Supervisor can run on more than one machine at once: an
always-on cloud host (the hub) and one or more part-time workstations
(members).  Every project has exactly one owner host.  This module models
the three pieces that keep that true without any automatic failover:

1. Signed heartbeats.  Members push small, bounded status summaries to the
   hub.  Each message carries an HMAC signature, a timestamp inside a
   freshness window and a per-session sequence number, so a captured or
   replayed message is refused.
2. Member state.  The hub derives each member's state from heartbeat age and
   the member's last lifecycle word.  A member that went quiet without
   saying it was stopping is LOST; one that said it was restarting and did
   not come back in time is RESTART_OVERDUE.
3. Claims and holds.  The hub publishes which projects it owns.  On a member
   a separate guard turns those claims into holds, and the member's own
   Supervisor refuses to start held projects.  Unverified or missing claims
   mean ownership is unknown, and unknown ownership refuses new starts.

The guard never stops or kills anything itself; enforcement goes through
the member Supervisor's normal verified-stop path.  Nothing ever starts a
project on another host.
"""

from __future__ import annotations

import hashlib
import hmac
from dataclasses import dataclass, field
from enum import Enum


class MemberState(str, Enum):
    """What the hub believes about one member Supervisor."""

    NEVER_SEEN = "never_seen"
    ONLINE = "online"
    DRAINING = "draining"
    STOPPED = "stopped"
    RESTARTING = "restarting"
    RESTART_OVERDUE = "restart_overdue"
    LOST = "lost"


RESTART_REASONS = frozenset({"operator_restart", "self_update", "low_battery_relaunch"})


@dataclass(frozen=True)
class MemberReport:
    """The newest facts the hub holds about a member.

    ``last_lifecycle`` is the member's last explicit word: ``"started"``,
    ``"stopped"`` or ``"resumed"``.  A stop carries its reason.
    """

    last_heartbeat_at: float | None = None
    last_lifecycle: str | None = None
    lifecycle_at: float | None = None
    stop_reason: str = ""
    draining: bool = False


def derive_member_state(
    report: MemberReport,
    now: float,
    *,
    lost_after_seconds: float = 180.0,
    restart_grace_seconds: float = 900.0,
) -> MemberState:
    """Derive a member's state from recency plus its last lifecycle word.

    A clean stop is believed even after the heartbeat ages out: silence after
    a goodbye is expected.  Silence without a goodbye is not.
    """
    if report.last_heartbeat_at is None and report.last_lifecycle is None:
        return MemberState.NEVER_SEEN
    if report.last_lifecycle == "stopped":
        if report.stop_reason in RESTART_REASONS:
            stopped_at = report.lifecycle_at if report.lifecycle_at is not None else now
            if now - stopped_at <= restart_grace_seconds:
                return MemberState.RESTARTING
            return MemberState.RESTART_OVERDUE
        return MemberState.STOPPED
    heartbeat = report.last_heartbeat_at
    if heartbeat is None or now - heartbeat > lost_after_seconds:
        return MemberState.LOST
    return MemberState.DRAINING if report.draining else MemberState.ONLINE


# -- signed heartbeats --------------------------------------------------------


def sign(key: bytes, timestamp: int, body: bytes) -> str:
    """HMAC-SHA256 over ``timestamp + "." + body``."""
    return hmac.new(key, str(timestamp).encode() + b"." + body, hashlib.sha256).hexdigest()


@dataclass
class HeartbeatReceiver:
    """Hub-side admission for member messages.

    Production also bounds message size, binds the listener to loopback
    behind a private identity-aware proxy and persists the newest message
    per member.  This model keeps the cryptographic and replay rules.
    """

    keys: dict[str, bytes]
    window_seconds: int = 600
    sessions_per_member: int = 8
    _last_sequence: dict[tuple[str, str], int] = field(default_factory=dict)

    def admit(
        self,
        member: str,
        session: str,
        sequence: int,
        timestamp: int,
        body: bytes,
        signature: str,
        now: int,
    ) -> str:
        """Return ``"accepted"`` or the refusal reason."""
        key = self.keys.get(member)
        if key is None:
            return "unknown_member"
        if abs(now - timestamp) > self.window_seconds:
            return "stale_timestamp"
        if not hmac.compare_digest(sign(key, timestamp, body), signature):
            return "bad_signature"
        slot = (member, session)
        if sequence <= self._last_sequence.get(slot, -1):
            return "replayed"
        self._last_sequence.pop(slot, None)
        self._last_sequence[slot] = sequence
        slots = [k for k in self._last_sequence if k[0] == member]
        for stale in slots[: max(0, len(slots) - self.sessions_per_member)]:
            del self._last_sequence[stale]
        return "accepted"


# -- claims and holds ---------------------------------------------------------


@dataclass(frozen=True)
class Holds:
    """The member guard's view of which local projects must not run here."""

    held: frozenset[str] = frozenset()
    unknown_claims: frozenset[str] = frozenset()
    both_may_run: frozenset[str] = frozenset()
    holds_unknown: bool = False


def compute_holds(
    claims: set[str] | None,
    known_projects: set[str],
    overrides: set[str] = frozenset(),
) -> Holds:
    """Turn the hub's verified claims into local holds.

    ``claims`` is ``None`` when no verified claims document exists yet (never
    fetched, bad signature, stale reply).  That is not "the hub owns
    nothing"; it is "ownership unknown".  An operator override lifts the hold
    for one project and is reported as both-may-run while the claim stands.
    Claims for projects this host does not know are listed and ignored.
    """
    if claims is None:
        return Holds(holds_unknown=True)
    claimed_here = claims & known_projects
    return Holds(
        held=frozenset(claimed_here - overrides),
        unknown_claims=frozenset(claims - known_projects),
        both_may_run=frozenset(claimed_here & overrides),
    )


def start_allowed(project: str, holds: Holds, *, hub_name: str = "hub") -> tuple[bool, str]:
    """The member Supervisor's start gate for one project."""
    if holds.holds_unknown:
        return False, f"fleet hold: {project} may be owned by the {hub_name}; claims not yet verified"
    if project in holds.held:
        return False, f"fleet hold: {project} is owned by the {hub_name}"
    return True, "no fleet hold"
