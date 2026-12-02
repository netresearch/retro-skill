<!-- SPDX-License-Identifier: CC-BY-SA-4.0 -->
<!-- SPDX-FileCopyrightText: Netresearch DTT GmbH -->

# ADR-010: Keep review feedback available in the collector JSON

**Status:** Proposed
**Date:** 2026-12-02
**Touches:** `skills/retro/scripts/collect-review-findings.py`

## Context

At least 73 direct collector calls appeared in 51 sessions. Fifteen had
visible nonempty output. Redirection can leave a tool response empty even
when the collector produced findings. A grouped overview with lookup by
location might reduce what an agent reads before opening individual comments.

## Decision

Retain the existing collector JSON for tasks that need attributed, verbatim
feedback. Defer the grouped overview and its lookup interface.

## Ruled out

At revision `47feb49`, the native collector read a fictional ticket fixture.
A held-out variant added a later human correction followed by bot and
self-authored comments. Each arm ran twice per case in alternating order
with Claude Haiku 5.5 and caching disabled. An exact answer had to give the
completeness indicator, ticket status, human comment count, and author,
timestamp and exact wording of the latest human comment. Lookups returned
the complete source record for the requested location.

| Representation | First stdout tokens | Detail stdout tokens | Tool calls / detail lookups | Exact | Total task tokens |
| --- | ---: | ---: | ---: | ---: | ---: |
| Collector JSON | 2,388 | 593 | 6 / 2 | 4/4 | 37,119 |
| Grouped + details | 682 | 1,116 | 8 / 4 | 4/4 | 40,635 |

Stdout counts use `o200k_base`. Total task tokens sum all provider-reported
fresh input and output, including follow-ups. The grouped view reduced the
initial output by 1,706 tokens but required details in every answer. It cost
10,159 tokens per exact answer versus 9,280 for JSON (rounded).

## Consequences

Callers can read attribution and wording together. Reopen the comparison
when a grouped view exposes the latest human correction with author, time
and verbatim text directly in the overview. On held-out feedback histories,
require the same exact answers and fewer tokens per exact answer than
collector JSON, including all detail reads.
