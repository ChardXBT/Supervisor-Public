# Architecture

This document describes the architecture of the Supervisor, a self-recovering automation manager. The production implementation handles real process control on Windows hosts; this public model demonstrates the same decision categories through a deterministic state machine and small decision modules. Each section names the public module that models it, where one exists.

## Two-process architecture

```mermaid
flowchart TD
    subgraph "Manager Process"
        A["Outer Loop"] --> B["Heartbeat Monitor"]
        B --> C["Engine Restart if Hung"]
        A --> D["Terminal UI"]
        A --> E["Sleep / Wake Control"]
    end
    subgraph "Engine Process"
        F["Scheduler Loop"] --> G["Network Coordinator"]
        F --> H["Scheduled Jobs Manager"]
        F --> I["Project Lifecycle"]
        F --> J["Decision Summary"]
    end

    A -->|"watchdog, 300s timeout"| F
```

The manager runs an outer loop that watches the engine's heartbeat. If the heartbeat does not advance within 300 seconds, the manager restarts the engine after a short delay. Long steps publish progress to a throttled cycle heartbeat, so a slow step on a starved host keeps the heartbeat alive while a truly hung step reports nothing. Bounded stop waits also publish the heartbeat, because a manager restart ends every worker hosted in its pseudo-terminal.

The manager restores its own console window if it was launched hidden, and window visibility commands never signal a process.

## Component overview

```mermaid
flowchart TD
    subgraph "Core Engine"
        A["Scheduler Loop"] --> B["Network Coordinator"]
        A --> C["Scheduled Jobs Manager"]
        A --> D["Project Lifecycle"]
        A --> E["Decision Summary"]
        A --> W["Work Liveness"]
        A --> X["Fleet Hold Enforcement"]
    end
    subgraph "Process Host"
        F["Pseudo-terminal Backend"] --> G["Child Process"]
        H["Pipe Backend"] --> G
        V["Detached Backend"] --> G
        I["PID + Birth Identity"] --> G
    end
    subgraph "Subsystems"
        J["Stop Transactions"]
        K["Repo Publication"]
        L["Repo Sync + Auto Update"]
        M["Auto Sign-In"]
        N["Remote Gateway"]
        O["Local Apps Manager"]
        P["Emergency Line"]
        Q["Fleet Sender"]
    end

    A --> F
    D --> J
    C --> R["Component Recovery"]
    C --> S["Repair Sessions"]
    C --> T["Exclusive Resources"]
    C --> U["Host Resource Gate"]
    A --> K
    A --> L
    A --> M
    N -->|"loopback, signed"| A
    O --> G
    A --> P
    A --> Q
```

## Project model

There are three project families. They share one registry and one availability switchboard but keep separate lifecycle contracts:

- **Live workers**: long-running, with process inspection, terminal panes, stop requests, cooldowns, exact exit verification, work liveness, and unclean-session recovery. Some pairs of workers have companion rules (one may only run in certain modes while the other is running) that are kept explicit rather than hidden behind a generic policy layer.
- **Scheduled jobs**: due-time rules owned by the Supervisor, direct launch commands, and artifact-based completion proof. Process creation or exit code is never completion by itself.
- **Local apps**: manually launched tools with readiness timeouts and health probes. No queue, recovery, cooldown, or Supervisor-owned shutdown.

The registry rejects duplicate project IDs, missing or non-boolean availability values, missing required config fields, and accidental sharing of sensitive marker paths. Invalid configuration fails closed with a clear error.

## State machine

Modeled in `model.py` and `engine.py`.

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

### From orthogonal flags to explicit states

The production Supervisor stores project state as a conjunction of independent runtime fields: observed PIDs, a starting window, a cooldown deadline and reason, a consecutive start-failure count, an unexpected-exit streak, a restart hold with optional indefinite mode, shutdown requested / verified / failure-latched flags, availability, fleet hold, and deployment hold. The public model collapses those into named states, plus two recorded cause sets:

