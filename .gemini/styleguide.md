# Code review style guide

These rules matter more than generic style. Flag violations at MEDIUM severity or higher.
Only comment on code changed by this PR — don't review untouched context.

## Public repository (highest priority)

- This repository is public. Flag anything that identifies a real person, account,
  host, project, service, network address, file path, or credential.
- Example projects, hosts, and members must stay generic (`worker-alpha`,
  `cloud-hub`, `workstation-a`). Flag real-looking names.
- Numbers in docs and code are representative. Flag values that read like copied
  operational configuration rather than illustration.

## Model contract

- The package must stay deterministic and side-effect free: no subprocesses,
  sockets, file writes, environment reads, or wall-clock dependence in
  `src/supervisor_public/`. Time is always passed in.
- Every project state change goes through the validated transition table. Flag
  direct assignments to `Project.state` outside the engine's transition helper.
- A state that needs a reason (PAUSED, HELD) must carry a recorded cause. Flag
  code that enters such a state without one or clears a cause it did not own.
- Fail closed: unknown, malformed, or missing input must refuse, hold, or return
  `unknown`, never succeed by default.
- Uncertain outcomes must never be replayed. Flag retry paths after a dispatch
  boundary.

## Documentation

- Diagrams are mermaid only. Flag ASCII box diagrams and ```text diagram blocks.
- Docs describe what the production system does generically and never claim this
  repository is the production system.
- Avoid the wording banned by `tests/test_public_copy.py`.

## Reliability

- Flag unbounded growth: lists, maps, or histories without a bound or eviction.
- Flag retry loops without a cap or backoff.

## Style

- Match the file's existing conventions over external style rules.
- Standard library only in the package; tooling scripts may use optional extras.
- Suggest only committable, minimal fixes — no drive-by refactors.
