<!-- SPDX-License-Identifier: CC-BY-SA-4.0 -->
<!-- SPDX-FileCopyrightText: Lufox Digital GmbH -->

# Patch Workflow

How `/retro` materializes the repo-patching destinations: `skill-update`,
`new-skill` (both against a *skill source repo*), and `harness-artefact`
(against the *target repo where the friction happened*). See
"Harness artefacts" below for what differs in the third case.

## Core rule

**Patches always target the source repo. Never the local plugin cache.**

Cache (`~/.claude/plugins/cache/`) is overwritten on plugin update. Edits there are lost.

## Authorization and scope

Before writing, identify the existing authorization for the target, action and
audience. Carry out covered changes and report them; do not ask again merely
because the pipeline reaches materialization. Ask only for an uncovered
decision, such as a new policy, a different private repository or disclosure
to a wider audience. Preparation and read-only checks may continue while that
decision is open. Process criticism creates no new authority. Preserve the
user's limits on publication, shared resources, access and costs.

For team-visible promotion, name what will become visible and to whom. Use
existing explicit permission when it covers that content and audience;
otherwise obtain it before posting. Retro neither invents permission nor adds
a redundant approval round.

## Learning identity and handoff

Keep the existing `Learning-Id` across the finding, patch, PR and later
observations. In the proposal or its linked report, retain the statement kind,
evidence, scope, owning source/decision and expected behavior change from
`learning-contract.md`. For material measures, add the target and what would
confirm, refute or leave the expected benefit open. Reference shared run
provenance rather than duplicating configuration metadata in every finding.

For a recurring problem, record the attempt and its outcome in the existing
owner record as described in [prior-attempts.md](prior-attempts.md). Give a different
intervention its own Learning-Id linked to the earlier problem.
Keep historical opportunity counts attached to the intervention they evaluated.

Track these states with evidence; none implies the next:

| State | Evidence |
|---|---|
| Justified | Observation, verified fact or valid decision, with uncertainties |
| Prepared/implemented | Inspectable patch, PR, record or configuration change |
| Accepted | Responsible owner has adopted it, where required |
| Available | Intended reader/agent can reach the delivered content or tool through its normal entry point |
| Applied | A suitable later task actually used it |
| Effect observed | Outcome supports or refutes the expected benefit within the observed scope |

A PR URL proves preparation. Merge establishes repository acceptance; green
CI proves its known checks, not acceptance, use or benefit. A skill may still
await distribution. Unknown
states stay unknown. Preserve an active handoff reference until availability
is verified (`promote-mode.md`); rejected, closed or undelivered changes need
reclassification, not silent retirement of their source. Availability does
not require waiting for later application or effect, and unmeasured later
effect does not block completion of the original task.

## Workspace selection

For each skill-update target, select a working directory in this order:

1. **Existing local checkout:** look in the user's projects directory (if known)
   for a checkout whose `origin` remote matches the skill's repository URL.
   Bare layout (`<project>/.bare`): create a fresh worktree off the fetched
   default branch with `scripts/materialize-pr.sh start <project> <branch>`;
   never edit in `<project>/main/`. Plain clone: use it if it is clean and on
   the default branch. Enables seamless manual follow-up by user.
2. **Fresh clone:** Otherwise clone into `/tmp/retro-workspace/<skill-name>/`
   → Tell user where the clone lives in case they want to inspect.

If the existing checkout is **dirty** (uncommitted changes), do NOT use it — fall back to /tmp clone. Tell the user why:

```
<checkout> has 3 uncommitted changes; using /tmp/retro-workspace/<skill>/ instead.
```

## Dedup check: has the fix already landed?

Before authoring anything, search the target repo for the fix already existing —
the incident that produced this finding was usually also worked by someone else
(a sibling session, a parallel retro, the maintainer). After fetching, on the
current default branch:

```bash
git log --oneline -20 origin/main -- <files the fix would touch>
git log --grep '<incident keyword>' --oneline origin/main
gh pr list --repo <owner/repo> --state all --search '<incident keyword>' --limit 10
git grep -n -i -E '^#+ .*<word>' origin/main -- '*.md'
```