| Cause set | Values | Rule |
|---|---|---|
| `paused_by` | network, operator | PAUSED requires at least one; the project leaves PAUSED only when the last cause clears |
| `held_by` | fleet_ownership, deployment_boundary | HELD requires at least one; a STOPPING project may carry a pending hold that applies after verified exit |

The supervisor-wide run mode (`RunMode`: normal, network_hold, operator_hold, dual_hold) is one declared state with transitions that flip one hold axis at a time.

### Attempt budget and retry ladder

- `fail(temporary)` spends one attempt. `complete()` and `acknowledge_repair()` refill the budget. The scheduler latches a READY project with an empty budget as REPAIR_REQUIRED.
- `unexpected_exit()` climbs `retry_ladder_seconds`; past the last rung each exit waits the full cooldown. A run that lasted at least `stable_run_seconds` starts the streak over. Rungs must be positive, strictly increasing, and no larger than the cooldown. Production additionally restarts the streak only when the previous unexpected exit is old, so a child that keeps dying after medium-length runs keeps climbing, and evaluates rate-limit guards before the ladder.

## Stop transactions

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
| attention_required | Transaction failed, requires operator intervention |
| orphaned | Process lost, transaction abandoned |

Stop request IDs match their receipt filenames, and non-string identities are rejected before any path is built. Cross-process mutexes prevent concurrent transactions on one project. A receipt that contradicts itself is rejected before it can count as clean-stop proof.

Shutdown sequencing:

- The newest explicit Restart / Shutdown / Quick Shutdown replaces an active one, in memory and in the durable intent. A request replaced before it started is reported as replaced and never runs. Closing the window only joins or strengthens.
- An owned scheduled job with no cooperative stop contract blocks a successful shutdown claim while it runs. The Supervisor persists the requested exit, blocks every new launch, and finishes after natural process exit. The drain survives a Supervisor crash.
- Operator shutdown writes a same-sign-in hold, so scheduled relaunches in that session do not start the Supervisor again. A new boot clears it.
- The forced-termination tier re-reads the job's in-flight proof after the grace wait and is refused unless the proof is clear.

## Process ownership and hosting

