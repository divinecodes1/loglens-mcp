# 2. Report what each wildcard stood for

Status: Accepted · recorded December 2026, when the decision was implemented.

## Context

Drain3 merges `call to payments timed out` and `call to orders timed out` into `call to <*> timed out`. While building TriageAgent this caused the agent to blame the loudest caller instead of the failing callee.

## Decision

Each cluster includes `param_breakdown`, the values each `<*>` took, per service, with counts.

## Consequences

- Root-cause accuracy on the synthetic replay went from 4/8 to 8/8 top-1 after this change.
- Cluster payloads are larger; output is capped (see bounded output).