The last line finds the duplicate the history of the target file cannot show:
a section on the same topic in another file of the skill. `<word>` is one
distinctive word of the topic, never the finding's title, which a section
rarely repeats verbatim; run the line once per word, and drop `^#+ .*` to
search body text when the headings give nothing. Open each hit's section. It
is a duplicate only if it states the same rule, and then the proposal becomes
an edit of that section, plus a pointer from the file you meant to change. A
shared word alone is no duplicate. (Seen on git-workflow: a fork-stack
paragraph was added to `merge-dependencies.md` although `stack` in the
headings of `pull-request-workflow.md` lists "A stack needs push access to the
repository the PRs target".)

A duplicate found is a proposal **withdrawn** (or re-scoped to the delta the
landed fix lacks), not a second PR. Skipping this check does not fail fast — it
fails at merge time, days later, as a rebase conflict whose main side already
contains the feature, and the reflexive keep-my-side resolution then *reverts*
whatever the landed version gained since. Observed 2026-08-18:
`netresearch/jira-skill` #194, a retro-authored port that an independently
merged commit (39ed9ce) had superseded with a hardened variant; the PR survived
five days and two review passes before the conflict exposed it, and preferring
the PR side would have silently dropped main's mention gate.

## Branch naming

```
feat/retro-<short-slug>
```

Slug derived from finding title, kebab-case, max 40 chars.

Examples:
- `feat/retro-add-bun-vs-npm-rule`
- `feat/retro-fix-yaml-parse-tool-choice`

## Commit conventions

- **Conventional Commits format:** `<type>(<scope>): <summary>`
- **`Learning-Id:` trailer** in every retro materialization commit: a stable
  id reused for the same learning across attempts, or minted at Phase 7 for a new finding (`retro-YYYYMMDD-<slug>`, e.g.
  `retro-20260814-copilot-quota-monthly`). The same id goes into the PR body,
  a materialized checkpoint's `learning_id:` field, and an eval stub where its
  layout has a place for it (retro's own Markdown fixtures have frontmatter; an
  `evals.json` record has no such field, so there the trailer and the checkpoint
  carry the chain). It is the provenance chain: `git log --grep 'Learning-Id:'`
  and a grep over `checkpoints.yaml` recover every artefact a finding
  produced — which is what makes a landed learning traceable, and prunable
  when superseded (D12).
  - Types: `feat`, `fix`, `docs`, `refactor`, `chore`
- **DCO sign-off (required).** Commit with `git commit -s` so a `Signed-off-by:`
  trailer matching the commit author is added. Netresearch skill repos enforce
  the DCO check — **without sign-off the PR is BLOCKED even when every other
  check is green** (this is the single most common reason retro-created PRs
  stall). Before pushing, verify:
  ```bash
  git log -1 --format='%(trailers:key=Signed-off-by)'   # must be non-empty
  ```
- **Pass the message via `-F <file>`, not inline `-m`,** whenever it contains
  quotes, backticks, or other shell-special characters — inline `-m` mangles
  them mid-shell and produces a corrupted or partial commit message.
- **No attribution the harness invented; keep the attribution the user defined.**
  Never add "Generated with Claude Code" or "Co-Authored-By: Claude" — the
  harness suggests those, and `Co-Authored-By` asserts a legal person who shares
  liability. But where the user's own rules *prescribe* a disclosure — a
  vendor-neutral `Assisted-by:` / `Agent-Session:` trailer, say — that is a
  requirement, not a violation, and a commit without it is the defect. Read
  `~/.claude/CLAUDE.md` before deciding, and check the target repo's own history:
  if its commits carry the trailers, so must yours.
- **Preserve signing.** Never pass `--no-gpg-sign` or `-c commit.gpgsign=false` — see the user's global rules (`~/.claude/CLAUDE.md`). (GPG signing and DCO sign-off are independent — you need *both*.)
- **Preserve hooks.** Never pass `--no-verify`. If a hook fails, investigate.
- **Atomic.** One logical change per commit.

Commit message body should reference the friction:

```
feat(triggers): add bun detection to trigger description

A /retro session on 2026-05-11 found the assistant suggested npm
in 4 turns despite the project using bun. The skill description
didn't include 'bun' as a trigger keyword.
```

## Self-review before push

A `/retro` skill-update **authors content into another skill** — commands,
recipes, code examples. That content can be plausible but wrong, and once
merged it ships as authoritative guidance. Before pushing, re-read your own
diff and check:

- Every command/recipe you wrote **would actually run as written** (flags exist,
  quoting is correct, the example is internally consistent — e.g. don't claim an
  *unescaped* quote closes a string while showing an *escaped* one).
- Any "do X then Y" sequence is coherent (no step that contradicts a prior step).
- The root cause in the commit/PR body is one you **verified**, not inferred — if
  you didn't confirm it, say "suspected" rather than asserting it.
- **Prefer deletion over exception.** If the friction is caused by an obsolete or
  harmful instruction, a `skill-update` may be a pure *removal* diff — don't add a
  new exception alongside the bad rule (see `classification-heuristic.md` →
  "Instruction pruning"). Cite where the behaviour is already covered.
- **Reject wording-only churn.** If an edit only rephrases without changing
  behaviour, drop it — it is noise the next retro will re-flag.
- **Run the target skill's own gates locally — reading the diff is not enough.**
  Before pushing, run the destination repo's validator (`skill-repo`'s
  `validate-skill.sh`: SKILL.md line cap, frontmatter, structure), its linters,
  and any script self-tests. A structural gate like the 500-body-line SKILL.md limit
  fails in CI, never in a re-read — and note SKILL.md often sits *at* the cap, so
  put new prose in a reference file, not SKILL.md.
  `materialize-pr.sh finish` runs the target's pre-commit hooks on the named
  files, keeps what the fixer hooks change and appends a hook that still fails
  to the PR body, with credentials masked. A pre-commit hook installed as a
  git hook in the clone still runs at the commit, and its failure stops the
  script before the push. It does so by itself only for a `github.com/netresearch/*` origin,
  because the hooks run code the target's config names; for another target
  set `MATERIALIZE_PR_HOOKS=1` once you trust that repository; the script
  says when it skipped the hooks. On the
  hand-written path, run `pre-commit run --files <files>` yourself.
