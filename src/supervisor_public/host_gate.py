"""Host resource gate and battery tiers for scheduled work.

Scheduled (daily) jobs are opportunistic: they should run when the host has
room, not compete with live work for the last few hundred megabytes.  The
production Supervisor smooths CPU with an exponentially weighted moving
average, requires a stable window before admitting a job (a single spike
does not reset it), enforces a free-memory floor, and guarantees forward
progress: after a long starvation it opens a one-at-a-time window with a
lower bar so a busy host cannot postpone scheduled work forever.

Battery policy is tiered and uses strict "below" comparisons.  Live work
keeps running longer than scheduled work, and recovery after a low-battery
shutdown waits for a higher charge than the shutdown threshold so the host
does not oscillate.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum


@dataclass
class HostGate:
    alpha: float = 0.3
    cpu_limit_percent: float = 70.0
    stable_seconds: float = 120.0
    spike_tolerance: int = 1
    min_free_mb: float = 768.0
    starvation_seconds: float = 4 * 3600.0
    ewma: float | None = None
    _stable_since: float | None = None
    _spikes: int = 0
    _starved_since: float | None = None

    def observe(self, cpu_percent: float, free_mb: float, now: float, *, job_free_mb: float | None = None) -> str:
        """Feed one sample; returns ``"admit"``, ``"admit_guaranteed"`` or ``"wait"``.

        ``job_free_mb`` lets a heavy job declare a higher memory floor than
        the host default.
        """
        self.ewma = cpu_percent if self.ewma is None else self.alpha * cpu_percent + (1 - self.alpha) * self.ewma
        if self._starved_since is None:
            self._starved_since = now
        floor = max(self.min_free_mb, job_free_mb or 0.0)

        if self.ewma <= self.cpu_limit_percent:
            self._spikes = 0
            if self._stable_since is None:
                self._stable_since = now
        elif self._stable_since is not None and self._spikes < self.spike_tolerance:
            self._spikes += 1
        else:
            self._stable_since = None
            self._spikes = 0

        stable = self._stable_since is not None and now - self._stable_since >= self.stable_seconds
        if stable and free_mb >= floor:
            self._starved_since = None
            return "admit"
        if now - self._starved_since >= self.starvation_seconds and free_mb >= floor:
            self._starved_since = None
            return "admit_guaranteed"
        return "wait"


class BatteryAction(str, Enum):
    NORMAL = "normal"
    NO_NEW_SCHEDULED = "no_new_scheduled_starts"
    SAFE_SHUTDOWN = "safe_shutdown"
    QUICK_SHUTDOWN = "quick_shutdown"


def battery_action(percent: float, *, on_battery: bool) -> BatteryAction:
    """Which battery tier applies.  Shutdown tiers apply only on battery."""
    if on_battery and percent < 10:
        return BatteryAction.QUICK_SHUTDOWN
    if on_battery and percent < 15:
        return BatteryAction.SAFE_SHUTDOWN
    if percent < 20:
        return BatteryAction.NO_NEW_SCHEDULED
    return BatteryAction.NORMAL


def relaunch_scope(percent: float) -> str:
    """After a low-battery shutdown: what the recovery watchdog may bring back."""
    if percent >= 40:
        return "live_and_scheduled"
    if percent >= 30:
        return "live_only"
    return "nothing"
