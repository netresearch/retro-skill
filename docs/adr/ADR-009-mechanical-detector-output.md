<!-- SPDX-License-Identifier: CC-BY-SA-4.0 -->
<!-- SPDX-FileCopyrightText: Netresearch DTT GmbH -->

# ADR-009: Keep measured values in mechanical detector findings

**Status:** Proposed
**Date:** 2026-12-02
**Touches:** `skills/retro/scripts/detect-mechanical.py`

## Context

A proposed summary retained signal, location, excerpt and frequency. At
revision `47feb49`, the detector produced 26, 27 and 56 candidates on the three
smallest distinct transcripts with an observed direct invocation. The summary
reduced detector stdout from 9,564 to 2,722 tokens (`o200k_base`). All 22 A1
error excerpts and 21 A3 lengths were checked against normalized source
events. The other 66 candidates were counted only.

The A3 threshold is exclusive. With the same 80-character prefix, location
and frequency, 5,000 characters produced zero A3 findings and 5,001 produced
one. The field named `bytes` counts characters. Dropping the length prevents
a reader from checking the finding against the threshold.

## Decision

Keep the measured values and use the existing `--signals A1,A3` selection
for questions about those two signals. Defer a grouped overview with a
separate detail lookup.

## Ruled out

Two anonymized fixtures preserved output lengths and error markers. One was
held out. The native detector ran in every trial. Each task required the A1
count, exclusive A3 threshold and every A3 location and length, graded against
values counted before compression. Claude Haiku 5.5 ran twice per fixture and
arm in alternating order with caching disabled. A single lookup could request
multiple locations. Task tokens include fresh input, output and every follow-up,
including failed answers, divided by the number of exact answers.

The native detector JSON gives the measured length of each A3 finding but
omits the numeric threshold. The test wrapper read `LARGE_TOOL_RESULT_BYTES`
from the detector source. For both ungrouped baselines it printed
`A3 threshold: 5000` on a separate line before the native JSON. The first
stdout totals below include that line. In the grouped arm, the overview
omitted the threshold. Requesting an A3 finding by ID returned the threshold
and measured length together.

| Comparison | Representation | First stdout tokens, total | Detail lookups | Exact | Task tokens per exact answer |
| --- | --- | ---: | ---: | ---: | ---: |
| All signals | Full JSON | 12,456 | 6 | 3/4 | 30,981 |
| All signals | Grouped + details | 2,420 | 4 | 4/4 | 11,688 |
| Targeted signals | Existing filter | 3,516 | 0 | 3/4 | 11,374 |
| Targeted signals | Grouped + details | 2,420 | 4 | 4/4 | 11,658 |

In the targeted comparison both arms could answer immediately when the
required fields were visible. One existing-filter answer counted 13 of 14 A1
findings. The grouped overview improved accuracy in this small sample, but
each answer required a lookup to recover the A3 evidence.

## Consequences

The grouped representation saves tokens when a caller starts from an
all-signal dump. A full semantic retrospective was outside this test.
Reopen the comparison when a summary carries threshold, measured value and
location together. On held-out tasks including other signals, require equal
or better exactness and fewer tokens per exact answer than the applicable
signal filter, including lookups.