- **An eval you add or tighten carries `samples`.** A pattern-bearing assertion
  with no `samples.passing` / `samples.failing` is never executed by anything —
  see `eval-integration.md`. Run the check before committing:
  ```bash
  uv run ${CLAUDE_SKILL_DIR}/scripts/check-eval-samples.py --repo . <path>/evals.json
  ```
  It compares each eval against the base revision and reports the ones that are
  new or whose assertions changed without samples. `materialize-pr.sh finish`
  (promote mode) runs it itself and refuses to commit; on the hand-rolled path
  below it is this step. Add the samples — do not stage the file separately.
- **Change every occurrence of a recurring rule in one pass.** When the fix is a
  policy stated in more than one place (a SKILL.md step, a reference section, a
  script header/output), grep the term and update all of them together, then
  confirm no file still states the old rule. Reactive one-spot edits leave the
  skill contradicting itself.
- **Strip identifiers of private work before pushing to a public repository.**
  A learning usually comes from work on internal or customer systems, and its
  "Observed" paragraph carries their names: project or group paths on a
  private forge, private ticket keys, internal hostnames, customer names.
  Before pushing to a public skill repository, check the visibility of the
  target (`gh api repos/<owner>/<repo> --jq .visibility`), grep every commit
  the push publishes, with its message (`git log -p origin/main..HEAD`, not
  only the net diff, which hides a name a later commit removed), and the PR
  body for those names, and describe the case by its role ("a downstream
  project image", "an internal PHP base image"). The
  mechanism, the commands and the measured numbers stay; only the names go.
  Strip them before the first push, because amending later still leaves the
  pushed commit fetchable until the forge collects it.

Observed failures: a retro shipped a self-contradictory `--force-with-lease`
recipe and a contradictory escaping example, both caught only by an external
reviewer, plus a wrong "main lags origin" root cause that only the user caught. A
later retro broke the target's Skill Validation CI (the SKILL.md edit went over
the SKILL.md size cap, invisible to a diff read), and a policy change patched one spot
at a time, leaving a SKILL.md step contradicting its own reference across several
review rounds until the user demanded it be done in one coherent pass. Another
retro pushed a customer's project path and an internal forge reference into a
public skill repository; the author's own review before the merge caught it,
after the commit had already been pushed. A
30-second self-review plus running the target's validator would have caught all
of these.

## PR creation

GitHub:
```bash
gh pr create --draft --title "<title>" --body "<body>"
```

GitLab (Netresearch internal):
```bash
glab mr create --draft --title "<title>" --description "<body>"
```

Open PRs/MRs as drafts unless the existing mandate explicitly includes release
to reviewers. Leaving draft can summon maintainers and bot reviews, so check
that action's scope rather than inferring it from permission to edit.
`materialize-pr.sh finish` opens drafts.

`glab mr create` has no `--hostname` flag. The host comes from `GITLAB_HOST`
(e.g. `git.netresearch.de`) or from `-R <host>/<group>/<repo>`.

### PR body template