The Supervisor verifies identity through PID plus creation timestamp, and argv plus working directory before adoption. Ownership stays active until wrapper exit is positively observed; a transient inspection failure never frees the launch slot. A process whose command line cannot be read keeps blocking a duplicate-sensitive launch unless a rights-free proof rules it out (its image is neither the job's executable nor the base interpreter that executable starts). A job blocked only by unreadable processes for over an hour logs one error per episode. When two scheduled jobs share an executable and folder, a process belongs to the job whose full command it carries most specifically.

| Backend | Use case | Notes |
|---------|----------|-------|
| Pseudo-terminal | Interactive terminals and sign-in flows | Ends with the manager |
| Pipe | Headless workers | No console window; stdin closed |
| Detached | Workers that must survive a hard manager death | Durable launch receipt; adopted by exact identity; output tailed from the worker's own file |

The host keeps the last 65,536 characters of output on exit (atomic write). Terminal panes render one line per terminal line, applying carriage returns, cursor moves, and erases, so interactive prompts stay readable. Paste reaches hosted sign-ins; control characters are dropped and long pastes refused. During sign-in modes a secret-input guard replaces echoed answers with a redaction marker in every log, tail, and archive, and logs no byte counts. Ctrl+C reaches a child only when pressed twice within two seconds.

A missing-module exit during start triggers at most one rebuild per commit per session, and only when the missing module is something a build produces. A missing source file is an ordinary start failure.

## Work liveness

Modeled by `SupervisorEngine.report_stall`.

Each live project can declare progress signals (timestamp fields, modification times, newest file, failure streak, declared deadline), measured in host-awake time, plus a write-ahead in-flight boundary proof read from the project's own ledger. A dead-but-green project raises attention in the panes, the project rows, and the remote snapshot, with one desktop notification. A restart happens only when the boundary reads clear twice, some seconds apart, and again at the action boundary, within a bounded number of restarts per window. Attention-only signals never trigger a restart. Liveness failures are isolated per project, and a network pause suppresses staleness.

## Network coordination

| State | Behavior |
|-------|----------|
| ONLINE | Normal operation. All projects eligible. |
| SUSPECT | Connectivity degraded. New starts deferred. |
| OFFLINE_BACKOFF_1 | First backoff period. Running projects paused. |
| OFFLINE_BACKOFF_2 | Extended backoff. |
| OFFLINE_BACKOFF_3 | Maximum backoff before graceful stop. |
| OFFLINE_GRACEFUL_STOP | All projects gracefully stopped. |
| WAITING_FOR_NETWORK | Waiting for connectivity to return. |
| RECOVERY_AFTER_NETWORK_RETURN | Network restored. Reconciling project state. |

Offline pauses are marker-based and auditable. Recovery needs a stable-online window. A circuit breaker scopes repeated pauses.

## Scheduled jobs

- **Run health.** Completion comes from artifacts: structured run results with a recognizable status and finish time, timestamped logs with success/failure/attention markers, or sync-history records. Missing, corrupt, future-dated, or unreadable evidence is UNKNOWN / FAIL-CLOSED, never complete. Evidence reads are bounded, and a clipped command block is distrusted.
- **Broken-run latch.** A failure records the detector, reason, and repository HEAD. It survives midnight. Only a later commit that changes code, config, or system files releases it, or a strictly newer verified success. Data-only commits do not.
- **Component recovery.** Requires an explicit component failure plus an unverified sibling; silence never authorizes a partial launch. A repaired parent gets a fresh full verification run.
- **Prerequisites.** A job can require a fresh verified completion of another job within a maximum age. A blocked dependent consumes no attempt.
- **Repair sessions.** `not_configured -> not_started -> running -> completed / failed / unknown`. Success resets the latch and queues a fresh verification. A retry launched during the repair tick keeps completion ownership.
- **Exclusive resources.** Browser profiles, debugging ports, and machine-wide locks are claimed by one job at a time. Sign-in verifies wait while a job owns the target's profile.
- **Host resource gate** (`host_gate.HostGate`). EWMA CPU, a spike-tolerant stable window, a free-memory floor that a heavy job can raise, and a guaranteed one-at-a-time window after long starvation.
- **Terminal health.** Issue patterns, expected-wait patterns, and idle-stall detection (default 900 s).

## Power and polling

Modeled by `host_gate.battery_action` and `host_gate.relaunch_scope`.

| Condition (strictly below, on battery) | Action |
|---|---|
| 20% | No new scheduled starts or sign-in sweeps; running work continues |
| 15% | Safe shutdown |
| 10% | Quick shutdown; an operator drain is strengthened to quick |

After a low-battery shutdown the recovery watchdog relaunches with live work only at 30%; scheduled work waits for 40% through a durable latch.

| Polling mode | Interval | When used |
|------|----------|-----------|
| Active | 10 s | Work in progress |
| Quiet | 30 s | Nothing running, something due soon |
| Deep idle | 60 s | Nothing due for 20+ minutes |

One lean process-table snapshot per cycle feeds every subsystem. Repository state files are reparsed only when their metadata changes. Stop journals are cached by file identity. No authorization decision is cached across cycles.

## Multi-host operation

Modeled in `fleet.py`.

### Host roles and configuration

A role marker outside version control names the machine's role: workstation (the default when absent) or cloud. The marker must be a small regular file with exactly one known value; anything else fails closed in the installer, the verifier, and the start path. An explicit role that disagrees with the marker is refused. Each host has a configuration overlay and its own availability list. A cloud host refuses a production start unless its overlay is in place, so an unconfigured clone cannot start workers. Scheduled-task installation takes the role and registers tasks disabled until go-live.

### Fleet topology

```mermaid
flowchart LR
    subgraph "Hub (always-on cloud host)"
        R["Receiver (loopback, behind private proxy)"]
        C["Claims endpoint"]
        WA["Watcher + alerts"]
    end
    subgraph "Member (workstation)"
        S["Sender (inside Supervisor)"]
        OB["Outbox"]
        GD["Guard (separate process)"]
        EN["Enforcement (inside Supervisor)"]
    end
    S --> OB
    OB -->|"signed events"| R
    GD -->|"signed claims request"| C
    C -->|"signed claims"| GD
    GD -->|"holds file"| EN
    R --> WA
```

- **Sender.** Every heartbeat interval the member posts a bounded, redacted summary: Supervisor heartbeat, sleeping, draining, network, update counts, and per-project running/health/hold state. Lifecycle events: started, stopped with reason, resumed after a tick gap.
- **Receiver.** Checks the HMAC-SHA256 signature over timestamp and body, the timestamp window, message size, and a per-session sequence number. Replays are refused.
- **Claims.** The hub publishes the projects it owns, signed with the asking member's key. A claims signature covers the request line, so a captured event signature cannot pass as a claims request.
- **Guard.** One per member. Each pass fetches and verifies claims (any failure keeps the previous claims), applies overrides under an inter-process file lock that is never held across the network fetch, writes holds when they change and periodically, and checks that nothing held is active locally. An inspection that fails proves nothing; an open conflict stays open.
- **Enforcement.** The member Supervisor reads the holds file every cycle. Held live workers are disabled for the session through the normal verified stop; held scheduled jobs get a start blocker and a cooperative stop; held local apps and repair helpers are refused. Only what enforcement disabled is re-enabled when a hold lifts; the owner's own disables are never reversed.
- **Unknown holds.** A holds file that exists but cannot be used before the first clean read refuses every new start. Nothing running is stopped on that basis, and the Supervisor's own restarts that would stop a worker wait until the file reads.
- **No failover.** The hub never runs a lost member's projects.

Member states (`MemberState`): never_seen, online, draining, stopped, restarting, restart_overdue, lost. A clean stop is believed after heartbeats age out; silence without a goodbye is lost. The watcher waits one lost window after its own start before calling anyone lost, and persists what it alerted so a hub restart does not repeat alerts.

### Handover and one writer per repository

```mermaid
sequenceDiagram
    participant Old as Old owner
    participant Repo as Supervisor repository
    participant New as New owner
    Old->>Old: verified stop (receipt, not a missing PID)
    Old->>Old: publication finishes
    Old->>Repo: commit ownership change
    New->>Repo: fast-forward
    New->>New: restart Supervisor, start project
    New->>New: watch one full cycle
```

Each project repository has exactly one writer host. A host that keeps a checkout of a project it does not own marks it publication-exempt. Each Supervisor archives runs into its own directory, so two writers never touch the same files. Remote access always targets the owning Supervisor, so commands cannot conflict by construction.

## Live changes and deployment

### Update paths

| What changed | Path | What it stops |
|---|---|---|
| Live worker repository | Automatic update after every safety condition holds | Only that folder's workers |
| Scheduled job repository | Automatic update when none of its jobs run | Nothing |
| Supervisor UI-only files | UI repin and live module reload | Nothing |
| Remote web client | Frontend repin, cooperative gateway restart | The gateway only |
| Any other Supervisor file | `self-update`: verified stop, mutexes held, fast-forward, pin refresh | Everything, cooperatively |

Rules:

- Fast-forward only. Never reset, rebase, autostash, force-push, switch branches, or overwrite a conflicting dirty file. Unexpected branches, remotes, divergence, locks, and unfinished Git operations fail closed and retry later.
- An automatic update never stops a live worker that the start rules would then refuse to restart.
- A freeze (reason, optional expiry) pauses one project's updates; the running Supervisor reads it every cycle. A corrupt freeze file freezes nothing and is logged.
- A wait on a live worker or on folder state (dirty, diverged, ahead) longer than one hour raises one owner attention per episode.
- A checkout build writes a durable pending receipt before its steps. A manager that dies mid-build leaves a failed receipt, and the next session rebuilds without the backoff ladder. A failed build rolls back.
- A live module reload that fails to import restores every module exactly. Backend changes found during a UI repin are reported as needing a restart.
- Read-only `update-status` shows each folder's pinned branch, heads, outcome, reason, freezes, and holds, plus whether a restart is required.

### Deployment boundaries

Modeled in `deployment.py`.

```mermaid
stateDiagram-v2
    [*] --> Held : boundary declared
    Held --> Held : crash relaunch / no proof / proof predates staging
    Held --> Crossing : first launch after verified deliberate shutdown
    Crossing --> Active : both latch copies written and re-read
    Crossing --> Held : latch incomplete or copies disagree
```

A declared project is treated exactly like a disabled project while held: every enable, start, repair, remote, and one-run override path refuses it, before any availability file is written. Stop, disable, and refresh stay available. The boundary is crossed only by the manager loop on its first launch attempt, never on a crash relaunch, when the previous shutdown was deliberate, successful, fully verified, completed after staging, and not in the future. The latch stores the evidence (result digest, reason, completion time) and the launcher's identity, in two copies. Copies are never rewritten automatically.

## Repository management

Every supervised project has a publication policy: `child_then_supervisor_fallback`, `supervisor_only`, or `publication_exempt`. Publication validates path, remote, and branch, preserves local work, fetches, integrates safely, pushes, fetches again, and compares exact SHAs. Persistent warnings survive restart and disappear only after verified repair. Run-archive pushes use a write-ahead marker bound to the commit, ref, single destination, and remote URL digest; the push disables follow-tags and submodule recursion; the marker clears only after remote and local post-verification. Shutdown verifies independent repositories in a bounded pool of four.

## Remote control

Modeled in `commands.py`.

```mermaid
flowchart TD
    A["Allowlisted identity"] -->|"private HTTPS, identity headers"| B["Identity-aware proxy"]
    B -->|"exact root proxy only"| C["Gateway (loopback, survives Supervisor)"]
    C -->|"signed, replay-protected"| D["Authority (inside Supervisor)"]
    D --> E["Control queue"]
    E --> F["Source-owned managers"]
```

- **Gateway**: validates identity, Host, Origin, CSRF, rate, body, method, and content type; stores command history durably; serves a pinned, hash-verified client build; brokers lifecycle observation across Supervisor restarts.
- **Authority**: builds sanitized state from source managers, derives capabilities, maps reviewed actions onto the control queue, and verifies source evidence.
- **Client**: renders validated protocol data. It cannot promote a blocked capability, invent a project, or queue a mutation while offline.

Command states: prepared, verified_success, verified_failure, rejected, unknown, expired (production also tracks accepted, running, and cancelled). Preparation lifetime is configurable within bounds so a confirmation from a slow mobile link does not expire mid-review. One-project commands bind to the session plus a project fingerprint (enabled, availability, state, mode, cooldown, hold, schedule, last verified run, repository status, prerequisites, and every capability), checked against a bounded history of observed revisions. Supervisor-wide and lifecycle commands bind to the exact revision.

Restart and shutdown are observed by the gateway because the authority exits with the Supervisor. Success requires correlated results, exact absence of the old manager, and for restart a fresh heartbeat from exactly one new manager in a new session. Incomplete proof stays unknown.

| Condition | Response |
|---|---|
| Unexpected bind, Host, Origin, or identity | Refuse |
| Public exposure or conflicting proxy root | Refuse activation |
| Malformed protocol, config, or source state | Reject, or stale and read-only |
| Stale state, session or revision change | Refresh and disable submission |
| Duplicate tap or idempotency replay | Same record, never a duplicate effect |
| Authority loss after possible dispatch | `unknown`, query only |
| Process identity ambiguity | Fail closed; never kill a guessed PID |
| Path manipulation | Reject; pinned build and allowlisted logs only |
| Secret-shaped output | Redact and bound before persistence or response |
| Gateway failure | Supervisor continues independently |

## Emergency line

Modeled in `emergency.py`. The paging line opens incidents only for signed_out, stopped, stalled, and silent, read from structured state every minute, after a continuous hold per kind. Gates checked first: the project must be switched on, not fleet-held, not session-disabled. For stopped and stalled the whole host is skipped while it is paused, monitor-only, sleeping, draining, or not online. An unknown state never opens an incident. Routine notifications use a separate channel. Notification failures are logged and swallowed and never crash the main loop.

## Observability

Every decision produces structured information: timestamp, severity, component, project, operation, event, decision, reason, state transition, and attempt number. Each cycle writes a machine-readable decision summary with all safety inputs and a cycle summary line. Logs use semantic event names. Each hosted child gets one short stop-reason line naming who stopped it and why. Text that leaves the host is normalized, bounded, and redacted, with bidirectional control characters stripped and colliding keys redacted after normalization. Crash diagnostics record why a manager died. Killed Git subprocesses are kept referenced until they exit, so cleanup never reports a false crash.

## Failure isolation

Each project keeps independent state, cooldown timers, attempt counters, unexpected-exit streaks, shutdown latches, and repair latches. A failure in one project does not prevent other eligible projects from being scheduled. One project failing stops another only for global causes: low battery, sustained machine load, sleep, stop-all, or Supervisor exit.

## Recovery philosophy

After an unexpected shutdown, the Supervisor:

1. Loads persisted state (atomic JSON with mirrored durable backups for safety-critical files)
2. Determines whether the previous session ended cleanly
3. Resolves launch receipts and stop journals before the first cycle
4. Reconciles against current processes by exact PID + birth marker, adopting detached workers
5. Treats a status file written before every inspected process was born, naming a dead or reused PID, as the previous run's
6. Ends orphan browser sessions whose parent is dead
7. Arms recovering projects one per cycle, verifying long-pending ones by uptime, with one load-aware readiness extension
8. Hands a project that keeps failing recovery back to normal supervision with its cooldown, so it cannot hold the recovery slot for hours
9. Holds unsafe or ambiguous projects, then enters normal scheduling

A recovering worker that reports a parked state (it is waiting out an external throttle with nothing in flight) frees the serialized start slot and is verified by uptime instead.

## Design principles

1. **Safety over throughput.** Preventing duplicate or incompatible actions comes before starting work quickly.
2. **Fail-closed ambiguity.** When state is uncertain, hold the safe state. Never guess.
3. **Evidence-based completion.** Process exit alone is never trusted.
4. **One owner per process, one owner host per project.** No duplicate launch, no split brain, no automatic failover.
5. **PID-reuse-safe identity.** Every process match combines PID and creation time.
6. **Archetype-separated lifecycles.** Live, scheduled, and local projects have separate contracts.
7. **Immutable proof artifacts.** Receipts are versioned; mutable views update only after proof publication.
8. **Bounded everything.** Budgets, ladders, windows, backoffs, pools, and reads are finite.
9. **Uncertain outcomes are never replayed.**
10. **Quiet alerts.** Once per episode; page only when a person must act.
11. **Recovery is explicit.** Inspect, reconcile, then resume.
12. **Observability is structural.** Every decision leaves a structured trail.

## Intentional trade-offs

- The Supervisor may defer work when the OS denies inspection or telemetry is malformed. A delayed opportunity is recoverable; an unsafe action may not be.
- Verified shutdown takes longer than closing an application. The UI shows phase and repository progress because the wait is doing durability work.
- Companion rules between specific workers are explicit and less reusable. They are easier to audit than a generic rule engine for a handful of pairs.
- The fleet has no automatic failover. A lost member's work stays stopped until a person decides, because running the same worker on two hosts is worse than running it on none.
- Local state is single-writer JSON per host. A shared database and distributed lease would only be justified if several hosts had to own the same project.
