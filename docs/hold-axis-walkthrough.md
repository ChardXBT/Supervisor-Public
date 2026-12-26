# Trace the two hold axes

A change from normal to both holds takes two steps. Follow one axis per step. The examples use the public model at `a3ec088b36098ba8024012cb4970122a92c4d649`.

[RunMode](../src/supervisor_public/model.py#L61-L72) has four members. Reading the two columns as independent yes/no questions gives each member a unique position.

| Member | Network hold | Operator hold | Value |
| --- | --- | --- | --- |
| `RunMode.NORMAL` | No | No | `normal` |
| `RunMode.NETWORK_HOLD` | Yes | No | `network_hold` |
| `RunMode.OPERATOR_HOLD` | No | Yes | `operator_hold` |
| `RunMode.DUAL_HOLD` | Yes | Yes | `dual_hold` |

## Two round trips

Each name below is a `RunMode` member. Read from left to right. Together the traces cover all eight directed edges in [LEGAL_RUN_MODE_TRANSITIONS](../src/supervisor_public/model.py#L91-L99).

1. `NORMAL → NETWORK_HOLD → DUAL_HOLD → OPERATOR_HOLD → NORMAL`. Add network, then operator. Removing network leaves the operator hold. Removing operator completes the return.
2. `NORMAL → OPERATOR_HOLD → DUAL_HOLD → NETWORK_HOLD → NORMAL`. Add operator, then network. Removing operator leaves the network hold. Removing network completes the return.

The two routes are examples derived from the table. The return route can also retrace the outward edges in reverse. The table imposes no rule that the first axis added must be removed first.

## Check the kind of mistake

| Proposed step or lookup | Result in the model |
| --- | --- |
| `NORMAL → DUAL_HOLD` | No edge. Both axes change. Insert either single hold. |
| `NETWORK_HOLD → OPERATOR_HOLD` | No edge. Reach the other single hold through `NORMAL` or `DUAL_HOLD`. |
| `DUAL_HOLD → DUAL_HOLD` | No edge. Zero axes change. Repeated observations do not establish a transition. |
| `RunMode("NORMAL")` | Value lookup raises `ValueError`. Use `RunMode("normal")` for the value or `RunMode["NORMAL"]` for the name. |

[RunModeTransitionTableTests](../tests/test_model.py#L234-L261) checks the full adjacency table, excludes self-loops and counts exactly one changed axis per edge. [RunModeTests](../tests/test_model.py#L123-L151) checks names, values and malformed input. An absent edge and a failed value lookup are different checks. The table alone cannot tell us what a caller does with a repeated request.

## A project has its own graph

Consider one invented project P. In [LEGAL_TRANSITIONS](../src/supervisor_public/model.py#L77-L88), `ProjectState.READY → ProjectState.HELD` is one legal edge. Treating that edge as evidence for `RunMode.NORMAL → RunMode.DUAL_HOLD` would incorrectly allow a diagonal. The project edge describes P alone. It says nothing about which supervisor-wide axes changed.

[ProjectTransitionTableTests](../tests/test_model.py#L154-L164) checks that separate vocabulary and edge set. A legal project edge also does not supply the hold cause required to construct a [held project](../src/supervisor_public/model.py#L144-L147). These examples establish table membership only. They make no claim about event delivery or scheduling.
