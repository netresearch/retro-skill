<!-- SPDX-License-Identifier: CC-BY-SA-4.0 -->
<!-- SPDX-FileCopyrightText: Netresearch DTT GmbH -->

# ADR-008: Recognize an explicit instruction to read a project's ADRs

**Status:** Accepted
**Date:** 2026-12-02
**Touches:** `skills/retro/scripts/check-decision-records.py`, `skills/retro/references/destination-taxonomy.md`, `AGENTS.md`

## Context

The go-cron root AGENTS.md directs contributors to read the relevant ADRs in
`docs/adr/` before architectural changes. The reader reported that the project
had no stated ADR policy and returned zero records.

## Decision

Keep the policy and anchor checks from [ADR-001](ADR-001-decision-records.md).
Also accept a direct instruction to read the ADRs in a named, backtick-quoted
directory. Treat it as a yes declaration in the existing conflict and path
checks. Report a missing directory guide independently and still inspect the
records in a single, unambiguously declared directory inside the repository.

## Ruled out

Directory names or incidental links alone cannot establish the project's policy.
Requiring a duplicate yes field would add no information to the go-cron example.

## Consequences

Projects can retain the yes/no field. A no declaration still needs an
alternative location. Record discovery and `Touches` checks remain read-only.
New authoring still requires the directory guide.
