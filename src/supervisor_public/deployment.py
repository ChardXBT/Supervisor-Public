"""Deferred activation across a deployment boundary.

A deployment can put new code and configuration on disk while an older
Supervisor is still running.  Without a boundary, a crash relaunch or a
watchdog restart would pick up the new configuration and switch a newly
enabled project on at a moment nobody chose.

The production Supervisor therefore lets a change declare a boundary: the
project stays held (treated exactly like a disabled project) until the
launcher sees proof of a verified, deliberate shutdown that completed after
the change was staged.  Only the first launch after that shutdown may cross
the boundary; a crash relaunch never does.  The crossing is recorded as a
latch written in two identical copies, and anything other than two valid,
identical copies keeps every declared project held.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

DELIBERATE_REASONS = frozenset({"operator_shutdown", "operator_quick_shutdown", "manual_stop"})


@dataclass(frozen=True)
class DeploymentBoundary:
    boundary_id: str
    staged_at: float


@dataclass(frozen=True)
class ShutdownEvidence:
    """The verified result the previous Supervisor wrote on its way out."""

    reason: str
    success: bool
    children_verified: bool
    unverified_children: int
    completed_at: float


def can_cross(
    boundary: DeploymentBoundary,
    evidence: ShutdownEvidence | None,
    now: float,
    *,
    crash_relaunch: bool,
) -> tuple[bool, str]:
    """Decide whether this launch may cross ``boundary``.

    Returns ``(allowed, reason)``.  Every refusal names why, so the operator
    knows the remedy is always the same: shut down deliberately and start
    again.  Moving the staging time earlier is never a remedy.
    """
    if crash_relaunch:
        return False, "crash_relaunch"
    if evidence is None:
        return False, "no_shutdown_result"
    if evidence.reason not in DELIBERATE_REASONS:
        return False, "shutdown_not_deliberate"
    if not (evidence.success and evidence.children_verified) or evidence.unverified_children:
        return False, "shutdown_not_verified"
    if evidence.completed_at > now:
        return False, "result_in_future"
    if evidence.completed_at < boundary.staged_at:
        return False, "result_predates_staging"
    return True, "crossed"


class LatchState(str, Enum):
    ABSENT = "absent"
    VALID = "valid"
    INCOMPLETE = "incomplete"
    CONFLICT = "conflict"


def latch_state(primary: dict | None, backup: dict | None) -> LatchState:
    """Classify the two copies of the activation latch.

    A latch is honored only when both copies exist and agree.  A primary
    without its backup is an interrupted crossing: projects stay held and
    the next verified deliberate shutdown re-proves the boundary.  Copies
    that disagree, or a backup without a primary, are preserved for the
    operator and also keep projects held.
    """
    if primary is None and backup is None:
        return LatchState.ABSENT
    if primary is not None and backup is None:
        return LatchState.INCOMPLETE
    if primary is not None and primary == backup:
        return LatchState.VALID
    return LatchState.CONFLICT


def project_held(boundary: DeploymentBoundary, latch: dict | None, backup: dict | None) -> bool:
    """True while the declared project must stay held for this session."""
    if latch_state(latch, backup) is not LatchState.VALID:
        return True
    return boundary.boundary_id not in latch.get("crossed", ())
