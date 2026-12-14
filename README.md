# Supervisor Public

A sanitized architectural model of a self-recovering automation supervisor.

This repository publicly represents the architecture, state flow, recovery philosophy, and engineering decisions behind a private production supervisor that coordinates 25+ long-running automation projects across a part-time workstation and an always-on cloud host. It is not the production system itself.

![Monitor-only view rendered from the public model](assets/monitor-only.png)

## What the Supervisor does

The Supervisor is not one automation script. It is a two-process orchestration system that manages the full lifecycle of automation projects: scheduling, process ownership, failure detection, recovery, coordinated shutdowns, deployment, multi-host ownership, and repository publication.

The production implementation runs on Windows. It coordinates always-on live workers, scheduled verification jobs, and manually launched local tools. It enforces single-instance locking, adaptive polling, network-aware scheduling, PID-reuse-safe process identity, multi-phase stop transactions, work-liveness checks, and machine-readable decision auditing. Since the last public update it also runs as a small fleet: one always-on cloud Supervisor and part-time workstation Supervisors, with exactly one owner host per project and no automatic failover.

This public model communicates the same concepts through a lightweight, deterministic state machine and a few small decision modules. Nothing in it spawns a process, opens a socket, or writes a file.

## Architecture

```mermaid
flowchart TD
    subgraph "Manager Process"
        A["Outer Loop"] --> B["Heartbeat Monitor"]
        B --> C["Engine Restart (hung, not slow)"]
        A --> D["Terminal UI"]
        A --> E["Sleep / Wake Control"]
    end
    subgraph "Engine Process"
        F["Scheduler Loop"] --> G["Network Coordinator"]
        F --> H["Scheduled Jobs Manager"]
        F --> I["Project Lifecycle"]
        F --> J["Decision Summary"]
        F --> K["Work Liveness"]
        F --> L["Fleet Hold Enforcement"]
    end
    subgraph "Process Host"
        M["Pseudo-terminal Backend"] --> P["Child Process"]
        N["Pipe Backend"] --> P
        O["Detached Backend"] --> P
        Q["PID + Birth Identity"] --> P
    end
    subgraph "Subsystems"
        R["Stop Transactions"]
        S["Repo Publication + Sync"]
        T["Auto Update + Deployment Boundaries"]
        U["Auto Sign-In"]
        V["Remote Gateway (separate process)"]
        W["Emergency Line"]
        X["Fleet Heartbeats"]
    end

    A -->|"watchdog"| F
    F --> M
    I --> R
    H --> Y["Component Recovery"]
    H --> Z["Host Resource Gate"]
    F --> S
    F --> T
    F --> U
    V -->|"loopback, signed"| F
    F --> X
    F --> W
```

The manager process runs an outer loop that watches the engine's heartbeat. If the heartbeat stops advancing within the timeout, the manager restarts the engine. The engine reports progress from inside long steps, so a slow cycle on a starved host is not mistaken for a hung one. The engine runs the scheduling loop and makes every decision. The UI renders engine state and submits guarded commands; it owns no safety policy.

## Lifecycle

Projects move through explicit states. Every transition is validated against one table (`LEGAL_TRANSITIONS` in `model.py`).

```mermaid
stateDiagram-v2
    [*] --> READY
    READY --> STARTING : schedule
    READY --> HELD : hold applied
    READY --> PAUSED : operator hold
    READY --> REPAIR_REQUIRED : attempt budget empty
    STARTING --> RUNNING : process confirmed
    STARTING --> COOLDOWN : temporary failure
    STARTING --> REPAIR_REQUIRED : durable failure
    STARTING --> STOPPED : launch failed
    STARTING --> STOPPING : stop requested
    RUNNING --> STOPPING : stop, stall restart or hold
    RUNNING --> COOLDOWN : temporary failure or unexpected exit
    RUNNING --> REPAIR_REQUIRED : durable failure
    RUNNING --> PAUSED : network loss or operator hold
    RUNNING --> STOPPED : process exited
    RUNNING --> RECOVERING : unclean shutdown
    STOPPING --> STOPPED : exit verified
    STOPPING --> HELD : exit verified under hold
    STOPPING --> RECOVERING : interrupted shutdown
    STOPPED --> RECOVERING : unclean session detected
    STOPPED --> READY : relaunch eligible
    STOPPED --> HELD : hold applied
    COOLDOWN --> READY : cooldown expired
    COOLDOWN --> REPAIR_REQUIRED : budget exhausted
    COOLDOWN --> HELD : hold applied
    COOLDOWN --> PAUSED : operator hold
    REPAIR_REQUIRED --> READY : operator acknowledgment
    REPAIR_REQUIRED --> HELD : hold applied
    REPAIR_REQUIRED --> PAUSED : operator hold
    REPAIR_REQUIRED --> RECOVERING : unclean session detected
    RECOVERING --> READY : inspection clean
    RECOVERING --> STOPPED : process absent, cleared
    RECOVERING --> REPAIR_REQUIRED : ownership ambiguous
    RECOVERING --> RUNNING : process re-adopted
    PAUSED --> READY : last pause cause cleared
    PAUSED --> STOPPING : hold applied to a parked process
    PAUSED --> STOPPED : operator stop
    HELD --> READY : last hold cause cleared
```