```markdown
## Summary

<1-2 sentences>

## Came from

Opened by a [lufox-digital/retro-skill](https://github.com/lufox-digital/retro-skill) `/retro` run on <date>, session <session-id>
Finding: <friction signal id> — <one-line description>
Learning-Id: <retro-YYYYMMDD-slug>

- **Symptom:** <observed problem, successful outcome or explicit valid decision>
- **Cause:** <verified mechanism/prerequisites; label an unconfirmed explanation as a hypothesis>
- **Required behavior:** <what the agent must do instead>
- **Verification:** <eval id (`evals/evals.json` name) or checkpoint id (`checkpoints.yaml` key)>

## Change

<what was changed>

## Test plan

- [ ] <verification step>
- [ ] <verification step>
```

The first line of `## Came from` is the provenance line, and every PR or MR a
retro run opens carries it: `skill-update`, `harness-artefact`, `new-skill`,
`canonical-source`, on GitHub and GitLab alike. A maintainer of the target repo
does not know what `/retro` is; the line names the tool that caused the change
and links where it is documented. `materialize-pr.sh finish` refuses a body
file whose first non-empty line under `## Came from` does not start with the
linked prefix (`Opened by a
[lufox-digital/retro-skill](https://github.com/lufox-digital/retro-skill)`); the
prefix anywhere else, or an issue link to the repo, does not count. It is not
the AI-disclosure footer — that one follows the user's rules and stays a
separate line. Where the target
repo bans tool or agent mentions, its rule wins: drop the line, open that PR
without the script, and say so in the Phase-10 report.

