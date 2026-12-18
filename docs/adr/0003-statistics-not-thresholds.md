# 3. Use statistical tests instead of fixed thresholds

Status: Accepted · recorded December 2026, when the decision was implemented.

## Context

Fixed thresholds ("more than N errors after a deploy") break with traffic volume and window length, and checking many deploys or templates at once produces false positives.

## Decision

Deploy correlation and window diffs use exact conditional Poisson tests on counts, normalised for window length, with Benjamini-Hochberg correction across deploys and templates.

## Consequences

- Results hold across services with very different traffic.
- Low-traffic services need longer windows before anything is significant.
