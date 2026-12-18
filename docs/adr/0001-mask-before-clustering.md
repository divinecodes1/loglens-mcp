# 1. Mask variable tokens before Drain3 clustering

Status: Accepted · recorded December 2026, when the decision was implemented.

## Context

Log lines that differ only in ids, IPs, timestamps or durations would otherwise form separate clusters, so one failure looks like hundreds of distinct errors.

## Decision

UUIDs, IPs, long hex ids, timestamps and numbers are masked before lines reach Drain3.

## Consequences

- One failure mode becomes one cluster with a meaningful count.
- Numbers inside messages are not available to clustering; samples keep the raw line.
