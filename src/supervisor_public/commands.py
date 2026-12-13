"""Reviewed remote commands: prepare, confirm, submit, prove.

The production Supervisor accepts remote commands through a gateway process
that is separate from the Supervisor itself.  The gateway survives a
Supervisor restart; an authority inside the Supervisor maps reviewed
commands onto the same control queue the local UI uses.  This module models
the command lifecycle and the authorization rules, not the transport.

Rules this model keeps:

- Prepare has no effect.  It validates the action against policy and current
  state and records what the operator is about to confirm.
- A repeated idempotency key with identical content returns the same
  preparation; the same key with different content is refused.
- Submit re-checks everything.  A Supervisor-wide command binds to the exact
  state revision the operator reviewed.  A one-project command binds to the
  session plus that project's own state fingerprint, so unrelated activity
  on a busy host does not invalidate a confirmation, but any change to the
  target project does.  A new Supervisor session refuses every preparation.
- Exactly one dispatch per command.  If the outcome is uncertain after the
  dispatch boundary (transport loss, malformed answer), the command becomes
  ``unknown`` and is query-only.  It is never replayed.
- Success means fresh source evidence proved the result, not that the
  request was queued.
- Authorization is a conjunction: the action's tier must be enabled and the
  exact action key must be granted.  A dangerous action additionally needs
  its exact key in the dangerous list; there is no category-wide switch.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from enum import Enum
from typing import Any

ACTION_TIERS: dict[str, str] = {
    "pause": "routine",
    "resume": "routine",
    "startProject": "routine",
    "softStopProject": "disruptive",
    "restartProject": "disruptive",
    "updateProject": "disruptive",
    "stopAll": "disruptive",
    "restartSupervisor": "admin",
    "shutdownSupervisor": "admin",
}


@dataclass(frozen=True)
class RemotePolicy:
    enabled_tiers: frozenset[str] = frozenset({"read"})
    enabled_actions: frozenset[str] = frozenset()
    dangerous_actions: frozenset[str] = frozenset()

    def authorize(self, action_key: str, *, dangerous: bool) -> tuple[bool, str]:
        action = action_key.split(":", 1)[0]
        tier = ACTION_TIERS.get(action)
        if tier is None:
            return False, "unknown_action"
        if tier not in self.enabled_tiers:
            return False, f"tier_disabled:{tier}"
        if action_key not in self.enabled_actions:
            return False, "action_not_granted"
        if dangerous and action_key not in self.dangerous_actions:
            return False, "dangerous_not_granted"
        return True, "authorized"


class CommandState(str, Enum):
    PREPARED = "prepared"
    VERIFIED_SUCCESS = "verified_success"
    VERIFIED_FAILURE = "verified_failure"
    REJECTED = "rejected"
    UNKNOWN = "unknown"
    EXPIRED = "expired"


def fingerprint(value: Mapping[str, Any]) -> str:
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    return "sha256:" + hashlib.sha256(encoded).hexdigest()


@dataclass
class Command:
    command_id: str
    action_key: str
    target: str | None
    session: str
    revision: int
    binding: str
    expires_at: float
    content: str
    state: CommandState = CommandState.PREPARED
    detail: str = ""


@dataclass
class CommandStore:
    policy: RemotePolicy
    ttl_seconds: float = 60.0
    retention: int = 256
    commands: dict[str, Command] = field(default_factory=dict)
    _by_key: dict[str, str] = field(default_factory=dict)

    def prepare(
        self,
        *,
        idempotency_key: str,
        action_key: str,
        session: str,
        revision: int,
        binding: str,
        now: float,
        dangerous: bool = False,
        params: Mapping[str, Any] | None = None,
    ) -> Command:
        """Record a no-effect review.  ``binding`` is the state the operator saw.

        For a one-project command it is that project's fingerprint; for a
        Supervisor-wide command pass the revision as the binding too.
        """
        target = action_key.split(":", 1)[1] if ":" in action_key else None
        content = fingerprint({"action": action_key, "params": dict(params or {}), "dangerous": dangerous})
        existing = self._by_key.get(idempotency_key)
        if existing is not None:
            command = self.commands[existing]
            if command.content != content:
                raise ValueError("idempotency key reused with different content")
            return command
        allowed, reason = self.policy.authorize(action_key, dangerous=dangerous)
        if not allowed:
            raise PermissionError(reason)
        command_id = "cmd-" + hashlib.sha256(f"{idempotency_key}|{content}".encode()).hexdigest()[:12]
        command = Command(command_id, action_key, target, session, revision, binding,
                          now + self.ttl_seconds, content)
        self.commands[command_id] = command
        self._by_key[idempotency_key] = command_id
        for key in list(self._by_key)[: max(0, len(self._by_key) - self.retention)]:
            self.commands.pop(self._by_key.pop(key), None)
        return command

    def submit(
        self,
        command_id: str,
        *,
        session: str,
        revision: int,
        binding: str,
        now: float,
        dispatch: Callable[[], str],
    ) -> Command:
        """Re-validate and dispatch at most once.

        ``dispatch`` returns ``"verified_success"``, ``"verified_failure"`` or
        ``"rejected_before_dispatch"``.  Anything else, or an exception, is an
        uncertain outcome and leaves the command ``unknown``.
        """
        command = self.commands[command_id]
        if command.state is not CommandState.PREPARED:
            return command
        refusal = self._refusal(command, session=session, revision=revision, binding=binding, now=now)
        if refusal:
            command.state = CommandState.EXPIRED if refusal == "expired" else CommandState.REJECTED
            command.detail = refusal
            return command
        try:
            outcome = dispatch()
        except Exception as exc:  # noqa: BLE001 - any post-boundary failure is uncertain
            command.state, command.detail = CommandState.UNKNOWN, f"dispatch_uncertain:{type(exc).__name__}"
            return command
        if outcome == "verified_success":
            command.state = CommandState.VERIFIED_SUCCESS
        elif outcome == "verified_failure":
            command.state = CommandState.VERIFIED_FAILURE
        elif outcome == "rejected_before_dispatch":
            command.state = CommandState.REJECTED
        else:
            command.state = CommandState.UNKNOWN
        command.detail = outcome
        return command

    @staticmethod
    def _refusal(command: Command, *, session: str, revision: int, binding: str, now: float) -> str:
        if now > command.expires_at:
            return "expired"
        if session != command.session:
            return "session_changed"
        if command.target is None and revision != command.revision:
            return "state_changed"
        if binding != command.binding:
            return "target_changed"
        return ""
