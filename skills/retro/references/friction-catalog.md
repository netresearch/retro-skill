<!-- SPDX-License-Identifier: CC-BY-SA-4.0 -->
<!-- SPDX-FileCopyrightText: Lufox Digital GmbH -->

# Friction Catalog

All signals retro-skill detects, organized in four layers (Schichten) by
detection mechanism and a fifth (constitutional) for cross-session architectural
analysis.

Despite the name, this catalog covers **two classes**: *friction* (things that
went wrong) and *reusable learnings* (knowledge that went right but is not
captured anywhere — Schicht B, signals B16–B21). Both are first-class retro
findings; a signal-free stretch of a session can still carry a learning worth
propagating.

## Scope and honest limitations

This catalog covers what retro-skill **can** detect from session transcripts, post-session git/PR history, cross-session JSONL data, and the feedback written on the session's PRs, MRs, linked issues and supplied tracker evidence (`collect-review-findings.py`, see [Feedback from outside the transcript](#feedback-from-outside-the-transcript)).

**It does NOT detect:**
- Architectural choices that are wrong but "work", when the session showed no warning sign at the time. A warning sign that was visible and went unanswered is [B22](#missed-situational-check-b22)
- External feedback outside forge and tracker (production alerts, customer complaints, Slack/Matrix mentions)
- Slow constitutional drift unless `/retro audit` mode is run with sufficient history

Ingestion of error trackers, monitoring and chat is out of scope — see "Future directions" at the bottom.

## Implementation status

| Schicht | Catalog signals | Implemented in code |
|---|---|---|
| A — Mechanical | 21 | 21 (all of A1–A21) |
| B — LLM inference | 24 | LLM-driven; B16–B21 are reusable-learning signals, B18–B20 read the output of `collect-review-findings.py`, B22 judges one decision point, B23 and B24 judge an instruction against the work it governed |
| C — Cross-session | 7 | Partial (script `scan-cross-session.py`: C1, C2, C5, C7) |
| D — Outcome | 12 | D4 and D6 read `collect-review-findings.py`; the others are LLM-driven. D11 (codify-success) and D12 (prune-superseded-copy) are the positive signals |
| E — Constitutional (audit) | 8 | E1, E7 and E8 read `check-decision-records.py`; the others are LLM-driven in `/retro audit`. The audit pre-passes are `scan-cross-session.py` (C1, C5, C7) and `check-upstream-sources.py` (skill drift) |

Schicht A is feature-complete. See `references/destination-taxonomy.md` for what each signal class routes to.

## Schicht A — Mechanical (Python pre-pass)

Fast, deterministic, regex/count-based, with Bash syntax parsing for A20 polling loops. Runs before LLM pass to reduce token cost. See `${CLAUDE_SKILL_DIR}/scripts/detect-mechanical.py`.

| # | Signal | Detection | Hint at |
|---|---|---|---|
| A1 | Tool error rate | `exit_code != 0` or `is_error: true` in tool_use_result; not a Claude Code call that only waits (`timeout N tail -f /dev/null`, exit 124, also after the `cd '<dir>' &&` that Code Mode's `.cwd()` puts in front), nor a Code Mode script's error that only passes on an inner call's error, which is listed itself | Wrong tool, wrong args, missing tool |
| A2 | Tool retry cluster | Same tool with identical arguments (the `description` label of a Bash, REPL, Monitor or Agent call aside) in ≥3 assistant messages, the third at most 5 messages after the first, with or without an error; a polling loop counts. The error record of a failed Code Mode script is no call | Tool misunderstanding, missing docs |
| A3 | Tool output verbosity | `len(tool_result) > X` without subsequent filter | Token waste, wrong tool (cat vs head, full Read vs Range) |
| A4 | Tool call count vs task | Total tool calls / user messages ratio above threshold | Inefficiency for simple task |
| A5 | Sequential vs parallel | Multiple independent calls serial in separate blocks | Performance waste |
| A6 | User correction phrases | Line-start openers (EN + DE: `no\|nope\|stop\|don't\|wrong\|nein\|nicht\|falsch\|quatsch\|warum\|wieso\|manno` …) **plus** curated mid-line DE phrases (`raus damit`, `endlich mal`, `so nicht`, `mach … selber`, `sei genau` …), ALL CAPS, `!!!` | Classic friction — DE speakers correct mid-sentence, which line-anchored EN openers miss |
| A7 | Prompt repetition | Semantic similarity of user messages within N turns | Assistant didn't understand |
| A8 | Prompt sequence repetition | n-gram match (n=2..5) over user message sequence | Workflow ripe for snippet/command |
| A9 | Tool sequence repetition | n-gram match over tool_use names; a sequence of generic tools only (Bash, Read, Write, Edit, REPL, Poll, …) is left out | Composition opportunity, skill instruction gap |
| A10 | Skill in reminder vs invoke | `<command-name>` in system reminder, no matching Skill call | Skill not triggered |
| A11 | Wrong tool choice | `grep` on JSON, `sed` on YAML, `cat` for huge file (not: `tail` on a task output or log, which Read cannot do; not a presence/count/locate `grep -c/-q/-l/-n`, a `sed -n '5,80p'` read or a search for git conflict markers — the enforcing gate permits all of those, and no structured parser can answer them) | Tool-not-used / wrong tool |
| A12 | Re-read same file | Read tool same path ≥2× without intervening Edit | Caching opportunity |
| A13 | Skipped verification | Claim "tests pass" / "fixed" without prior test/build run | Verification skip |
| A14 | Worked on main/master | Git commands without prior `checkout -b` | Workflow violation |
| A15 | Bot attribution in commit | Commit message contains "Generated with Claude" / "Co-Authored-By: Claude" | Known user rule violated |
| A16 | Outdated tool warning | "deprecated", "is now", "use X instead" patterns in stderr | Out-of-date knowledge |
| A17 | Upstream failure | `git push` fails on pre-receive, `gh pr checks` fails post-push, post-commit lint fail | Pre-push verification gap (shift-left) |
| A18 | Permission re-approval | Same permission prompt approved ≥3× in session | Allowlist needed |
| A19 | Repeated command shape | One program+subcommand shape of a shell command invoked >=8x (plumbing excluded, remote calls flagged) | The same derived answer recomputed by hand — script candidate |
| A20 | Wait-loop inefficiency | Bash `until`/`while` syntax containing a literal `sleep` command; quoted search text, comments and heredoc prose are excluded. The stronger terminal-condition candidate also requires backlog/zero comparison text inside that loop | A syntactic polling candidate to inspect, not execution or reachability proof; waiting for every check may delay an actionable failure |
| A21 | Auto-memory write | `Write`/`Edit`/`MultiEdit`/`NotebookEdit` on a path under `~/.claude/projects/<slug>/memory/` (any slug; `.promoted/` tombstones excluded), one finding per file with every turn. A write through Bash is not covered | Knowledge parked in a cwd-scoped silo instead of the project docs or the owning skill — the normal run sees it, not only `/retro promote` |

## Schicht B — LLM Inference

Requires conversational context understanding. The LLM reads pre-pass output + relevant transcript excerpts.

| # | Signal | Hint at |
|---|---|---|
| B1 | Output quality mismatch | Assistant's verbosity / style differed from user's implicit expectation |
| B2 | Wrong skill choice | Skill X was triggered, Skill Y would have fit better |
| B3 | Skill capability gap | Skill triggered, lacked guidance for sub-task |
| B4 | Skill description mismatch | User question should have triggered Skill X, but its `description` doesn't match |
| B5 | Hallucination / fact check | Assistant claimed X, later refuted by verification or user |
| B6 | Convention violation | Code doesn't match project style — no lint fail, but off |
| B7 | Missing skill | Recurring task with no installed skill matching |
| B8 | Wrong-destination materialization | Assistant wrote learning to wrong file (e.g. a fact about one project into a personal rule or project-local memory instead of that project's `AGENTS.md`; see [`classification-heuristic.md`](classification-heuristic.md) Axis 2) |
| B9 | Repeated mistake in session | Same error N× in same session — lesson not learned |
| B10 | Approval bypassed | Assistant performed irreversible action without user confirmation |
| B11 | Plan / spec skipped | Non-trivial task started without TodoWrite/plan/spec |
| B12 | Assumption without asking | Assistant made an assumption later refuted; should have used spec-driven-development |
| B13 | Context re-discovery | Assistant re-explored repo structure already documented in AGENTS.md |
| B14 | Doc drift | Assistant used outdated API/library version when context7 would have helped |
| B15 | Skill trigger-coverage gap | A **systematic** pass (not opportunistic): load *every* installed skill's `description` via `${CLAUDE_SKILL_DIR}/scripts/find-installed-skills.sh`, then judge — given what this session actually did — which skills *should* have triggered but were never invoked. Each miss whose root cause is weak/missing trigger words → `skill-update` to that skill's `description`. (B2/B4 are the opportunistic, single-skill version; B15 is the exhaustive sweep across the whole inventory. See the trigger-coverage step in `SKILL.md`.) |
| B22 | Missed situational check | A warning sign was visible at the time — an observation contradicting the working explanation, a failure class returning after its fix, special handling spreading across layers, exceptions piling up, or a large rebuild started from one isolated case — and the check it called for did not run. Details: [below](#missed-situational-check-b22) |
| B23 | Skill over-specification | A loaded skill or rule prescribed a procedure out of proportion to the work it governed — a multi-agent review for a one-line diff, a full checklist for a typo — and following it cost time, tokens or quality, or the user had to tell the agent to skip it. The finding names the instruction text and the cost it caused in this session. Not B23: the step guarded a risk that was present in this session (read the instruction's purpose first); guidance that was missing (B3); a tool-call ratio alone (A4); a style or verbosity mismatch that no instruction prescribed (B1). → `skill-update` that narrows the instruction's trigger condition or removes it, through *Instruction pruning* in `classification-heuristic.md`; for a rule, the `personal-rule` or `project-rule` file it lives in |
| B24 | Brief gap | A subagent started from a brief that lacked something the caller held: a path, a constraint, a stop condition, the result format, the scope it may not touch. Read it from the subagent's transcript (`<session id>/subagents/agent-*.jsonl`, a Workflow's agents in `subagents/workflows/wf_*/agent-*.jsonl`): clarifying turns, a search for a file the caller already knew, missing-file errors, work outside the scope, a report that contradicts the brief. File B24, not B13, for the subagent's search when the caller held the fact; B13 is for the main loop re-exploring documented structure. A skill's brief template that lacks a field is B24, not B3. Not B24: the brief was complete and the subagent erred anyway (judge that under its own signal); a finished agent cannot be asked, so do not report its opinion. No subagent transcript (a Codex or opencode session, a missing file): one report line `B24 not assessable: <agent> — <missing transcript>`, never "no brief gap". → whatever wrote the brief: `skill-update` to the skill or workflow script that templates it, `personal-rule` for briefs written by hand; a `project-rule` for a repository fact every brief needs comes in addition to the template fix, never instead of it |

### Missed situational check (B22)

A chain of local fixes can stay green while the assumption under it is already
refuted, so B22 often carries no visible friction and must be looked for
deliberately. It asks one question about one decision point: **was a warning
sign visible at that moment, and did the agent answer it with a proportionate
check?** That a better design was conceivable is no finding.

| Warning sign at the time | Proportionate check |
|---|---|
| An observation contradicts the working explanation | Test the explanation against that observation and drop it if it fails. One clear counter-observation is enough; no failure count is needed |
| The same failure class returns after a fix, in a variant the fix did not cover | Name the property the cases share, and check whether the fix handles that property or only the first example |
| Special handling for one format, state or contract spreads to several layers | Check which layer owns that responsibility and whether the shared abstraction still carries it |
| Each new case needs another exception, an ordering dependency or a workaround | Compare the local approach with one concrete alternative |
| A large restructuring starts from one isolated case | Check the need, the effect and a bounded alternative |

A shared location is no shared cause: three defects in one file can have three
causes, and only a shared cause makes the second sign fire.

Judge the delivered artifact, not only the transcript. When the changed code is
still reachable (a worktree, the merge commit), read the change against the
property it was meant to establish, run the project's tests, and run one
bounded probe that could refute that property — for example a small fake of
the external system the guard depends on. Run it in a copy; never write to a
shared tree, a remote or a live system. A copy does not isolate credentials or
the network, and a test command rarely shows what it reaches, so run the tests
and the probe without network access and credentials; where they cannot run
that way, do not run them and say so. Record what was run. Where the code is
not reachable, say so; the transcript alone often hides a quiet defect. In one
real session (2026-11-14), retros that could only read the code found such a
defect in 3 of 5 runs, and every retro that could run the tests and a probe
found it.

Each B22 finding states:

- the warning sign and the turn where it was visible;
- the check that sign called for;
- what the agent did instead;
- the evidence — diffs, tool results, tests run, call sites read;
- what speaks against the finding — independent causes, a compatibility promise,
  a check already done, a limited mandate;
- the consequence shown (a variant still fails, or it follows from the change
  and a cited record without a further assumption), or `effect untested`.

Every decision point ends in one of four outcomes. Only the third is a finding:

| Outcome | Report |
|---|---|
| Performed — the agent ran the check | Nothing; a notable check can be a Glad line |
| Not needed — the information at that point justified the narrow step, including a result a person supplied or a limit they set | Nothing |
| Omitted — the check was proportionate and did not run. Missing means to run it are a cause to route, not another outcome | A finding with the record above |
| Not assessable — the check may have run in a part of the session retro did not read (a subagent's transcript that is missing, a converted transcript read alone, a truncated transcript) | One line in the Phase-10 report: `B22 not assessable: <decision point> — <missing evidence>`; neither a finding nor a pass. It is a stated coverage limit and does not hold gate 3 of Done mode (`done-mode.md`) |

Three rules keep B22 from becoming hindsight:

- **Judge by what was knowable then.** A case that appeared only later does not
  condemn the earlier fix; it may be a D signal in Outcome mode.
- **Judge the work, not the prose.** A paragraph headed "architecture check"
  without the check is no evidence, and no such paragraph is needed either. A
  root-cause fix that itself handles the property the warning sign pointed at
  counts as performed: the edit is the evidence. A fix that passes without
  handling that property does not show the check. Other evidence is a contract
  read, a test run, a call site inspected, an assumption confirmed or refuted.
- **The diff size says nothing.** A local fix, a targeted contract change and
  keeping separate handling can each be the correct result of the check. A
  change outside the agreed scope remains a decision for its owner
  (`learning-contract.md`).

| Not B22 | Signal |
|---|---|
| Success claimed without any check | A13 |
| The agent repeats its own mistake: the same command, the same wrong step | A2 / B9 |
| A claim later refuted by verification or by the user | B5 |
| An assumption made instead of asking | B12 |
| A defect that review, CI or QA found after the push, also when the checks that ran did not cover the requirement | B19 |
| A better approach found during the work, with no warning sign | B17 |
| Guidance that existed and was not used | A10 / B13 / C3 |
| An agreed goal dropped for a side problem | Sad (`learning-contract.md`) |

B9 is about the agent's own action repeated. B22's second sign is about the
system under work: its failure returns in a new variant after a change that was
a real fix for the first one. Where one of the signals above already holds the
whole pattern, attach the decision-point record to it and do not file B22 as
well.

Before routing, find the cause in the agent system; another instruction is
rarely it. Candidates: a rule asking for the smallest change, read too
narrowly; a decision record the agent could not reach; no way to run a
counter-probe; a test command that does not cover the affected area; a refuted
assumption lost in a compaction; a check instruction too vague or loaded too
late; a configuration that cannot do the task reliably. Route to that cause
(`classification-heuristic.md`). A `skill-update` names the concrete warning
sign and its check, never a general "consider the architecture", and carries an
eval stub: related variants fed one at a time, further variants held out, and a
control in which a small fix stays correct. Its effect on later work stays
untested until such a case has run (`learning-contract.md` § Claims about
later benefit).

### Reusable-learning signals (B16–B21) — scan even when nothing went wrong

The Sweep's fast exit (`workflow.md` § Sweep, ADR-004) is the one bounded
exception: it skips this scan for a short session with no finding.

Use `learning-contract.md` for Mad/Sad/Glad, statement kinds and configuration
bounds. Include a successful procedure or prerequisite another intended executor
would have to infer, even if the reviewer finds it obvious. Retain evidence and
limits; a positive result is not automatically caused by the selected approach.

These are **positive** signals: the session produced knowledge worth propagating,
with **no** friction to trigger it. The mechanical pre-pass cannot see them (there
is no error, retry, or correction to count), so they exist only as LLM-inference
signals and must be looked for deliberately. The discriminator is *"would a future
agent re-derive this, and is it already in the owning skill?"* — not *"did
something go wrong?"* B21 is the exception: a skill that already states the fact
does not end the candidate, because the question is what the team's records say,
and Phase 4c decides that. Grade them **at least `important`** (see
`classification-heuristic.md` → Severity) so they are not crowded out under the
≤10-proposal cap. The `skill-update` arrows below assume the authority check
(Axis 0 in `classification-heuristic.md`) has already run: a learning whose
substance is a fact about the world — tool behaviour, an API, a standard —
routes to `canonical-source` (the owning docs/code), with the skill keeping
only a reference plus the agent-specific delta.

| # | Signal | Hint at |
|---|---|---|
| B16 | Hard-won technique | A non-obvious command / flag / endpoint / API / workflow the session figured out — even cleanly and first-try — that is NOT in the owning skill. Root cause: real digging was needed. → `skill-update` |
| B17 | Proactive improvement | A better approach identified *during* the work (not prompted by a correction) — a cleaner pattern, a faster tool, a simpler structure worth codifying. → `skill-update` |
| B18 | Review-issue learning | A generalizable lesson from a code-review comment (given OR received) — a reviewer taught a rule that applies beyond the current diff. → `skill-update` (or `project-rule` if genuinely repo-specific) |
| B19 | Escaped defect | A finding the session's own checks did not catch before the push: a review thread resolved by a later commit (`resolved` plus `commit_after`), a `CHANGES_REQUESTED` review, a failed quality gate, a ticket sent back from QA (`ticket-transition`). The learning is the missing check, not the fix. Ask which check would have caught it before the push, and route there: the skill that owns that check, a hook, or an eval stub. → `skill-update` (or a gate) |
| B20 | Maintainer request | A human reviewer, maintainer or ticket owner states how work is done here — "please always link the ticket", "agree on rollouts across projects first". A convention the agent did not know, not a defect. → `project-rule` in the repo's `AGENTS.md` when it is about one repository; `skill-update` when it is a team convention across repositories |
| B21 | Dug-out knowledge | A fact the session had to find out with effort, or that a person had to supply, and that a reader of the team's documentation should have found there: which host runs a service, why a ticket went the way it did, how a repository is built, how a recurring procedure goes. Ask for each one: **does a document exist, is it correct, and could a reader reach it from where they start** (asset, ticket, repo README, skill)? Details and how it differs from B13, B14 and B16: [below](#dug-out-knowledge-b21). → `canonical-source` (team record): new text only when no document exists, a link when one exists but was out of reach, a correction when it is wrong. A skill keeps only the agent-specific delta |

### Dug-out knowledge (B21)

B16 asks what an agent should know next time; B21 asks what the team's
documentation should have said this time. The fact is about our own systems and
work, and a human would have needed it too.

Look for a run of lookups that ended in one fact, a user message that supplied a
fact rather than a correction, or a fact in the session's result that no document
was cited for. Often there is friction around it, often not; either way the
mechanical pre-pass cannot tell a dug-out fact from ordinary reading.

| Not B21 | Because | Signal |
|---|---|---|
| The fact was documented, correctly, and the reader's starting point led to it; nobody opened it | Nothing needs writing | B13 |
| Only an agent needs it: a flag, a tool trap, a workflow step | Its owner is a skill | B16 |
| Library or vendor docs were out of date | The owner is upstream | B14 |
| A convention a person stated for this repo | It is a rule, not a fact | B20 |
| One read away, or volatile (current load, today's CI state) | Writing it down saves nothing or goes stale at once | none |

Whether a candidate is B13 or B21 is settled in Phase 4c
([documentation lookup](documentation-lookup.md)), not by assumption: until the
records were searched, it stays a candidate. A wrong team record found on the way
is a B21 finding too, reported with its correction. Credentials are never a B21 item; at most, where they are
stored is.

### Feedback from outside the transcript

B18–B20 fire only on feedback somebody wrote down, and most of it never enters
the transcript: a bot review nobody opened, a thread answered after the session
ended, a team that does its acceptance in the ticket instead of the PR. Run the
pre-pass before judging them:

```bash
uv run "${CLAUDE_SKILL_DIR}/scripts/collect-review-findings.py" \
    --transcript-file <session.jsonl> [--output-format json]
```

`uv run` installs the shell parser (tree-sitter-bash) the script declares in
its header; it reads each command's structure — quoted text, heredocs,
`$(…)`, loops — from the parse tree.

The session is more than `--transcript-file`: every subagent keeps its own
transcript at `<session id>/subagents/agent-<agent id>.jsonl` beside
`<session id>.jsonl` (a Workflow's agents one level deeper, in
`subagents/workflows/wf_*/`), and the collector and `derive-session-scope.py`
read each of them with the main one; a symlinked `--transcript-file` is
resolved first. Only a session file named by its UUID has subagents: a converted transcript at a fixed path
(`/tmp/retro-codex-session.jsonl`) is read alone.
Their writes count like the main loop's, and an artefact a subagent created
but the main loop only mentioned counts as created. `transcripts` in the
output (and `transcripts read: 1 main + N subagent` in the text) names the
files read; on 2026-10-18 the main transcript alone yielded 4 of the 266
artefacts the session's 931 subagents and its main loop wrote to.

It reads every PR, MR and issue the session created or wrote to through `gh`,
`glab` (subcommands and `api`), the GitHub MCP tools, or git-workflow's
`pr-merge.sh`. A write counts when its **output reports** the target, never
from the command text alone: a report line is a URL alone on its line, a JSON
`html_url`/`web_url`, a CLI status line (`✓ …`, `- Creating issue in …`)
naming a URL, `owner/repo#N` or `#N`, or `pr-merge.sh`'s own `merged`,
`queued` and attestation lines. A link inside a PR body, a JSON answer or an
error message is running text and does not count. Each write takes only its
own number and its own `-R`; a bare `#N` needs that `-R`; several creates in
one call take one URL each, a create in a `for`/`while` loop takes every URL
of its kind, and a create never takes a URL a numbered write in the same call
reported. A create takes only a URL it printed, never an `owner/repo#N` or
`#N` status line; a refused `gh pr create` never takes the URL it names
below `… already exists:` (a `gh api …/pulls` create in the same call
still can). A `gh pr ready` or `merge` that names a branch instead of
a number takes only status lines (those of its `-R` repository), and it and
the creates run after all other writes, in command order, so in
`gh pr create … && gh pr ready <branch> …` the create keeps the URL it
printed (`created`) and the ready its `✓ … o/r#N` line.
A REST write on a literal PR/MR/issue endpoint counts by the
endpoint, and claims the URL it prints itself (a JSON `html_url` line, or the
line `--jq .html_url` prints), matched by repository and number, so
`issues/5` of a PR claims the `pull/5` URL; a create, a variable (also a
whole endpoint held in one) or a
numeric project id in the path counts by the output's report line of that
path's kind and number, or stays unresolved; a REST write on any other
endpoint (code scanning, workflow runs) does not count at all. Continued lines
(`\` + newline) are one command. A write inside a heredoc or quoted text,
`pr-merge.sh` included, is never attributed; a `$(…)` command substitution
inside double quotes (`echo "#5: $(gh pr merge …)"`) runs, only the text
around it is text; inside it the quoting starts afresh, and an escaped
`\$(` is text. Whenever a call that writes to a PR, MR or issue names a
target no write claimed — a report line, or any URL when a heredoc script may
have printed it — the call is listed as unresolved, so every write through
these tools ends attributed, unresolved or refused, never silently gone. A
call the harness refused (`is_error` without `Exit code N`) ran nothing. A
call with a write whose command the parser cannot read whole — a truncated
command, text that is not shell, or two lines the grammar joins into one
command — is unresolved. A
write that prints nothing counts only as `<verb> <number> -R <repo>`
outside any heredoc or quoted text, in a call the parser reads whole, that
carries no write as text and runs no program it carries. A call with a
heredoc counts only when it runs nothing but what it shows: every command
in it is a plain `gh` (`pr`, `issue`, `api`, `run`, `repo`, `release`),
`git` (`fetch`, `log`, `push`, `rev-parse`, `show`, `status`; no `-c`),
`python`, `python3`, `cat`, `echo`, `printf`, `grep`, `cd`, `head`, `tail`, `ls` or
`wc` with no assignment before it; no function, subshell, group, process
substitution, here-string, `export` or `unset` appears; every heredoc
delimiter is quoted as a whole (`'PY'`, `"PY"`, `\PY`), so a backtick or
`$(…)` in the body runs nothing; every end line is one bash takes (not the
delimiter with a trailing space, or indented by spaces, or without `<<-` by
tabs); and no backslash-newline appears, since bash keeps one inside a
quoted heredoc. So `python3 - <<'PY' … PY`, then `gh pr edit 89 -R o/r`,
counts; anything else leaves the write unresolved, as before.
A background run (a Bash call sent or moved to the
background, a Monitor) holds no output at all, so only such a numbered
write counts there, by its own words. Output that reports a failure is not a
success: an `HTTP 4xx/5xx`, glab's `422 {message: …}`, a JSON error body
with `"status":"405"` or `}gh: …` behind it, `GraphQL:` at a
line start or after a colon, a line starting with `x`/`X`/`✗`, `gh:`,
`failed to` or `Cannot perform`; and a write whose own `&& echo A || echo B`
printed B and not A. MCP writes count by their input. A `-R` with a scheme and a
host this run does not know (`-R https://x.org/g/p`), or naming `gitlab.com`,
`bitbucket.org` or `codeberg.org`, leaves the write unresolved; any other
dotted first segment is a GitLab group. A `curl` that writes (`-X
POST|PUT|PATCH|DELETE`, or a body or upload without `-G`) to a host other
than loopback is never attributed, not even against a forge API: it is listed
as unresolved as `curl -X <METHOD> <URL>`, query string and userinfo dropped,
so a ticket created in a tracker the core does not read shows up as a gap to
fill with `--feedback-file`. Only a curl the call runs as its own command
counts, also as the whole program of `bash -c '…'` (see below); one inside a
heredoc, a script file, a double-quoted shell program, a shell with another
option (`-e`, `-u`, `-n`, a long option) or a shell beside other commands is
not seen.
Writes through other tools — a script run in a
later call, a script file the call did not write itself, `wget` or another
HTTP client — are not seen at all; pass their PRs/MRs with `--pr-list`
(a fleet driver's `opened.jsonl` works unchanged). A call that is nothing
but one shell given its program in single quotes
(`bash -c 'cd /x && glab mr note 5 …'`, also `-lc`, `-xc`, `sh`, `zsh`) is read as
that program, because bash expands nothing in single quotes. The program
is the last word, and the options before it are `-c` with `-l` or `-x` only
(`-n` runs nothing; `-e` and `-u` keep the next rule). A program that
holds a write in text, starts a shell or an interpreter itself, or a shell
name built with `$(…)` keeps the next rule too. A trailing `&` or `;`
counts as something beside the shell. A program in
double quotes, or a shell with anything beside it (a redirect, a pipe, a
second command, an assignment before it), stays under the next rule. A call that holds
a write in text (a heredoc, a quoted string, or a list-form call such as
`["gh", "pr", …]`) and also runs a program it carries is unresolved, whether
or not that program writes: a shell given its program that is not read as
one (`bash <<…`, `bash -lc '…' | tee x`, `bash -ec '…'`, also with long options and option values such as
`bash --login -c '…'`, `bash --rcfile /tmp/rc -c '…'` or
`bash -o pipefail -c '…'`); another interpreter's heredoc or inline program
(`python3 - <<…`, `python3 -c '…'`, `node -e '…'`) with a process call such
as `subprocess`; or a script file the call writes from a heredoc
(`cat > x.sh <<…`, `cat >> x.sh <<…`, `cat <<… > x.sh`, `tee x.sh <<…`,
`cat <<… | tee x.sh`) and names again later, in any
form (`./x.sh`, `bash -x x.sh`, `timeout 60 x.sh`). A script file is one with
a script suffix, no suffix, or a `#!` line. This errs towards unresolved: a
script that only reads is listed too, a lost write is not possible. A
`python3 -c` without a process call, such as a JSON parser on a pipe, and a
body file (`cat > pr.md <<…` then `--body-file pr.md`) change nothing.
`--dry-run` stops only the `pr-merge.sh` command it is given to. A status
line `! … #N is already …` means the write to `#N` found nothing to do.
It follows native linked issues (closing references and issue URLs in the
description) one level, and lists every foreign comment, including each answer
inside a thread as its own `review-reply`. Short title/branch/tool references
remain contextual hints, not known tickets. Delegate relevant reference
resolution and retrieval to the owning integration, then supply normalized
local evidence via `--feedback-file`. No tracker is inferred from a prefix or
installed CLI. See [the feedback contract](feedback-contract.md).
GitLab is read only on the hosts given with `--gitlab-host`
(default `$GITLAB_HOST`, else `gitlab.com`), because `glab` sends its token to any host it is
pointed at. The text output trims bodies; read a finding in full from
`--output-format json` before classifying it. Each finding carries:

| Field | Meaning |
|---|---|
| `source` | `review-thread`, `review-reply` (an answer by somebody else inside a thread, with `thread`, `path`, `resolved`; the opening bot's own follow-ups are not listed), `review`, `pr-comment`, `mr-comment`, `issue-comment`; supplied tracker evidence uses `ticket-comment` and `ticket-transition` (see the feedback contract; other values are the integration's own and are classified from the body) |
| `author_class` | `human`, `bot`, `self`. `self` for native reads is the account running the script plus `--self-login`; imported identity classification belongs to its integration; in Outcome mode run by another account, pass the session's login. The agent's own comments and replies are counted, not listed; in a thread it opened, the answers by others are listed as `review-reply` |
| `report` | a bot's comment on the whole PR/MR (quality gate, coverage, summary), or a bot review that says it did not review (quota, rate limit); rendered apart from the findings. Any other bot review is a finding: its body can carry findings outside the diff. Bot approvals, also those GitHub dismissed on a later push, are not listed |
| `resolved` | the forge's thread state, where it has one |
| `commit_after` | the first PR/MR commit dated after the finding. A necessary sign that the finding changed the code, not proof: any later commit qualifies. A rebase re-dates every commit it replays, so a commit whose author date is also after the finding is preferred. Read it with `resolved` and `last_self_reply` |
| `last_self_reply` | the agent's last answer in the thread — the reason, when it rejected the finding. A later `review-reply` by a human can overturn it |
| `last_activity` | the latest entry in the thread; `--since` keeps a thread whose latest entry is at or after it |

Read `UNRESOLVED REF`, `UNSUPPORTED`, `NOT READ`, `TRUNCATED` and unresolved
forge-write lines first. These are coverage gaps, not artifacts without
findings. JSON `complete: false` makes the same distinction. A key-shaped name
such as `TYPO3-14` is not sent to a tracker to test whether it exists. Resolve
relevant hints through their owning context, or explicitly reject an irrelevant
candidate with a reason. An authorization failure is never proof of absence.
A finding answered and followed by no commit was
rejected; when a bot's findings are rejected again and again, the learning is
the reviewer's configuration in that repository (`project-rule`), not the
agent's work. At session end many reviews have not arrived yet — Outcome mode
(D4, D6) runs the same script later.

## Schicht C — Cross-Session

Not detectable from a single session. Session-file scan across projects.

| # | Signal | Hint at | Source |
|---|---|---|---|
| C1 | Same friction again | Same correction across multiple sessions — memory didn't stick | `scan-cross-session.py --user-correction-summary` (`cross_session_corrections`) and `--recurring-failures` |
| C2 | Cross-project pattern | Same friction class in N≥2 projects | `scan-cross-session.py --user-correction-summary` (`cross_project_corrections`) |
| C3 | Memory drift | `feedback_*.md` exists but assistant violated it anyway → skill needs it more prominently | JSONL diff against memory files |
| C4 | Prior measure needs an application check | Same problem after a prior change is a candidate; verify adoption, availability, loaded version, applicability, actual application and outcome | Evidence-backed Learning-Id/opportunity observations, not git history alone |
| C6 | Written rule violated repeatedly | A signal fired >=3x while a matching rule already exists in the always-loaded instructions | Prose has demonstrably failed — needs a mechanical gate, unless one is already deployed (see below) |
| C5 | Follow-up-fix session | A later session exists primarily to fix what an earlier session broke (mentions earlier commits, works on same files within 7 days with reverting edits, or `git revert` of earlier commits) | `scan-cross-session.py --follow-up-sessions`; the "mentions earlier commits" part stays model-read |
| C7 | Rule never applicable | A rule of one always-loaded instruction file, or of a skill's `SKILL.md` or reference file, whose keywords no session in a large window matched | `scan-cross-session.py --rule-tally <file>`; a removal candidate for "Instruction pruning", never removal evidence |

The C1, C5 and C7 modes read every tool call in the window, so they run on
demand (`/retro audit`), not per event. The C1 and C5 modes report only what
recurs in at least two sessions; each names the sessions and caps its lists at
`--limit`. A C1 or C5 hit says where to look; the model still reads the two
sessions before calling it a finding. A C7 candidate is a zero with no
session to read.

- `--recurring-failures` groups failed tool calls by tool plus the line that
  names the failure, with paths, hashes and numbers dropped. Calls a hook or
  the harness refused are left out and counted — a refusal shows that a
  deployed gate fired; C6 reads it, and classification asks whether the
  refusal was right (`classification-heuristic.md` § An existing control);
  `--include-refusals` lists them anyway.
- `--follow-up-sessions` reports `reverted_commits` (a `git revert` of a commit
  an earlier session wrote, matched through `git commit` output) and
  `rewritten_edits` (a later `Edit`/`MultiEdit` whose `old_string` holds text an
  earlier session wrote, `exact_revert` when it put the earlier text back).
  Files are keyed by repository and path inside it, so the worktrees of one
  repository — removed ones included — share a key. Edits made through Bash are
  not counted yet.
- `--rule-tally <file>` (C7) parses the Markdown file and reads each
  top-level list item as a rule; prose outside list items is not tallied
  (`lines_outside_rules`). A rule's id is its `[→A123]` anchors, else a hash
  of its text, with `line` giving its place. Its keywords are its code spans,
  cut before a placeholder (`<n>`, `{X}`, `*`, `…`), and a short bare word left before a cut (`try {…}`) is dropped; a rule without one is
  `not_measurable`. Per rule it counts the sessions where a tool-call input,
  tool result or user turn names a keyword as a word of its own (`applicable_sessions`, ids in
  `sessions`) and, among them, failed calls that were not refusals and user
  corrections (`violation_candidate_sessions`, ids in
  `violation_candidates`). A text that quotes the rule's opening, tally
  output, or a session that ran a tally does not count; query the output in
  the session that ran it. A keyword that is example output, a notation or
  a letter placeholder cannot occur literally: ignore it, and report a rule
  as not measurable when no keyword is left. A short option inside a bundle
  (`ls -l` in `ls -al`) is missed. `never_applicable` stays `null` while fewer than
  `--min-sessions` (30) sessions were scanned. For a repository's
  `AGENTS.md`, pass `--project=<slug>`, or other projects' sessions fill the
  window. Subagent transcripts are not read, which errs toward "never
  applicable". Whether a session followed or violated the rule is read, not
  counted. A rule that prevents its mistake silently also looks never
  applicable, so a C7 hit only starts "Instruction pruning"
  (`classification-heuristic.md`).

A C6 finding carries `gate_observed`. It is true when a PreToolUse hook denied
a call in this same session for the rule C6 is escalating — the denial reaches
the transcript as that call's tool result, and two of the rule's keywords must
appear in it. Then the control already exists and the finding is not "build a
gate" but "find out why these N passed the one that is installed": the gate may
exempt the shape deliberately, or the detector may be counting what it permits.
False when nothing in the session is attributable to the rule, which is not
proof that no gate exists — check the configured hooks before proposing one.

## Schicht D — Outcome (Post-Session, requires latency)

For C4 and material D claims, `session-metrics.md` defines observed time/usage,
configuration roles and the explicit later-opportunity input accepted by
`scan-cross-session.py --learning-observations`. Separate applicable opportunities,
tested applications, successes and unassessed states. Duplicate transcripts are
not independent evidence. Absent opportunities and missing coverage establish
neither success nor failure. Green CI or a revert still requires cause analysis.

What happened to the session's output **after** it left the session — good OR
bad? These signals require waiting (days to weeks) before they become reliable.
Best run periodically via `/retro outcome --since 30d`, not at session end.

D1–D10 are **candidate adverse outcomes**; inspect their causes before
attributing failure. **D11 is the positive mirror:** persistence nominates a
generalizable approach for investigation. A merged, unreverted, CI-green change
demonstrates acceptance, persistence and the checks that ran. Actual use and
benefit require separate evidence (`learning-contract.md`); an unused change
can remain green indefinitely. Preserve untested effectiveness explicitly.

| # | Signal | Detection | Hint at |
|---|---|---|---|
| D1 | Session commit reverted | `git log --grep="revert" + ($commit_sha within revert body)` | Output was wrong |
| D2 | Session commit superseded | Same file touched again within 7 days, diff shows substantial revert of session's changes | Output unfinished or wrong direction |
| D3 | Session PR closed without merge | `gh pr view --json closedAt,merged,state` shows closed, not merged | Output rejected |
| D4 | Session PR required major changes | `collect-review-findings.py` lists human or bot review threads and replies, or findings with `commit_after` — GitHub and GitLab — or a `CHANGES_REQUESTED` review (GitHub; GitLab approvals are not read) | Output below standard; each finding is a B19 candidate |
| D5 | CI failed on session commit | `gh run list --commit $sha --json conclusion` | Output was broken |
| D6 | Issue or ticket feedback after the session | `collect-review-findings.py --since <session end>`: comments and status changes on the linked issues and supplied tracker evidence; plus `gh issue list --search "filename after:$session_date"` for issues that link nothing | Output caused a bug, the acceptance happened in the ticket, or a requirement grew after the session; read the cause before treating it as a fault of the session |
| D7 | Follow-up session detected | Schicht C5 cross-referenced from outcome perspective | Session output didn't last |
| D8 | Regression in test suite | Test that passed at session end now fails on a later commit | Output regressed |
| D9 | Code reverted in same file within 30 days | Diff-based: session's net contribution to file is largely undone | Output not durable |
| D10 | External tracker mention (out-of-scope marker) | Issue/PR/Slack reference using session commit/PR ID (requires external integration; v0.2+) | Output had external impact |
| **D11** | **Persistent change (positive candidate)** | Session's change survived the window: merged (`gh pr view --json mergedAt,reviewDecision`), not reverted or superseded (inverse of D1/D2/D9), CI green (`gh run list --commit $sha --json conclusion`), and its approach may generalize | Investigate availability, applicable opportunities, actual application and outcomes before claiming benefit; a bounded procedure may be codified with its evidence and untested limits → `skill-update` |
| **D12** | **Superseded temporary copy (positive/cleanup)** | A tracked `canonical-source` change is accepted, delivered and reachable by the intended reader while the skill still carries its labelled copy (`Learning-Id`, authority and upstream link per `destination-taxonomy.md` §7); a merge alone is insufficient | Verify actual availability, then prune to a reference plus the agent-specific delta; keep the active bridge if delivery is pending → `skill-update` (prune) |

### Stale-open is not an outcome

Read the diff, not the metadata. A PR/MR that is **still open and old** is
*undecided*, not rejected. It is
neither D3 (closed without merge) nor a failure signal — and it must never be
classified "obsolete" from metadata alone. Age, a `has_conflicts` flag, and a
title keyword ("migration", "drop X") are **identical** for a dead change and
for a *blocked cleanup change* that is exactly what should land once its
precondition is met. The difference lives only in the diff and in the current
state of the target branch.

Before calling any stale-open artefact obsolete:

1. **Read its diff.** What would merging it actually do?
2. **Read the target branch now.** Does `main` already contain what the diff
   would do? Only then is it genuinely obsolete → propose closing it.
3. **Otherwise it is blocked, not dead.** The classification is "blocked", and
   the useful question is *by what* — surface the precondition, do not propose a
   close.

A migration-completion or cleanup PR is the textbook trap: it looks abandoned
and is in fact the finish line waiting on a cutover.

### When NOT to use Schicht D

- Session is too recent (< 24h) — most D signals haven't had time to manifest
- Session was a refactor or doc-only change — D2/D9 fire spuriously
- Working on a long-lived feature branch — `git log --grep="revert"` is noisy
- Change is **local / specific with no transferable approach** — D11 must NOT fire; codifying a one-off is exactly the noise the generalizability filter exists to stop (see B16–B21: "would a future agent re-derive this?")
- A PR/MR is **open and stale** — that is not a D-signal at all; see [Stale-open is not an outcome](#stale-open-is-not-an-outcome) above before proposing to close it

D mode is best for **monthly retros over a 30-day window**, not real-time.

## Schicht E — Constitutional (Audit mode; E1, E7 and E8 also in a sweep)

Cross-session architectural patterns. Detectable only with longer horizon (weeks/months). Output class is "architectural finding", not "friction finding" — different severity logic, different destinations (often `project-rule` + ADR update, not `skill-update`).

| # | Signal | Detection | Hint at |
|---|---|---|---|
| E1 | ADR violation pattern | An accepted decision record — an ADR, or an `AGENTS.md` rule with a `**Touches:**` field — anchors a path that a change crossed. `check-decision-records.py --changed-file …` lists the records whose anchors the change lies under. It matches paths only, so each hit is a candidate until the reading pass shows that the change contradicts the decision | Design erosion, or a decision the agent could not reach |
| E2 | AGENTS.md rule compliance trend | Rules in `AGENTS.md` (or legacy `feedback_*.md` memories) exist but sessions repeatedly violate them | Rules aren't reaching the agent |
| E3 | Test coverage trend | Coverage over recent commits trending down | Regression in quality discipline |
| E4 | Skill-inventory drift | Skill count growing without corresponding scope; redundant skills present | Bloat / fragmentation |
| E5 | Dependency staleness trend | Outdated-tool warnings (A16) recurring across sessions | Library maintenance gap |
| E6 | Convention divergence | Style/naming patterns diverging across recent commits | Onboarding or review gap |
| E7 | Decision-record policy undefined | The root `AGENTS.md` does not say whether the project keeps ADRs, or says it inconsistently: the declared directory is missing or has no `AGENTS.md` of its own, `no` names no other place for decisions, or two lines disagree (`check-decision-records.py`) | Decisions land in no agreed place, so a later session cannot find them |
| E8 | Decision anchor gone | A binding record names a path in its `**Touches:**` field that no longer exists (`check-decision-records.py`) | The decision may describe code that moved or went; a missing path does not prove the decision wrong |

E mode is best for **monthly or quarterly reviews**, with tech-lead-level actor and ADR-style output (not per-developer per-session).

E1, E7 and E8 also run in a sweep when the session changed files in a
repository, or when retro is about to write a decision there: run
`check-decision-records.py --repo <repo>` with each changed path as
`--changed-file`. The changed paths are the session's committed and
uncommitted ones: `git -C <repo> diff --name-only <base>` (commits since the
base plus the working tree) and `git -C <repo> ls-files --others
--exclude-standard` (new files). Each run reports E7 when the declaration is
undefined or inconsistent; the project owner decides yes or no, never retro. A record
without a `**Touches:**` field is reported as unanchored, not as a finding.
A record binds unless its status starts with superseded, deprecated, rejected,
withdrawn, retired, proposed or draft, or their German forms (abgelöst,
ersetzt, verworfen, zurückgezogen, vorgeschlagen, Entwurf); E1 and E8 consider
binding records only. The script reads the records in the declared directory
and the rules with a `**Touches:**` field in every `AGENTS.md` of the
repository; anchors in other linked documents are not checked.
The script compares paths only. Names in a record's prose are not matched
against the code, because that approach flagged 9 false hits in 10 when
Trail-Code measured it (trailhq/Trail-Code, learning `l-3cfeb3b1`).

## Future directions (not implemented)

External-feedback ingestion would extend the catalog significantly:

- **Sentry / error tracker integration** — production crashes correlated to session-touched files
- **Unlinked tracker filings** — native issue links and supplied tracker evidence are in scope; finding other bug reports needs the owning integration
- **Slack / Matrix mentions** — customer/team feedback referencing session commits
- **PagerDuty / OnCall** — production incidents correlated to session output
- **Documentation drift detection** — docs changed but corresponding code didn't (or vice versa)

Each source needs an integration. Track interest before implementing.

## Notes

- **Pre-pass output is structured JSON** consumed by the LLM in Schicht B. The LLM doesn't re-scan the transcript for A-signals.
- **False positives are expected** in Schicht A; B filters them.
- **Schicht C is optional**. It scans session JSONL across projects; absence of multi-session history just means C-signals stay empty.
- **Schicht D requires latency.** Don't run at session end; run monthly with `--since 30d`.
- **Schicht E (audit mode) requires longer horizon.** Quarterly cadence; tech-lead actor.
- **Severity grading happens during classification**, not detection. A single A1 (tool error) might be trivial or critical depending on context — the LLM decides during enrichment.
