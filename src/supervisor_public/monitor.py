"""Terminal monitor display for the Supervisor.

The real Supervisor uses a Textual/Rich-based terminal UI that renders
live engine state and submits guarded operator commands.  The UI owns no
safety policy; it only renders engine state.  This public representation
renders a static monitor-only display to demonstrate the monitoring
concept without any write access.
"""

from __future__ import annotations

import argparse
import os
import sys
import time


WIDTH = 96


def _row(text: str = "") -> str:
    content = f" {text}" if text else ""
    return "|" + content[: WIDTH - 2].ljust(WIDTH - 2) + "|"


def _divider(title: str = "") -> str:
    if not title:
        return "+" + "-" * (WIDTH - 2) + "+"
    label = f" {title} "
    return "+" + label + "-" * (WIDTH - 2 - len(label)) + "+"


def render_monitor() -> str:
    """Render a stable monitor-only screen using representative state."""
    lines = [
        "+" + "-" * (WIDTH - 2) + "+",
        _row("SUPERVISOR PUBLIC"),
        _row("Monitor-only view | no external processes or services"),
        _divider("SYSTEM"),
        _row("Mode              MONITOR ONLY        Automation decisions     DISABLED"),
        _row("Host role         FLEET MEMBER        Run mode                 NORMAL"),
        _row("Network           SIMULATED / READY   Resource gate            ADMITTING"),
        _row("Recovery          CONSISTENT          Duplicate-start guard    ARMED"),
        _row("Process ownership PID-reuse-safe      Deployment boundary      CROSSED"),
        _divider("MANAGED PROJECTS"),
        _row("PROJECT              STATE         PRIORITY   WORK LIVENESS   LAST DECISION"),
        _row("worker-alpha         IDLE          HIGH       fresh           waiting for eligible work"),
        _row("worker-beta          IDLE          NORMAL     fresh           schedule window not due"),
        _row("scheduled-sync       HELD          NORMAL     -               owned by the cloud hub"),
        _divider("FLEET (this member's guard)"),
        _row("Hub               cloud-hub           Claims                   VERIFIED, 20s old"),
        _row("Holds             scheduled-sync      Overrides                NONE"),
        _row("Heartbeat outbox  EMPTY               Last delivery            ACCEPTED"),
        _divider("SUPERVISOR DECISION LOG"),
        _row("INFO  State snapshot validated; recovery is not required."),
        _row("INFO  Fleet claims verified; one project held on this host."),
        _row("INFO  Emergency line quiet: no condition has held past its threshold."),
        _row("INFO  Monitor-only invariant verified; writes and launches are blocked."),
        _divider(),
        _row("Status: healthy and observing only. Press Ctrl+C to close."),
        "+" + "-" * (WIDTH - 2) + "+",
    ]
    return "\n".join(lines)


def clear_screen() -> None:
    """Clear the interactive terminal for the next monitor frame."""
    if os.name == "nt":
        os.system("cls")
    else:
        sys.stdout.write("\x1b[2J\x1b[H")


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        description="Supervisor Public: monitor-only display"
    )
    parser.add_argument(
        "--once", action="store_true",
        help="render one frame and exit",
    )
    args = parser.parse_args(argv)
    if args.once:
        print(render_monitor())
        return
    try:
        while True:
            clear_screen()
            print(render_monitor())
            time.sleep(1)
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