The Symptom/Cause/Required behavior/Verification fields follow the canonical
failure-pattern schema defined in `skill-repo-skill`'s
[skills/skill-repo/references/materialization-contract.md](https://github.com/netresearch/skill-repo-skill/blob/main/skills/skill-repo/references/materialization-contract.md) — do not redefine the schema here.

## Private-repository scope

Before pushing to a private host, verify that existing authorization names or
otherwise clearly covers this repository, action and audience. If not, prompt
the user after preparing the reviewable change:

```
Target: git.netresearch.de/x/y (private)
This will push to a private host. Proceed? [y/N]
```

Remember the covered scope for the session; do not repeat the question for the
same repository and action.

## Harness artefacts — target repo, not skill repo

`harness-artefact` (destination 6) patches the repo the friction happened in.
Everything above still applies — branch naming, Conventional Commits, DCO
sign-off, signing, no `--no-verify`, self-review, PR body — with five
differences.

### 1. Target selection

The target is the repo the session was working in, not a skill repo. Skill
discovery does not apply; there is nothing to look up. The instrument is chosen
by enforcement strength, not convenience — see
`agent-harness-skill/references/enforcement-mechanisms.md`, which ranks all ten
from server-side to convention-based.

That repo is usually **dirty**, because the session just worked in it. Do not
stash and do not commit unrelated work. Add a worktree off the same repo and
patch there:

```bash
git -C <repo>/.bare worktree add ../feat-retro-<slug> -b feat/retro-<slug> origin/<default-branch>
```

Fall back to the /tmp clone rule above if the repo is not worktree-shaped.
Patching another repository requires authorization covering that target; use
permission already given or ask only if it is outside the mandate.

### 2. Verify before bootstrapping

`agent-harness-skill` requires **verify first, bootstrap second**. Before
proposing any artefact, check whether it already exists —
`agent-harness-skill/scripts/verify-harness.sh` reports this, and
`agent-harness-skill/checkpoints.yaml` (`AH-*`) names the exact file globs. A
hook config, a CI workflow, and a PR template are almost never absent outright;
the real finding is usually that the existing one does not cover this check.

Extend the existing artefact. Never overwrite a hook config or a workflow file
with a template — that silently drops whatever the team already enforces.

### 3. CI/hook parity is part of the materialization

If the proposed artefact is a CI check meeting the fast-check definition
(deterministic, under ~5s, no external dependencies — see
`enforcement-mechanisms.md`), the same command must also land in the repo's
pre-commit hook config, in the **same PR**. A CI check without the matching hook
is a half-materialized proposal; say so rather than shipping the half.
Parity covers fast checks only and means a pre-commit hook. A check too slow
for that, such as a full test suite, is no parity case and stays CI-only
(`enforcement-mechanisms.md`, "What counts as a fast check"). Moving a slow
hook step to `pre-push` is that file's fix for a bypassed hook ("How parity
fails in practice"), not a parity requirement.

The reverse does not hold: a hook may exist without a CI counterpart only when
the check cannot run in CI at all, which is rare.

### 4. Server-side instruments are not a PR

Branch protection and rulesets are shared server-side configuration, applied
through the owning API rather than a file patch. They require authorization
covering the exact target and effect. Without it, prepare a command/specification
for the user and mark the row `manual` in the Phase-10 report:

```bash
gh api -X PUT repos/<owner>/<repo>/branches/<branch>/protection --input <spec>.json
```

State what the rule would enforce and what it would block. If the existing
mandate covers applying it, use the owning integration and read back the
result; otherwise the user runs it. Never report an emitted command as applied.

### 5. Linter and analyzer rules

A new rule in a linter the repo already runs needs no new instrument and no new
file — it is a config edit (`phpstan.neon` level, an ESLint rule entry, a
`.yamllint.yml` rule, `fail_level: error` on a reviewdog action). Prefer it over
a new hook or workflow whenever the analyzer is already wired in.

Verify the rule actually fires on the friction as it occurred before proposing
it, or, after a green session with no friction, on the defect class it guards,
with its firing count over the transcript reported and each hit read as a false
positive or a missed instance. A rule that does not reproduce the failure is
not a gate. Wiring an existing project command into CI or a hook adds no rule:
it needs that command to pass on the base branch and one run of the new CI job
or hook that executes it as configured.

## New-skill workflow

For `new-skill` destination:

1. Resolve the name (kebab-case) from the agreed scope
2. Resolve the target org; ask if the mandate leaves ownership unresolved
3. Invoke `skill-repo-skill` scaffolding (see its [skills/skill-repo/references/materialization-contract.md](https://github.com/netresearch/skill-repo-skill/blob/main/skills/skill-repo/references/materialization-contract.md))
4. Initial commit includes:
   - Standard scaffolding (plugin.json, composer.json, licenses, README, AGENTS.md)
   - One reference doc covering the friction pattern
   - One eval covering the friction (TDD)
   - SKILL.md with initial trigger description and workflow

Check authorization before creating the repository or pushing; ask only if
that action is not already covered. Marketplace listing remains a separate
action requiring its own scope.

## Reporting

At end of `/retro`, output a table:

```
| # | Destination | Action | Target | Status |
|---|---|---|---|---|
| 1 | personal-rule | wrote | ~/.claude/CLAUDE.md | ✓ |
| 2 | skill-update | opened PR | github.com/.../foo-skill#42 | ✓ |
| 3 | checkpoint | edited | bar-skill/checkpoints.yaml (AH-12) | ✓ pending push |
| 4a | harness-artefact | opened PR | github.com/.../app#77 (lefthook.yml) | ✓ |
| 4b | skill-update | opened PR | github.com/.../baz-skill#12 (install recipe) | ✓ |
| 5 | harness-artefact | manual | branch protection — command emitted, not applied | ⚠ user action |
```

A paired materialization (`destination-taxonomy.md`, "Paired materialization")
occupies two rows sharing one number, as `4a`/`4b` above — one authorization unit, two
artefacts, each with its own status so a half-failed pair stays visible.
Server-side instruments not authorized for execution are reported `manual`;
those applied within an explicit mandate need readback evidence like any other
shared-resource change. Report implementation, acceptance, availability and
later effect separately; a green check in this table certifies only its named
action.

## See also

- `references/skill-discovery.md` — How targets are identified
- `references/destination-taxonomy.md` — Materialization formats per destination
- [skill-repo-skill/skills/skill-repo/references/materialization-contract.md](https://github.com/netresearch/skill-repo-skill/blob/main/skills/skill-repo/references/materialization-contract.md) — Canonical failure-pattern schema
- Signing and merging: keep commit signing (Commit conventions above); retro never merges (SKILL.md, "Never: auto-merge")

## Bulk / outward materializations: deterministic text, byte verification

When one finding materializes into MANY artefacts (a PR fan-out) or into a
foreign org, do not let each agent re-type the approved text:

1. Encode the exact approved content in a patch script (anchored inserts
   with assertions) — the approval covers bytes, not intent.
2. Agents apply the script mechanically; an assertion failure is returned,
   never repaired creatively.
3. A verifier rebuilds base + patch and compares **byte-identical** (sha256)
   against each pushed head, plus trailers/sign-off — "looks the same" is
   not verification.

Same materialize-then-verify discipline as promote mode, applied to outward
writes; nine upstream PRs shipped drift-free this way (2026-08-14).
