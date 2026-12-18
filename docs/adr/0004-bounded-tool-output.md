# 4. Bound every tool's output

Status: Accepted · recorded December 2026, when the decision was implemented.

## Context

MCP tools return text into an AI client's context window. One unbounded call can flood the context and crowd out everything else the agent needs.

## Decision

Every tool trims messages and caps list sizes. Tool descriptions also state a recommended order (timeline → clusters → deploys → compare → search).

## Consequences

- Agents can call tools freely without blowing their context budget.
- Very large incidents need narrower queries to see everything.