| State | Meaning |
|-------|---------|
| READY | Eligible for scheduling. Not running, not in cooldown, not held. |
| STARTING | Launch initiated. Process identity being confirmed within the starting window. |
| RUNNING | Process confirmed alive with verified PID + birth marker identity. |
| STOPPING | Graceful stop requested. Awaiting child acknowledgment and exit verification. |
| STOPPED | Process confirmed exited. Completion proof verified. |
| COOLDOWN | Temporary failure or unexpected exit. Waiting for a timer before retry. |
| REPAIR_REQUIRED | Durable failure or exhausted attempt budget. Not auto-retried. |
| PAUSED | Parked at a safe boundary by network loss and/or an operator hold. Causes stack. |
| RECOVERING | Prior session unclean. Ownership unverified. Held until inspection completes. |
| HELD | Must not run on this host: another host owns it, or its new code waits behind a deployment boundary. Causes stack. |

Key design principle: **a failed state never auto-resolves downward in severity.** Repair-required projects stay visible until real fix evidence or an explicit operator acknowledgment returns them to the eligible queue. Pause and hold causes are recorded per project, so clearing one cause (the network came back) never silently clears another (the operator's hold).

## Process ownership

The Supervisor must know which process belongs to which managed project. A PID alone is not enough.

The production implementation verifies process identity through PID plus the process creation timestamp (birth marker). A live process with a different birth time proves the original exited and the operating system reused its PID. Before adopting a process, the Supervisor also verifies that argv and working directory match the expected launch. When a process cannot be read at all, it keeps blocking a duplicate-sensitive launch unless a rights-free proof shows it cannot be that job.

After a stop, a survivor check looks for children the run started late (for example a watchdog that respawned its worker between listing and terminating the tree). An observed exit of the launched PID never clears its own process tree.

## Completion verification

Process exit is not proof that work succeeded.

- **Process exited**: the child process is no longer running.
- **Work completed**: a fresh, identity-bound, timestamp-correlated artifact confirms the operation succeeded.

A stale completion marker, partial output, or exit code zero from an unknown run is never accepted as proof. Evidence older than the active attempt is never bound to it.

## Stop transactions

Stopping a project is a multi-phase transaction with cryptographic evidence:

```mermaid
flowchart LR
    A["prepared"] --> B["request_published"]
    B --> C["child_acknowledged"]
    C --> D["persistence_in_progress"]
    D --> E["child_receipt_verified"]
    E --> F["process_exit_verified"]
    F --> G["cleanup_pending"]
    G --> H["complete"]
    E --> I["attention_required"]
    F --> I
    G --> I
    H --> J["orphaned"]
```

| Phase | What happens |
|-------|-------------|
| prepared | Stop request written durably with schema version, request ID, and timestamp |
| request_published | Child process notified of the stop request |
| child_acknowledged | Child confirms it received the stop signal |
| persistence_in_progress | Child flushes its state to disk |
| child_receipt_verified | SHA-256 digest of the child's receipt is validated against the request |
| process_exit_verified | PID + birth marker identity confirmed as exited |
| cleanup_pending | Browser sessions and orphan processes cleaned up |
| complete | Transaction finalized, project marked stopped |

Failed transactions enter `attention_required` or `orphaned` rather than claiming success. The scheduler cannot relaunch a project while its stop transaction is unresolved. Emergency stops are journaled with their exact process set, so a later manager can still release them. Forced termination is a last tier, and it is refused for any job whose own ledger cannot prove that no irreversible operation is in flight.

When the operator asks for Restart, Shutdown, or Quick Shutdown, the newest explicit choice wins in either direction. Closing the window is only an implicit request: it can join or strengthen the operator's choice, never replace it.

## Retry, repair, and the attempt budget

The Supervisor separates temporary failures from failures that need a person.

```mermaid
stateDiagram-v2
    [*] --> RUNNING
    RUNNING --> COOLDOWN : temporary failure (spends one attempt)
    COOLDOWN --> READY : cooldown expired
    RUNNING --> REPAIR_REQUIRED : durable failure
    READY --> REPAIR_REQUIRED : attempt budget empty
    REPAIR_REQUIRED --> READY : operator acknowledgment or verified fix
```

- **Attempt budget.** Each temporary failure spends one attempt. A verified completion or an operator repair refills the budget. An empty budget latches the project as repair-required instead of retrying it forever.
- **Unexpected-exit ladder.** A process that dies on its own waits on a per-project ladder of short delays (for example 30 s, 60 s, 120 s, 300 s), then the full cooldown for every further exit. A one-off crash recovers in seconds; a crash loop slows to one retry per cooldown. The streak starts over only after a run that proved itself stable.
- **Broken-run latch.** A scheduled job that reports a failure or attention marker is latched. Only a newer commit that changes code or configuration, or a strictly newer verified success, releases it. A commit that only adds runtime data is treated as a red flag, not a fix.

## Work liveness

A process can be alive and doing nothing. Each live project can declare progress signals (a timestamp field, a file's modification time, the newest file in a folder, a failure streak, a declared deadline) measured in host-awake time.

```mermaid
flowchart TD
    A["Progress signal stale"] --> B{"Restart policy on?"}
    B -->|"No"| C["Raise attention; owner must act"]
    B -->|"Yes"| D{"In-flight boundary clear, read twice?"}
    D -->|"No"| E["Defer; keep running"]
    D -->|"Yes"| F["Re-read at action boundary"]
    F --> G["Graceful restart"]
```

A stalled project is restarted only when its own ledger proves no irreversible operation is in flight, read twice some seconds apart and once more at the action boundary. Restarts are bounded per window. A signal can be marked attention-only: it raises attention but never makes the job a restart candidate.

## Network coordination

| State | Behavior |
|-------|----------|
| ONLINE | Normal operation. All projects eligible. |
| SUSPECT | Connectivity degraded. New starts deferred. |
| OFFLINE_BACKOFF_1..3 | Escalating backoff. Running projects paused at safe boundaries. |
| OFFLINE_GRACEFUL_STOP | All projects gracefully stopped. |
| WAITING_FOR_NETWORK | Waiting for connectivity to return. |
| RECOVERY_AFTER_NETWORK_RETURN | Network restored. Reconciling project state. |

Recovery requires a stable-online window. A circuit breaker scopes repeated network pauses so one flapping dependency does not stall everything.

## Scheduled jobs

Scheduled jobs run on their own scheduler with a longer cadence than live workers.

- **Component recovery.** A job with independent components can split a failed component into a separate manual-only retry while the healthy component completes. A partial success never satisfies the full-run contract.
- **Prerequisites.** A job can require a fresh verified completion of another job within a maximum age. Cycles, self-dependencies, and unknown jobs are rejected at load.
- **Repair actions.** Authentication failures can trigger operator-started repair sessions with their own state machine. Typed answers during interactive sign-in are redacted from every log and scrollback copy on disk.
- **Exclusive resources.** Jobs declare shared resources (browser profiles, debugging ports, machine-wide locks), and no two jobs hold the same one at once.
- **Terminal health.** Output is checked for issue patterns, expected-wait patterns, and idle stalls.
- **Host resource gate.** CPU is smoothed with an exponentially weighted moving average, a single spike does not reset the stable window, and a free-memory floor applies (a heavy job can raise its own floor). After a long starvation the gate opens a guaranteed one-at-a-time window so scheduled work cannot be postponed forever.

## Power and polling

| Battery (on battery power) | Action |
|---|---|
| below 20% | No new scheduled starts; running work continues |
| below 15% | Safe shutdown: verified stops, publication, archive |
| below 10% | Quick shutdown |
| relaunch at 30% | Live work only |
| relaunch at 40% | Scheduled work resumes (durable latch) |

| Polling mode | Interval | When used |
|------|----------|-----------|
| Active | 10 s | Work in progress |
| Quiet | 30 s | Nothing running, something due soon |
| Deep idle | 60 s | Nothing due for 20+ minutes |

Polling transitions follow activity categories, not changing display numbers. One process-table snapshot per cycle feeds every subsystem.

## Process hosting

| Backend | Use | Survives a hard manager death? |
|---|---|---|
| Pseudo-terminal | Interactive terminals and sign-in flows | No |
| Pipe | Headless workers | No |
| Detached | Long-running workers that must outlive the manager | Yes |

A detached worker runs outside the manager's terminal and job object, so a hard manager death no longer ends it. The next manager adopts it by exact identity plus argv and working directory, or holds the slot and reports it. It never starts a second instance. Output is tailed from the worker's own file at a recorded offset. The launch route is recorded in a durable receipt.

## Authentication lifecycle

```mermaid
flowchart TD
    A["Read-only auth verify"] --> B{"State?"}
    B -->|"LOGGED_OUT"| C["Automatic re-authentication"]
    B -->|"LOGGED_IN / TRANSIENT / UNKNOWN"| D["No action"]
    C --> E{"Child-owned budget left?"}
    E -->|"Yes"| F["Re-authenticate"]
    E -->|"No"| G["Escalating cooldown, then page if still signed out"]
```

Only a confirmed logged-out state triggers automatic re-authentication. Verifies wait while another job owns the same browser profile or machine-wide lock.

## Running on more than one host

The production Supervisor now runs on two kinds of host: a part-time, battery-powered workstation and an always-on cloud Windows host. Both run the same code. A small role marker outside version control says which role a machine has; a missing marker means the workstation default, and anything malformed fails closed. Each host has its own configuration overlay and its own project availability list, and a cloud host refuses a production start without one.

### One owner per project

Duplicate execution is the main risk: single-instance locks are per machine, so nothing local stops the same worker from running on two hosts. The fleet layer closes that gap.

```mermaid
sequenceDiagram
    participant M as Member Supervisor
    participant G as Member Guard
    participant H as Hub (cloud)
    M->>H: signed heartbeat (state summary, lifecycle events)
    H-->>M: accepted / refused (signature, window, replay)
    G->>H: signed claims request
    H-->>G: signed claims (projects the hub owns)
    G->>G: claims - overrides = holds
    M->>M: refuse starts for held projects
    M->>M: verified stop for held projects already running
```

- **Members push, the hub never connects out.** Heartbeats carry an HMAC signature, a timestamp inside a freshness window, and a per-session sequence number. Lifecycle events wait in an outbox until the hub accepts them, so a stop that happened while the hub was unreachable still arrives.
- **Claims become holds.** The hub publishes which projects it owns. A separate guard process on each member turns verified claims into holds. The member's own Supervisor enforces them through its normal verified-stop path. The guard itself never stops or kills anything.
- **Unknown is not empty.** If the member has never read a verified claims document since it started, ownership is unknown and every new start is refused. A verified empty claim releases that refusal.
- **Overrides are explicit.** The owner can lift a hold for one project with a reason and an optional expiry. While the claim stands, the project is reported as "both may run" on every pass.
- **No automatic failover.** The hub never runs a lost member's projects, and nothing ever starts a project on another host. Which host runs what stays a configuration decision.

| Member state | Meaning |
|---|---|
| online | Heartbeat inside the lost window |
| draining | Online and stopping its children |
| stopped | Its last word was a clean stop, with the reason |
| restarting | Stopped with a restart reason, inside the grace period |
| restart_overdue | Said it was restarting, did not come back in time |
| lost | Silent without saying it was stopping |
| never_seen | No message yet |

### Handover and repositories

Moving a project between hosts is one project at a time: verified stop on the old owner, publication finishes, the ownership change is committed, the new owner restarts and watches one full cycle. Rollback is the same in reverse. Each repository has exactly one writer host, and each Supervisor archives its runs into its own directory so two writers never touch the same files.

## Changing a live system

| What changed | How it reaches a running host | What it stops |
|---|---|---|
| A live worker's repository | Automatic update after every safety condition holds | Only that folder's running workers: stop, fast-forward, build, start |
| A scheduled job's repository | Automatic update while none of its jobs run | Nothing |
| Supervisor UI-only files | UI repin: the running manager reloads its UI modules | Nothing |
| The remote web client | Frontend repin; the gateway restarts cooperatively | Only the gateway |
| Any other Supervisor file | `self-update`: verified stop, fast-forward only, then start | The whole Supervisor, cooperatively |

- Updates fast-forward only. They never reset, rebase, force-push, switch branches, or overwrite a dirty file.
- An operator can freeze a project's updates with a reason and expiry; the running Supervisor reads the freeze every cycle.
- An update that waits on a live worker or on folder state for over an hour raises one owner attention, once.
- An update build writes a durable pending receipt first, so a build interrupted by a manager death finishes itself next session. A failed build rolls back.
- A failed UI reload restores every module exactly. Rollback of anything else is a pushed revert followed by the same update path.

### Deployment boundaries

New code can land on disk while an older Supervisor still runs. A crash relaunch must not switch a newly enabled project on at a moment nobody chose.

```mermaid
flowchart LR
    A["Change staged with boundary"] --> B["Project HELD"]
    B --> C{"First launch after verified deliberate shutdown completed after staging?"}
    C -->|"No (crash relaunch, no proof, too early)"| B
    C -->|"Yes"| D["Write latch: two identical copies"]
    D --> E["Project runs normally"]
```

The latch is honored only when both copies exist and agree. A primary without its backup is an interrupted crossing, and the next verified deliberate shutdown re-proves it. The remedy for a refusal is always the same: shut down deliberately and start again. Moving the staging time earlier is never a remedy.

## Repository management

| Publication policy | Behavior |
|--------|----------|
| child_then_supervisor_fallback | Child publishes first; the Supervisor publishes if the child fails |
| supervisor_only | Only the Supervisor publishes |
| publication_exempt | No automatic publication |

Publication validates path, remote, and branch, fetches, integrates safely, pushes, fetches again, and compares exact local and remote SHAs. A successful push message alone is not proof. Run archives use a write-ahead marker bound to the exact commit, ref, and remote, and the marker clears only after post-verification. Blocked filename patterns (`.env`, `*.pem`, `*.key`, `id_rsa`) are rejected automatically. Independent repositories are verified in a bounded worker pool at shutdown.

## Remote control

```mermaid
flowchart TD
    A["Allowlisted identity"] -->|"private, identity-aware proxy"| B["Gateway process (loopback only)"]
    B -->|"signed, replay-protected"| C["Authority (inside Supervisor)"]
    C --> D["Existing control queue"]
    D --> E["Managed projects"]
```

The gateway is a separate process. It survives Supervisor restarts, validates identity, origin, CSRF, rate, and body limits, stores command history, and serves a pinned client build. The authority exists only with the Supervisor and maps reviewed commands onto the same control queue the local UI uses. Both listeners bind loopback only. There is no public listener, shell, arbitrary path, or arbitrary Git operation.

**Reviewed command lifecycle** (modeled in `commands.py`):

1. **Prepare** has no effect. It checks policy, target, capability, and state, and records what the operator is about to confirm.
2. A repeated idempotency key with identical content returns the same preparation; different content is refused.
3. **Submit** re-checks everything. Supervisor-wide commands bind to the exact reviewed revision. One-project commands bind to the session plus that project's own state fingerprint, so unrelated activity on a busy host does not invalidate a confirmation. A new Supervisor session refuses every preparation.
4. One dispatch per command. An uncertain outcome after the dispatch boundary becomes `unknown`, which is query-only and never replayed.
5. `verified_success` requires fresh source evidence. Queued is not done.

**Policy.** Deployment starts read-only. Authorization needs the action's tier enabled and the exact action key granted. A dangerous action also needs its exact key in a separate dangerous list; there is no category-wide switch. Policy never overrides a blocked capability, stale state, monitor-only mode, ownership ambiguity, or recovery.

| Command | Tier | Description |
|---------|------|-------------|
| pause / resume | routine | Pause or resume all automation |
| startProject | routine | Start one project |
| softStopProject / restartProject | disruptive | Gracefully stop or restart one project |
| updateProject | disruptive | Update one project to the latest pinned commit |
| runDaily / rerunDaily / stopDaily | routine / disruptive | Run, rerun, or cooperatively stop a scheduled job |
| enableProject / disableProject | routine | Session or permanent availability |
| stopAll / restartEligible | disruptive | Fleet-wide stop or restart on this host |
| restartSupervisor / shutdownSupervisor | admin | Verified restart or safe shutdown |

Offline Start is the only mutation without live authority. It requires proven absence of the Supervisor, no same-boot shutdown hold, pinned code, exact task definitions, and exact script hashes.

## Emergency line

Routine events go to an ordinary notification stream. A separate paging line speaks only when a person must act, and it is quiet by construction (modeled in `emergency.py`):

| Kind | Condition | Seen continuously for |
|---|---|---|
| signed_out | Needs a human sign-in that automatic sign-in could not do | 20 min |
| stopped | Should run, is not running, nothing scheduled to start it | 15 min |
| stalled | Running, doing no work, restart policy off | 3 min after the signal's own stale limit |
| silent | A Supervisor stopped ticking or a fleet member went quiet | short hold |

It reads only the Supervisor's structured state, never log text. Cooldowns with an expiry, retries in progress, planned stops, switched-off or fleet-held projects, and anything that clears by itself never page. When in doubt it is not an emergency.

## Observability

Every decision produces structured information: timestamp, severity, component, project, operation, event, decision, reason, state transition, and attempt number. Each cycle writes a machine-readable decision summary with all safety inputs. Every hosted child gets a one-line stop reason under its exit line ("stopped by Supervisor: switching mode", "stopped itself: needs manual check"). Free text that leaves the host (remote snapshots, fleet digests) is bounded and redacted: credential, cookie, token, webhook, private-path, and bidirectional-control shaped content is removed.

## Failure isolation

One project failing does not corrupt unrelated projects. Each project keeps independent state, cooldown timers, attempt counters, shutdown latches, and repair latches. A repository update failure cannot crash the Supervisor or stop unrelated workers. Fleet, gateway, and paging failures are logged and swallowed; they never stop the Supervisor.

## Recovery philosophy

The design principle is not "if something crashes, restart it."

The Supervisor first determines what state the system is actually in, verifies ownership and identity where necessary, and only then decides whether recovery is safe. After an unexpected shutdown:

1. Load persisted state, with mirrored backups for safety-critical files
2. Determine whether the previous session ended cleanly
3. Inspect persisted ownership records and launch receipts (including detached workers)
4. Reconcile against current processes by exact PID + birth marker
5. Treat a status written by a dead previous run as that run's, not as a second owner
6. Arm recovering projects one per cycle, with load-aware readiness windows
7. Hand a project that keeps failing recovery back to normal supervision with its cooldown in place
8. Hold unsafe or ambiguous projects; only then enter normal scheduling

## Design principles

1. **Safety over throughput.** Preventing duplicate or incompatible actions comes before starting work quickly.
2. **Fail-closed ambiguity.** When state, markers, telemetry, or ownership are uncertain, hold the current safe state. Never guess.
3. **Evidence-based completion.** Exit codes and generic success lines are never trusted alone.
4. **One owner per process, one owner host per project.** No duplicate launches, no split brain, no automatic failover.
5. **PID-reuse-safe identity.** Every process match combines PID and creation time.
6. **Archetype-separated lifecycles.** Live, scheduled, and local projects share a registry but not lifecycle contracts.
7. **Immutable proof artifacts.** Receipts are versioned; mutable views update only after proof is published.
8. **Bounded everything.** Attempt budgets, retry ladders, restart windows, backoff levels, worker pools, and log reads are finite.
9. **Uncertain outcomes are never replayed.** Unknown means query-only.
10. **Quiet alerts.** Attention is raised once per episode; paging is reserved for conditions a person must fix.
11. **Recovery is explicit.** After an unclean shutdown the system inspects and reconciles before it resumes.
12. **Observability is structural.** Every decision leaves a structured audit trail.

## Running the demo

Use `python3` instead of `python` where the latter is unavailable. Use the monitor's `--once` form in automation; the bare command refreshes interactively. See [the public example reference checklist](docs/example-reference.md) for offline verification, sample configuration, platform caveats, and the compatibility shims.

```bash
python demo.py                          # Run the demonstration scenario
supervisor-demo                         # Or with the installed entry point
python monitor.py --once                # View the monitor display (single frame)
python monitor.py                       # View the monitor display (refreshing loop)
python scripts/render_monitor_png.py    # Re-render assets/monitor-only.png (needs Pillow)
```

The demo exercises scheduling, network recovery, the retry ladder, work liveness, repair-required state, fleet holds, graceful stop, and unclean-shutdown recovery, then prints one line per subsystem decision (fleet, deployment boundary, paging, host gate, battery, remote commands). No processes are spawned and no external state is modified.

## Checking example and release reproducibility

The repository includes an offline check that copies the tracked source into two clean synthetic directories, runs the documented examples, builds the sdist and wheel through the declared PEP 517 backend, installs the wheel into fresh virtual environments, runs `supervisor-demo`, and compares the results. It does not use credentials, accounts, marketplaces, network services, or private runtime data.

On Linux or macOS, a controlled run uses an isolated Python environment and an exact build-backend version:

```bash
REPRO_ENV="${TMPDIR:-/tmp}/supervisor-public-repro-env"
python3 -m venv "$REPRO_ENV"
"$REPRO_ENV/bin/python" -m pip install setuptools==80.9.0
"$REPRO_ENV/bin/python" scripts/check_reproducibility.py
```

Installing the pinned build backend is the setup step. The check itself is offline. It uses `git ls-files` to define the tracked input, so run it from a git checkout; an extracted sdist is not sufficient. It fixes `SOURCE_DATE_EPOCH=0`, `TZ=UTC`, `LC_ALL=C`, `PYTHONHASHSEED=0`, `PYTHONDONTWRITEBYTECODE=1`, and `PYTHONNOUSERSITE=1` for child commands, and both synthetic copies use the same Python interpreter and setuptools version. It prints a JSON report and exits nonzero if the two copies diverge.

A `PASS` means the example output, installed entry point output, dependency metadata, ordered archive member metadata, file contents, and raw wheel checksum matched in those two controlled copies. With setuptools 80.9.0 the raw `.tar.gz` bytes still contain build-time gzip/tar timestamp and ownership metadata, so the check compares a canonical sdist digest rather than claiming byte-for-byte sdist reproducibility. This is a finite local check, not a whole-system reproducibility guarantee: exact bytes can still depend on the Python implementation/version, setuptools version, zlib version, operating system, architecture, filesystem modes, and line-ending behavior. Windows virtual environments use `Scripts\python.exe` instead of `bin/python`; Windows checkout and archive permission behavior was not part of the Linux verification.

## Running the tests

```bash
python -m unittest discover -s tests -v
```

## Project layout

```
src/supervisor_public/
  __init__.py       Package exports
  model.py          Project states, pause and hold causes, transition rules
  engine.py         Supervisor engine (state machine + decisions)
  fleet.py          Hub/member states, signed heartbeats, claims and holds
  deployment.py     Deployment boundaries and the two-copy activation latch
  emergency.py      Emergency paging classifier and hold timer
  host_gate.py      Host resource gate and battery tiers
  commands.py       Reviewed remote commands and action policy
  cli.py            Demo scenario runner
  monitor.py        Terminal monitor display

tests/
  test_examples.py     Published example entry-point checks
  test_engine.py       Engine transitions, run modes, budget, ladder, liveness, holds
  test_subsystems.py   Fleet, deployment, paging, host gate, remote commands
  test_monitor.py      Monitor safety invariants
  test_public_copy.py  Documentation checks and a generic leak guard
  test_reproducibility.py  Canonical archive digest edge cases

scripts/
  check_reproducibility.py  Offline two-copy example/release reproducibility check

docs/
  architecture.md   Detailed architecture documentation
  example-reference.md  Offline example verification checklist
```

## Public vs private

This repository is a sanitized public architectural model. It communicates the same major concepts, state flows, and engineering decisions as the production Supervisor while containing no private infrastructure, project names, hosts, accounts, credentials, URLs, business logic, or other sensitive information. Numbers shown (timeouts, thresholds, ladders) are representative.

The production implementation adds real process hosting through Windows pseudo-terminals and detached launches, multi-phase stop transactions with SHA-256 evidence digests and cross-process mutexes, unclean-session recovery with orphan detection, a network coordinator with escalating backoff, a scheduled-jobs manager with component recovery and repair sessions, a separate remote gateway with reviewed commands, a signed multi-host fleet with ownership holds, deployment boundaries, live update paths, an emergency paging line, a Textual terminal UI, and a two-process manager/engine split.

The engineering in this repository is real. The example projects are generic.

## License

MIT
