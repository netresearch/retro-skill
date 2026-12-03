#!/usr/bin/env -S uv run --script
# SPDX-License-Identifier: MIT
# SPDX-FileCopyrightText: Lufox Digital GmbH
#
# /// script
# requires-python = ">=3.11"
# dependencies = ["tree-sitter==0.26.0", "tree-sitter-bash==0.25.1"]
# ///
"""
collect-review-findings.py — what reviewers, maintainers and tickets said about
a session's PRs, MRs and issues.

A review finding is a defect that passed every check the agent ran. That makes
it the most precise input a retro gets — and until now the retro saw one only
when the agent happened to read it inside the session. Findings that arrived
later, bot reviews nobody opened, and the feedback a team writes into the
ticket instead of the PR never reached it.

This script reads them from the forge and the tracker:

- per PR (GitHub): review threads, review bodies, PR comments, commits
- per MR (GitLab): discussions (threads and plain notes), commits
- linked issues: GitHub `closingIssuesReferences`, GitLab `closes_issues`, and
  issue URLs in the PR/MR description — their comments
- additional trackers: normalized evidence explicitly supplied with --feedback-file
- short references in titles, branches and tool exchanges: unresolved hints,
  never an instruction to discover a tracker or try its default account

Every answer by somebody else inside a thread is its own `review-reply`
finding: a human's "please do fix it" under a bot finding the agent rejected is
the feedback that overturns the rejection. A GitLab host is contacted only when
named with `--gitlab-host` (default `$GITLAB_HOST`), because `glab` sends its
token to whatever host it is given. A token in `GITLAB_TOKEN`,
`GITLAB_ACCESS_TOKEN` or `OAUTH_TOKEN` reaches glab only on calls to the host
`$GITLAB_HOST` (or `$GITLAB_URI`, `$GL_HOST`) names (and `CI_JOB_TOKEN` only on calls to `$CI_SERVER_FQDN`);
for any other host glab runs without them and uses the credentials it stores
for that host. Comment bodies, titles, the agent's last reply in a thread and
error lines pass through `mask-secrets.py`, supplied feedback included.

Every finding carries `source`, `author_class` (`self` · `bot` · `human`),
`resolved` where the forge says so, and `commit_after`: the first commit on
the PR/MR dated after the finding. That is a necessary sign that the finding
changed the code, not proof — any later commit qualifies. A rebase re-dates
every commit it replays, so a commit whose author date is also after the
finding is preferred. Read it together with `resolved` and `last_self_reply`.

`self` is the account running the native readers (GitHub `viewer`, GitLab
`user`) plus every `--self-login`. External integrations classify their own
accounts before supplying feedback; login names do not identify people across
systems.

Usage:
    collect-review-findings.py --transcript-file <session.jsonl> [--since ISO]
        [--scan-since ISO] [--include-mentioned] [--output-format text|json]
    collect-review-findings.py --ref <artifact URL or unresolved short reference> [--ref …]
    collect-review-findings.py --transcript-file <session.jsonl> --pr-list <opened.jsonl>

An outward HTTP write through `curl` (a method of POST, PUT, PATCH or DELETE,
or a body) is never attributed to an artefact: it is listed in
`unresolved_forge_commands` as `curl -X <METHOD> <URL>`, without query string
or userinfo, so a ticket created in a tracker this script does not read shows
as a gap, to be filled with `--feedback-file`.

A PR/MR a script opened inside one call never shows in the transcript. Its
list — one URL, or one JSON object with `url`, per line — goes in with
`--pr-list`; those PRs are read like the session's own, with origin `listed`.

A GraphQL write on a review thread (`resolveReviewThread`,
`addPullRequestReviewThreadReply`) names the thread by node id (`PRRT_…`)
only. One GraphQL query asks GitHub which pull request each thread belongs to;
that PR is read with origin `acted`, and `review_threads` maps each id to it.
A lookup that fails (rate limit, unknown id) leaves the write in
`unresolved_forge_commands`, with the reason in
`review_thread_lookup_failures` and on its `UNRESOLVED` line.

A subagent keeps its own transcript, `<session id>/subagents/agent-*.jsonl`
beside `<session id>.jsonl` (a Workflow's agents in `subagents/workflows/wf_*/`).
When `--transcript-file` is named by its session UUID, every one below that
directory is read with it, and its writes count like the main loop's;
`transcripts` in the output lists the files read, the main transcript first.

`--scan-since` bounds the transcript scan to a window of a long session: an
event with an older timestamp is not read, and a subagent transcript last
written before it is not opened (every event in it is older). Events without a
timestamp are read; a call made before the cutoff whose result arrives after it
counts. The output names what was skipped (`transcripts_before_scan_since`,
`events_before_scan_since`). `--since` is unaffected: it still decides which
comments are listed, never which artefacts are read.

Failure stays distinguishable from silence: an artefact that could not be read
is listed with `fetched: false` and the error, never as an artefact with no
findings. A documentation placeholder (`github.com/OWNER/REPO/...`, GitLab
`group/project` or `group/sub/project`, any case) is neither: it is not read
and not an artefact, only listed in `placeholders_skipped`. Comments from
before `--since` (default: the transcript's first timestamp) are counted, not
listed — on a linked issue they are the request,
not feedback on the work.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import re
import subprocess
import sys
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlparse

HERE = Path(__file__).resolve().parent


def _load_scope():
    spec = importlib.util.spec_from_file_location(
        "derive_session_scope", HERE / "derive-session-scope.py"
    )
    if spec is None or spec.loader is None:
        raise ImportError("cannot load derive-session-scope.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


scope = _load_scope()


def _load_contract():
    spec = importlib.util.spec_from_file_location(
        "feedback_contract", HERE / "feedback-contract.py"
    )
    if spec is None or spec.loader is None:
        raise ImportError("cannot load feedback-contract.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


contract = _load_contract()


def _load_masking():
    spec = importlib.util.spec_from_file_location(
        "mask_secrets", HERE / "mask-secrets.py"
    )
    if spec is None or spec.loader is None:
        raise ImportError("cannot load mask-secrets.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_masking = _load_masking()


def _mask_opt(text: str | None) -> str | None:
    return None if text is None else _masking.mask(text)


class _MaskingParser(argparse.ArgumentParser):
    """argparse quotes a rejected argument in its error; mask it first."""

    def error(self, message: str):  # type: ignore[override]
        super().error(_masking.mask(message))


# collect() masks every string value it returns on the way out, so text that
# came in by a path without masking is covered too: a --feedback-file is used
# as it stands, and any of its fields (state, author, path, references) is free
# text. Keys are not masked: the feedback contract and the forge parsers allow
# only fixed key names.
def _masked_text(value: Any) -> Any:
    if isinstance(value, str):
        return _masking.mask(value)
    if isinstance(value, dict):
        return {k: _masked_text(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_masked_text(v) for v in value]
    return value


# Logins that are bots although GraphQL reports them as users, and GitLab
# service accounts, which carry no bot flag at all: group/project access tokens
# are `group_<id>_bot_<hash>` / `project_<id>_bot_<hash>`.
KNOWN_BOTS = frozenset(
    {
        "coderabbitai",
        "copilot-pull-request-reviewer",
        "copilot",
        "github-advanced-security",
        "github-actions",
        "renovate",
        "dependabot",
        "sonarqubecloud",
        "sonarcloud",
        "codecov",
        "gemini-code-assist",
    }
)
GITLAB_TOKEN_BOT_RE = re.compile(r"(?:group|project)_\d+_bot(?:_|$)")
ISSUE_KEYWORD_RE = re.compile(
    r"\b(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?)\s+#(\d+)\b", re.IGNORECASE
)
# GitHub's own reference syntax: in a conversation on GitHub, `GH-26` links to
# issue or pull request 26 of the same repository, exactly like `#26`
# (docs.github.com, "Autolinked references and URLs"). Branch names are not
# conversation text and GitHub links nothing there, so a `GH-26` branch stays
# an unresolved hint.
GH_AUTOLINK_RE = re.compile(r"(?<![\w/-])GH-(\d+)\b")

Runner = Callable[[list[str]], Any]
GH_GRAPHQL = "gh api graphql"
# A bot's comment on the whole PR/MR — quality gate, coverage, summary. A bot
# *review* is not one: its body can carry findings outside the diff.
REPORT_SOURCES = frozenset({"pr-comment", "mr-comment"})
# A bot review that says it did not review — out of quota, rate limited,
# skipped. It is a status, not a finding.
BOT_REFUSAL_RE = re.compile(
    r"\b(?:unable to review|could not review|reviews? (?:limit|skipped|paused)"
    r"|reached (?:their|your|its|the) (?:review )?(?:quota|rate) limit)\b",
    re.IGNORECASE,
)
# A refusal is a sentence or two; a long review body that mentions a limit in
# passing still carries findings.
REFUSAL_MAX_LENGTH = 600
# A ticket key the PR/MR is *about*: at the start of the title (`NRS-12: …`,
# `[NRS-12] …`) or at the start of a branch path segment (`NRS-12/…`,
# `feature/NRS-12-…`). A key in running text (`PHP-8.4`, `TYPO3-14`) is not.
TITLE_TICKET_RE = re.compile(r"^\[?(?P<key>[A-Z][A-Z0-9]{1,9}-\d+)\]?(?=[:\s]|$)")
# GitLab marks a draft in the title itself (`Draft: `, formerly `WIP: `).
DRAFT_PREFIX_RE = re.compile(r"^(?:\[?(?:draft|wip)\]?:?\s*)+", re.IGNORECASE)
BRANCH_TICKET_RE = re.compile(r"(?:^|/)(?P<key>[A-Z][A-Z0-9]{1,9}-\d+)(?=[-_/]|$)")


# --------------------------------------------------------------------------
# time


def parse_time(value: str | None) -> datetime | None:
    """ISO 8601, including offsets such as `+0000` without a colon."""
    if not value:
        return None
    text = value.strip().replace("Z", "+00:00")
    text = re.sub(r"([+-]\d{2})(\d{2})$", r"\1:\2", text)
    try:
        stamp = datetime.fromisoformat(text)
    except ValueError:
        return None
    return stamp if stamp.tzinfo else stamp.replace(tzinfo=UTC)


def transcript_start(transcript: Path) -> datetime | None:
    for event in scope.iter_events(transcript):
        stamp = parse_time(event.get("timestamp"))
        if stamp:
            return stamp
    return None


# --------------------------------------------------------------------------
# classification (pure)


def _named_bot(login: str) -> bool:
    """A service account named as one: `bot`, `ci-bot`, `release_bot`, `x.bot`."""
    head, sep, tail = login.lower().rpartition("bot")
    return sep == "bot" and not tail and (not head or head[-1] in "-_.")


def author_class(login: str | None, typename: str | None, self_logins: set[str]) -> str:
    if not login:
        return "human"  # a deleted account ("ghost") is somebody, not a bot
    bare = login.removesuffix("[bot]").lower()
    # Logins are case-insensitive on GitHub and GitLab.
    if bare in {s.lower() for s in self_logins if s}:
        return "self"
    if typename == "Bot" or login.endswith("[bot]") or bare in KNOWN_BOTS:
        return "bot"
    if GITLAB_TOKEN_BOT_RE.match(login) or _named_bot(login):
        return "bot"
    return "human"


def first_commit_after(
    commits: list[dict[str, Any]], moment: datetime | None
) -> str | None:
    """SHA of the earliest commit made after `moment`, or None.

    A rebase gives every replayed commit a new committer date, so on a rebased
    branch the first commit qualifies even when it was written before the
    finding. A commit whose author date is also after `moment` is preferred;
    without one, the committer date alone decides.
    """
    if moment is None:
        return None
    later = [c for c in commits if c["date"] and c["date"] > moment]
    written = [c for c in later if c.get("authored") and c["authored"] > moment]
    if written:
        return min(written, key=lambda c: (c["date"], c["authored"]))["sha"]
    return min(later, key=lambda c: c["date"])["sha"] if later else None


def finding(
    artefact_url: str,
    source: str,
    login: str | None,
    klass: str,
    created: str | None,
    body: str,
    url: str | None = None,
    **extra: Any,
) -> dict[str, Any]:
    return {
        "artefact": artefact_url,
        "source": source,
        # A bot's comment on the whole PR/MR — a quality gate, a coverage
        # delta, a summary. Kept, because a failed gate is feedback, but
        # rendered apart so the threads are read first.
        "report": klass == "bot"
        and (
            source in REPORT_SOURCES
            or (
                source == "review"
                and len(body or "") < REFUSAL_MAX_LENGTH
                and bool(BOT_REFUSAL_RE.search(body or ""))
            )
        ),
        "author": login or "ghost",
        "author_class": klass,
        "created_at": created,
        "url": url,
        "body": _masking.mask(body or ""),
        **extra,
    }


def _split_by_since(items: list[dict[str, Any]], since: datetime | None):
    """Keep what happened at or after `since`. A thread counts by its latest
    entry, so one opened in the session and answered later stays listed."""
    if since is None:
        return items, 0

    def latest(item: dict[str, Any]) -> datetime:
        stamps = [parse_time(item["created_at"]), parse_time(item.get("last_activity"))]
        return max((t for t in stamps if t), default=since)

    kept = [i for i in items if latest(i) >= since]
    return kept, len(items) - len(kept)


def tickets_named(title: str, branch: str) -> list[str]:
    found = {m["key"] for m in BRANCH_TICKET_RE.finditer(branch or "")}
    title_match = TITLE_TICKET_RE.match(DRAFT_PREFIX_RE.sub("", title or ""))
    if title_match:
        found.add(title_match["key"])
    return sorted(
        k for k in found if k.split("-", 1)[0] not in scope.NOT_A_TICKET_PREFIX
    )


# --------------------------------------------------------------------------
# GitHub


GH_PR_QUERY = """
query($owner: String!, $name: String!, $number: Int!) {
  viewer { login }
  repository(owner: $owner, name: $name) {
    pullRequest(number: $number) {
      url title body headRefName state createdAt
      author { login __typename }
      closingIssuesReferences(first: 50) { totalCount nodes { url } }
      reviewThreads(first: 100) {
        totalCount pageInfo { hasNextPage }
        nodes {
          isResolved isOutdated path line
          comments(first: 100) {
            totalCount
            nodes { author { login __typename } body createdAt url }
          }
        }
      }
      reviews(first: 100) {
        totalCount pageInfo { hasNextPage }
        nodes { state body submittedAt url author { login __typename } }
      }
      comments(first: 100) {
        totalCount pageInfo { hasNextPage }
        nodes { author { login __typename } body createdAt url }
      }
      commits(last: 100) {
        totalCount
        nodes { commit { oid committedDate authoredDate messageHeadline } }
      }
      timelineItems(itemTypes: [REVIEW_DISMISSED_EVENT], first: 100) {
        filteredCount pageInfo { hasNextPage }
        nodes { ... on ReviewDismissedEvent { previousReviewState review { url } } }
      }
    }
  }
}
"""

GH_ISSUE_QUERY = """
query($owner: String!, $name: String!, $number: Int!) {
  viewer { login }
  repository(owner: $owner, name: $name) {
    issue(number: $number) {
      url title state createdAt
      author { login __typename }
      comments(first: 100) {
        totalCount pageInfo { hasNextPage }
        nodes { author { login __typename } body createdAt url }
      }
    }
  }
}
"""


def fetch_github(item: dict[str, Any], run: Runner) -> dict[str, Any]:
    owner, name = item["project"].split("/", 1)
    query = GH_PR_QUERY if item["kind"] == "pull" else GH_ISSUE_QUERY
    return run(
        [
            "gh",
            "api",
            "graphql",
            "-f",
            f"query={query}",
            # -f: a string as is. -F would turn a repository named `2048`
            # into a number and fail the String! variable.
            "-f",
            f"owner={owner}",
            "-f",
            f"name={name}",
            "-F",
            f"number={item['number']}",
        ]
    )


def _gh_truncated(node: dict[str, Any], *connections: str) -> list[str]:
    """Connections that held more than one page — named, never silently cut."""
    cut = []
    for conn in connections:
        data = node.get(conn) or {}
        # With `itemTypes`, totalCount counts the whole timeline; filteredCount
        # is the number of items of the asked-for types.
        count = data.get("filteredCount", data.get("totalCount", 0))
        if (data.get("pageInfo") or {}).get("hasNextPage") or (
            count > len(data.get("nodes") or [])
        ):
            cut.append(conn)
    threads = (node.get("reviewThreads") or {}).get("nodes") or []
    if any(_gh_truncated(t, "comments") for t in threads):
        cut.append("reviewThreads.comments")
    return cut


def _nodes(node: dict[str, Any], connection: str) -> list[dict[str, Any]]:
    return (node.get(connection) or {}).get("nodes") or []


def _gh_class(node: dict[str, Any], self_logins: set[str]) -> tuple[str | None, str]:
    """(login, author class) of a GraphQL comment, review or thread entry."""
    author = node.get("author") or {}
    login = author.get("login")
    return login, author_class(login, author.get("__typename"), self_logins)


class _Collected:
    """Findings of one artefact, plus the count of the agent's own entries."""

    def __init__(self) -> None:
        self.findings: list[dict[str, Any]] = []
        self.self_count = 0


def _thread(url, entries, meta, commits, out: _Collected, sources) -> None:
    """One review thread: the opening comment and every answer by somebody else.

    `entries` are (login, class, created, body, url) tuples in order; `sources`
    is (opening source, reply source); `meta` carries path, line, resolved. An answer
    by a human inside a bot's thread — "please do fix this" under a "won't fix"
    — is its own finding, because it can overturn the thread.
    """
    (login, klass, created, body, link), replies = entries[0], entries[1:]
    # The bot that opened the thread confirming a fix ("confirmed, resolved")
    # is not feedback; a reply by anybody else is.
    others = [
        r for r in replies if r[1] != "self" and not (r[1] == "bot" and r[0] == login)
    ]
    own = [r for r in replies if r[1] == "self"]
    if klass == "self" and not others:
        out.self_count += 1 + len(own)  # the agent talking to itself
        return
    last = max((t for e in entries if (t := parse_time(e[2]))), default=None)
    common = {
        **meta,
        "replies": len(replies),
        "last_self_reply": _masking.mask(own[-1][3]) if own else None,
        "last_activity": last.isoformat() if last else None,
    }
    if klass == "self":
        out.self_count += 1
    else:
        out.findings.append(
            finding(
                url,
                sources[0],
                login,
                klass,
                created,
                body,
                link,
                **common,
                commit_after=first_commit_after(commits, parse_time(created)),
            )
        )
    out.self_count += len(own)
    for r_login, r_class, r_created, r_body, r_link in others:
        out.findings.append(
            finding(
                url,
                sources[1],
                r_login,
                r_class,
                r_created,
                r_body,
                r_link,
                thread=link,
                path=meta.get("path"),
                line=meta.get("line"),
                resolved=meta.get("resolved"),
                commit_after=first_commit_after(commits, parse_time(r_created)),
            )
        )


def _gh_threads(pr, url, commits, self_logins, out: _Collected) -> None:
    for thread in _nodes(pr, "reviewThreads"):
        comments = _nodes(thread, "comments")
        if not comments:
            continue
        entries = [
            (
                *_gh_class(c, self_logins),
                c.get("createdAt"),
                c.get("body", ""),
                c.get("url"),
            )
            for c in comments
        ]
        meta = {
            "path": thread.get("path"),
            "line": thread.get("line"),
            "resolved": thread.get("isResolved"),
            "outdated": thread.get("isOutdated"),
        }
        _thread(url, entries, meta, commits, out, ("review-thread", "review-reply"))


def _gh_reviews(pr, url, commits, self_logins, out: _Collected) -> None:
    # A review GitHub dismissed on a push keeps no trace of what it was; the
    # timeline's dismissal event does.
    was = {
        (n.get("review") or {}).get("url"): n.get("previousReviewState")
        for n in _nodes(pr, "timelineItems")
    }
    for review in _nodes(pr, "reviews"):
        login, klass = _gh_class(review, self_logins)
        state = review.get("state")
        # An empty COMMENTED review is the envelope of inline threads, which
        # are listed on their own. A verdict without text still counts.
        if state == "COMMENTED" and not (review.get("body") or "").strip():
            continue
        if klass == "self":
            out.self_count += 1
            continue
        # A bot approval is never a finding, whatever its text (auto-approve
        # workflows write one), nor is one GitHub dismissed on a later push. A
        # dismissed bot review is otherwise dropped only when it is empty: one
        # with a body can be the blocking finding somebody dismissed.
        empty = not (review.get("body") or "").strip()
        approval = state == "APPROVED" or was.get(review.get("url")) == "APPROVED"
        if klass == "bot" and (approval or (state == "DISMISSED" and empty)):
            continue
        stamp = review.get("submittedAt")
        out.findings.append(
            finding(
                url,
                "review",
                login,
                klass,
                stamp,
                review.get("body", ""),
                review.get("url"),
                state=state,
                commit_after=first_commit_after(commits, parse_time(stamp)),
            )
        )


def _gh_comments(node, url, source, commits, self_logins, out: _Collected) -> None:
    for comment in _nodes(node, "comments"):
        login, klass = _gh_class(comment, self_logins)
        if klass == "self":
            out.self_count += 1
            continue
        stamp = comment.get("createdAt")
        extra = (
            {"commit_after": first_commit_after(commits, parse_time(stamp))}
            if commits is not None
            else {}
        )
        out.findings.append(
            finding(
                url,
                source,
                login,
                klass,
                stamp,
                comment.get("body", ""),
                comment.get("url"),
                **extra,
            )
        )


def _gh_node(raw: dict[str, Any], kind: str, self_logins: set[str]):
    """The PR or issue node and the self set including the GraphQL viewer."""
    data = raw.get("data") or {}
    node = (data.get("repository") or {}).get(kind)
    if not node:
        raise LookupError(_graphql_error(raw) or f"{kind} not found")
    return node, self_logins | {(data.get("viewer") or {}).get("login", "")}


def parse_github_pr(raw: dict[str, Any], self_logins: set[str]) -> dict[str, Any]:
    pr, self_logins = _gh_node(raw, "pullRequest", self_logins)
    url = pr["url"]
    commits = [
        {
            "sha": n["commit"]["oid"],
            "date": parse_time(n["commit"]["committedDate"]),
            "authored": parse_time(n["commit"].get("authoredDate")),
            "subject": n["commit"]["messageHeadline"],
        }
        for n in _nodes(pr, "commits")
    ]
    out = _Collected()
    _gh_threads(pr, url, commits, self_logins, out)
    _gh_reviews(pr, url, commits, self_logins, out)
    _gh_comments(pr, url, "pr-comment", commits, self_logins, out)
    linked = [n["url"] for n in _nodes(pr, "closingIssuesReferences")]
    linked += _issue_urls_in(pr.get("body") or "", url)
    linked += _gh_autolinks(pr.get("title") or "", url)
    # A `GH-N` the PR's own text links natively is not also an open hint.
    text = f"{pr.get('title') or ''}\n{pr.get('body') or ''}"
    native = {f"GH-{n}" for n in GH_AUTOLINK_RE.findall(text)}
    return {
        "url": url,
        "title": _mask_opt(pr.get("title")),
        "branch": pr.get("headRefName"),
        "state": pr.get("state"),
        "commits": len(commits),
        "findings": out.findings,
        "self_comments": out.self_count,
        "linked": sorted(set(linked)),
        "tickets": [
            k
            for k in tickets_named(pr.get("title", ""), pr.get("headRefName", ""))
            if k not in native
        ],
        "truncated": _gh_truncated(
            pr,
            "reviewThreads",
            "reviews",
            "comments",
            "commits",
            "closingIssuesReferences",
            "timelineItems",
        ),
    }


def parse_github_issue(raw: dict[str, Any], self_logins: set[str]) -> dict[str, Any]:
    issue, self_logins = _gh_node(raw, "issue", self_logins)
    out = _Collected()
    _gh_comments(issue, issue["url"], "issue-comment", None, self_logins, out)
    return {
        "url": issue["url"],
        "title": _mask_opt(issue.get("title")),
        "state": issue.get("state"),
        "findings": out.findings,
        "self_comments": out.self_count,
        "linked": [],
        "tickets": tickets_named(issue.get("title", ""), ""),
        "truncated": _gh_truncated(issue, "comments"),
    }


def _graphql_error(raw: dict[str, Any]) -> str:
    errors = raw.get("errors") or []
    return "; ".join(e.get("message", "") for e in errors if isinstance(e, dict))


def _issue_urls_in(text: str, own_url: str) -> list[str]:
    """Issue URLs in a PR/MR description, plus `Closes #N` and `GH-N` in the
    same GitHub repository."""
    urls = [a["url"] for a in scope.artefacts_in_text(text) if a["kind"] == "issue"]
    # Compared by host, never by substring: `github.com` can stand anywhere in
    # a URL that points somewhere else.
    if urlparse(own_url).hostname == scope.GITHUB_HOST:
        base = own_url.rsplit("/", 2)[0]
        urls += [f"{base}/issues/{n}" for n in ISSUE_KEYWORD_RE.findall(text)]
        urls += _gh_autolinks(text, own_url)
    return [u for u in urls if u != own_url]


def _gh_autolinks(text: str, own_url: str) -> list[str]:
    """`GH-N` in GitHub conversation text, as issue URLs of the same repository.
    The PR's own number is not a link to follow."""
    base, _, own = own_url.rsplit("/", 2)
    return [f"{base}/issues/{n}" for n in GH_AUTOLINK_RE.findall(text) if n != own]


# --------------------------------------------------------------------------
# GitLab


def fetch_gitlab(item: dict[str, Any], run: Runner) -> dict[str, Any]:
    enc = quote(item["project"], safe="")
    kind = "merge_requests" if item["kind"] == "merge_request" else "issues"
    base = f"projects/{enc}/{kind}/{item['number']}"
    host = ["--hostname", item["host"]]
    raw: dict[str, Any] = {
        "self": run(["glab", "api", "user", *host]),
        "item": run(["glab", "api", base, *host]),
        "notes": run(
            ["glab", "api", "--paginate", f"{base}/discussions?per_page=100", *host]
        ),
    }
    if kind == "merge_requests":
        raw["commits"] = run(
            ["glab", "api", "--paginate", f"{base}/commits?per_page=100", *host]
        )
        raw["closes"] = run(
            ["glab", "api", "--paginate", f"{base}/closes_issues?per_page=100", *host]
        )
    return raw


def _gitlab_source(is_mr: bool, threaded: bool) -> str:
    if not is_mr:
        return "issue-comment"
    return "review-thread" if threaded else "mr-comment"


def _gitlab_discussion(discussion, url, is_mr, commits, self_logins, out: _Collected):
    notes = [n for n in discussion.get("notes") or [] if not n.get("system")]
    if not notes:
        return
    head = notes[0]
    entries = [
        (
            (n.get("author") or {}).get("username"),
            author_class((n.get("author") or {}).get("username"), None, self_logins),
            n.get("created_at"),
            n.get("body", ""),
            f"{url}#note_{n['id']}" if n.get("id") else None,
        )
        for n in notes
    ]
    threaded = bool(head.get("resolvable"))
    position = head.get("position") or {}
    meta = {
        "path": position.get("new_path"),
        "line": position.get("new_line"),
        "resolved": head.get("resolved") if threaded else None,
    }
    reply = "review-reply" if threaded else _gitlab_source(is_mr, False)
    _thread(url, entries, meta, commits, out, (_gitlab_source(is_mr, threaded), reply))


def parse_gitlab(raw: dict[str, Any], self_logins: set[str]) -> dict[str, Any]:
    item = raw["item"]
    self_logins = self_logins | {(raw.get("self") or {}).get("username", "")}
    url = item["web_url"]
    is_mr = "/-/merge_requests/" in url
    commits = [
        {
            "sha": c["id"],
            "date": parse_time(c.get("committed_date") or c.get("created_at")),
            "authored": parse_time(c.get("authored_date")),
            "subject": c.get("title"),
        }
        for c in _flatten(raw.get("commits") or [])
    ]
    out = _Collected()
    for discussion in _flatten(raw.get("notes") or []):
        _gitlab_discussion(discussion, url, is_mr, commits, self_logins, out)
    linked = [
        i["web_url"] for i in _flatten(raw.get("closes") or []) if i.get("web_url")
    ]
    linked += _issue_urls_in(item.get("description") or "", url)
    branch = item.get("source_branch") or ""
    return {
        "url": url,
        "title": _mask_opt(item.get("title")),
        "branch": branch or None,
        "state": item.get("state"),
        "commits": len(commits) if is_mr else None,
        "findings": out.findings,
        "self_comments": out.self_count,
        "linked": sorted(set(linked)),
        "tickets": tickets_named(item.get("title", ""), branch),
        "truncated": [],  # --paginate reads every page
    }


def _flatten(value: Any) -> list[dict[str, Any]]:
    """`glab api --paginate` concatenates one JSON array per page."""
    if isinstance(value, list) and value and isinstance(value[0], list):
        return [x for page in value for x in page]
    return value if isinstance(value, list) else []


# --------------------------------------------------------------------------
# orchestration


# glab reads its token from these variables for every host a call names
# (its config lookup consults the environment before the host's own entry),
# so they are passed only on calls to the host they were configured for.
GLAB_TOKEN_VARS = ("GITLAB_TOKEN", "GITLAB_ACCESS_TOKEN", "OAUTH_TOKEN")


# glab reads its default host from the first of these that is set.
GLAB_HOST_VARS = ("GITLAB_HOST", "GITLAB_URI", "GL_HOST")


def _bare_host(value: str | None) -> str:
    rest = (value or "").removeprefix("https://").removeprefix("http://")
    return rest.split("/", 1)[0]


def _token_host(environ: dict[str, str]) -> str:
    """The host the token variables belong to: glab's default host."""
    return next((_bare_host(environ[v]) for v in GLAB_HOST_VARS if environ.get(v)), "")


def glab_env(command: list[str], environ: dict[str, str]) -> dict[str, str]:
    """The environment for `command`: a glab call keeps the token variables
    only when its `--hostname` is the host `GITLAB_HOST` (or `GITLAB_URI`,
    `GL_HOST`) names, and
    `CI_JOB_TOKEN` only when it is `CI_SERVER_FQDN`."""
    env = dict(environ)
    if not command or command[0] != "glab":
        return env
    host = None
    if "--hostname" in command[:-1]:
        host = command[command.index("--hostname") + 1]
    if not host or host != _token_host(environ):
        for name in GLAB_TOKEN_VARS:
            env.pop(name, None)
    if not host or host != _bare_host(environ.get("CI_SERVER_FQDN")):
        env.pop("CI_JOB_TOKEN", None)
    return env


def default_runner(command: list[str]) -> Any:
    """Run a CLI that prints JSON. Raises RuntimeError on any failure."""
    try:
        out = subprocess.run(
            command,
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
            env=glab_env(command, dict(os.environ)),
        )
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(f"{command[0]} timed out after {exc.timeout}s") from exc
    if out.returncode != 0:
        message = (out.stderr or out.stdout).strip().splitlines()
        raise RuntimeError(message[-1] if message else f"exit {out.returncode}")
    return _decode_stream(out.stdout)


def _decode_stream(text: str) -> Any:
    """One JSON value, or several back to back (`--paginate`) as a list of pages.

    Empty output is an error, never an empty result: a CLI that printed
    nothing has not said "no comments"."""
    decoder = json.JSONDecoder()
    values, index = [], 0
    text = text.strip()
    if not text:
        raise RuntimeError("empty output")
    while index < len(text):
        value, end = decoder.raw_decode(text, index)
        values.append(value)
        index = end
        while index < len(text) and text[index].isspace():
            index += 1
    return values[0] if len(values) == 1 else values


def ticket_item(key: str, origin: str, context: str = "explicit") -> dict[str, Any]:
    """An opaque candidate, not an identity or a choice of tracker."""
    return {
        "forge": "unresolved",
        "kind": "reference",
        "key": key,
        "url": key,
        "origin": origin,
        "context": context,
    }


NATIVE_TAB_RE = re.compile(
    r"(?P<artifact>https://[^/]+/.+/(?:pull|issues|merge_requests|work_items)/\d+)"
    r"(?:/[\w.-]+)+/?"
)


def parse_ref(ref: str) -> dict[str, Any] | None:
    if not isinstance(ref, str) or not ref or any(c.isspace() for c in ref):
        return None
    if "://" not in ref:
        return ticket_item(ref, "named")
    try:
        url = contract.canonical_url(ref)
    except ValueError:
        return None
    # The complete URL must match, not a GitHub URL embedded in another URL.
    path_url = urlparse(url)._replace(query="", fragment="").geturl()
    # A tab of the same artifact (`/pull/1/files`, `/-/merge_requests/1/diffs`)
    # names that artifact; without this it was classed external, never read,
    # and let a feedback file stand in for the PR's own review threads.
    tab = NATIVE_TAB_RE.fullmatch(path_url)
    for candidate in ([tab.group("artifact")] if tab else []) + [path_url]:
        if scope.GITHUB_URL_RE.fullmatch(candidate) or scope.GITLAB_URL_RE.fullmatch(
            candidate
        ):
            native_url = candidate if candidate != path_url else url
            return dict(
                scope.artefacts_in_text(candidate)[0], origin="named", url=native_url
            )
    return {"forge": "external", "kind": "ticket", "url": url, "origin": "named"}


def _require_dict(value: Any, what: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise TypeError(f"{what}: expected a JSON object, got {type(value).__name__}")
    return value


def _read_github(item, run, self_logins) -> dict[str, Any]:
    if item["kind"] == "pull":
        raw = _require_dict(fetch_github(item, run), GH_GRAPHQL)
        return parse_github_pr(raw, self_logins)
    try:
        raw = _require_dict(fetch_github(item, run), GH_GRAPHQL)
        return parse_github_issue(raw, self_logins)
    except (LookupError, RuntimeError) as exc:
        # `gh api …/issues/N` and the MCP `issue_number` also address pull
        # requests; gh then fails with "Could not resolve to an Issue".
        if "could not resolve to an issue" not in str(exc).lower():
            raise
    raw = _require_dict(fetch_github(dict(item, kind="pull"), run), GH_GRAPHQL)
    return parse_github_pr(raw, self_logins)


def _read_gitlab(item, run, self_logins, gitlab_hosts) -> dict[str, Any]:
    # glab sends GITLAB_TOKEN to whatever --hostname names, so a link to a
    # foreign host in a PR description must not be followed.
    if item["host"] not in gitlab_hosts:
        raise RuntimeError(
            f"host {item['host']} not allowed — pass --gitlab-host {item['host']}"
        )
    raw = fetch_gitlab(item, run)
    _require_dict(raw["item"], "glab api")
    return parse_gitlab(raw, self_logins)


def read_one(item, run, self_logins, gitlab_hosts=()) -> dict:
    """Read through an explicitly selected native integration; no fallback."""
    if item["forge"] == "github":
        return _read_github(item, run, self_logins)
    if item["forge"] == "gitlab":
        return _read_gitlab(item, run, self_logins, gitlab_hosts)
    raise ValueError(f"no native reader for provider {item['forge']!r}")


def native_urls_supplied(external: dict[str, dict]) -> list[str]:
    """Supplied artifacts that a built-in reader owns.

    A GitHub or GitLab artifact is always read natively. Accepting a supplied
    record for one would replace the forge's own review threads with whatever
    the file says, and spellings that differ only in case or query would read
    the same artifact twice."""
    return sorted(
        url
        for url in external["artefacts"]
        if parse_ref(url)["forge"] in {"github", "gitlab"}  # ty: ignore[not-subscriptable]  # the contract canonicalized url, so parse_ref returns a dict
    )


def load_feedback(paths: list[Path]) -> dict[str, dict]:
    """Validate every feedback file before anything is read.
    Raises ValueError on invalid input or a supplied native artifact."""
    external = contract.load_files(paths)
    native = native_urls_supplied(external)
    if native:
        raise ValueError(
            "GitHub/GitLab artifacts are read by the built-in readers and"
            " cannot be supplied in --feedback-file: " + ", ".join(native)
        )
    return external


def _listed_item(line: str, gitlab_hosts: tuple[str, ...], where: str) -> dict:
    """One line of a --pr-list file: a bare URL, or a JSON object with `url`."""
    url: Any = line
    if line.startswith("{"):
        try:
            url = json.loads(line).get("url")
        except ValueError as exc:
            raise ValueError(f"{where}: not a JSON object: {exc}") from exc
    item = parse_ref(url) if isinstance(url, str) else None
    if item is None or item["kind"] not in {"pull", "merge_request"}:
        raise ValueError(
            f"{where}: not a GitHub pull request or GitLab merge request URL:"
            f" {oneline(str(url))}"
        )
    if item["forge"] == "gitlab" and item["host"] not in gitlab_hosts:
        raise ValueError(
            f"{where}: host {item['host']} not allowed — pass --gitlab-host {item['host']}"
        )
    # The canonical URL, so a listed PR and the same PR from the transcript
    # are one artefact.
    return dict(scope.artefacts_in_text(item["url"])[0], origin="listed")


def load_pr_list(paths: list[Path], gitlab_hosts: tuple[str, ...]) -> list[dict]:
    """PRs and MRs a script opened, from the list it wrote (a fleet driver's
    `opened.jsonl`). Every line is validated before anything is read.
    Raises ValueError on an unreadable file, a bad line or a disallowed host."""
    items: list[dict[str, Any]] = []
    for path in paths:
        # `.resolve()` before opening, as derive-session-scope.py does: the path
        # is a CLI argument an agent composed, and canonicalising it collapses
        # any `..` segment rather than following it. The file stays unbounded —
        # a driver writes its list wherever its workdir is.
        try:
            lines = path.resolve().read_text(encoding="utf-8").splitlines()
        except (OSError, UnicodeDecodeError) as exc:
            raise ValueError(f"{path}: {exc}") from exc
        for number, line in enumerate(lines, 1):
            if line.strip():
                items.append(
                    _listed_item(line.strip(), gitlab_hosts, f"{path}:{number}")
                )
    return items


def links_of(parsed: dict[str, Any]) -> list[dict[str, Any]]:
    """Follow native links; preserve short references with their source context."""
    found = [
        dict(linked, origin="linked")
        for url in parsed["linked"]
        for linked in scope.artefacts_in_text(url)
    ]
    return found + [
        ticket_item(key, "linked", parsed["url"]) for key in parsed["tickets"]
    ]


def _resolved(item: dict[str, Any], references: dict) -> dict[str, Any]:
    """An unresolved hint bound by (ref, context) in supplied evidence."""
    if item["forge"] != "unresolved":
        return item
    bound = references.get((item["key"], item["context"]))
    return dict(parse_ref(bound), origin=item["origin"]) if bound else item  # ty: ignore[no-matching-overload]  # bound is a canonical URL from the contract, never None


def _unread(record: dict[str, Any], status: str, error: str) -> dict[str, Any]:
    return {
        **record,
        "fetched": False,
        "status": status,
        "error": _masking.mask(error),
    }


def _read_item(item, record, supplied, run, self_logins, gitlab_hosts):
    """(parsed, None) for a read artifact, (None, entry) for one not read.

    Supplied evidence is used as it stands; only GitHub and GitLab have a
    reader, and every other provider is unsupported rather than guessed."""
    if item["forge"] == "unresolved":
        return None, {
            **record,
            "context": item["context"],
            "fetched": False,
            "status": "unresolved",
            "reason": "short reference has no evidenced tracker, instance and artifact identity",
        }
    if item["url"] in supplied:
        parsed = dict(supplied[item["url"]])
        record["evidence"] = "provided"
        if parsed["status"] != "fetched":
            return None, _unread(record, parsed["status"], parsed["error"])
        return parsed, None
    if item["forge"] not in {"github", "gitlab"}:
        return None, _unread(
            record,
            "unsupported",
            "use the owning integration and supply --feedback-file; no fallback reader",
        )
    try:
        return read_one(item, run, self_logins, gitlab_hosts), None
    except Exception as exc:  # noqa: BLE001 - one artifact never ends the run
        return None, _unread(record, "read_failed", f"{type(exc).__name__}: {exc}")


def _follows_links(item: dict[str, Any], record: dict[str, Any]) -> bool:
    """One hop only, and never from supplied evidence."""
    return item.get("origin") != "linked" and record.get("evidence") != "provided"


def _read_whole(artefact: dict[str, Any]) -> bool:
    return artefact["fetched"] and not artefact.get("truncated")


def _new_identity(seen, item: dict[str, Any], parsed: dict[str, Any]) -> bool:
    """Native APIs may reveal that an issue URL actually names a PR."""
    return parsed["url"] == item["url"] or _first_visit(seen, (parsed["url"], ""))


# Documentation placeholders: example URLs a skill or README quotes, such as
# `https://github.com/OWNER/REPO/pull/431`. derive-session-scope keeps them as
# `mentioned`; reading one can only fail and mark a clean run incomplete. The
# whole project path is compared, case-insensitively, per forge.
PLACEHOLDER_PROJECTS = {
    "github": frozenset({"owner/repo"}),
    "gitlab": frozenset({"group/project", "group/sub/project"}),
}


def is_placeholder(item: dict[str, Any]) -> bool:
    project = str(item.get("project") or "").casefold()
    return project in PLACEHOLDER_PROJECTS.get(item.get("forge"), frozenset())


def _first_visit(seen: set[tuple[str, str]], key: tuple[str, str]) -> bool:
    if key in seen:
        return False
    seen.add(key)
    return True


def collect(
    items: list[dict[str, Any]],
    since: datetime | None,
    run: Runner = default_runner,
    self_logins: set[str] | frozenset[str] = frozenset(),
    gitlab_hosts: tuple[str, ...] = (),
    external: dict[str, dict] | None = None,
) -> dict[str, Any]:
    """Collect native or supplied evidence without guessing a tracker."""
    self_logins = set(self_logins)
    external = external or {"artefacts": {}, "references": {}}
    supplied = external["artefacts"]
    queue = list(items)
    # Passing a feedback file explicitly adds its evidence to this run. It
    # never causes link-following or a network call; native URLs are refused
    # by native_urls_supplied() before collection starts.
    queue += [dict(parse_ref(url), origin="provided") for url in supplied]  # ty: ignore[no-matching-overload]  # the contract canonicalized url, so parse_ref returns a dict
    seen: set[tuple[str, str]] = set()
    artefacts: list[dict[str, Any]] = []
    findings: list[dict[str, Any]] = []
    earlier = 0
    placeholders: list[str] = []

    while queue:
        item = _resolved(queue.pop(0), external["references"])
        if not _first_visit(seen, (item["url"], item.get("context", ""))):
            continue
        if is_placeholder(item):
            # Never read, never an artefact: not a failure, not a finding.
            placeholders.append(item["url"])
            continue
        record = {k: item.get(k) for k in ("url", "forge", "kind", "origin")}
        parsed, unread = _read_item(
            item, record, supplied, run, self_logins, gitlab_hosts
        )
        if unread:
            artefacts.append(unread)
            continue
        if not _new_identity(seen, item, parsed):
            continue
        kept, skipped = _split_by_since(parsed.pop("findings"), since)
        earlier += skipped
        findings += kept
        artefacts.append(
            {
                **record,
                **parsed,
                "fetched": True,
                "status": "fetched",
                "findings": len(kept),
                "before_since": skipped,
            }
        )
        if _follows_links(item, record):
            queue += links_of(parsed)

    return {
        "since": since.isoformat() if since else None,
        "artefacts": _masked_text(artefacts),
        "findings": _masked_text(findings),
        "findings_before_since": earlier,
        "placeholders_skipped": placeholders,
        "complete": all(_read_whole(a) for a in artefacts),
    }


# A review thread's node id names its pull request only on the forge. One
# query asks for every id at once; `-f` passes each as a variable, never as
# text inside the query.
GH_THREAD_FRAGMENT = (
    "... on PullRequestReviewThread"
    " { pullRequest { number url repository { nameWithOwner } } }"
)
RATE_LIMIT_RE = re.compile(r"rate limit", re.IGNORECASE)


def _thread_query(ids: list[str]) -> list[str]:
    variables = ", ".join(f"$i{n}: ID!" for n in range(len(ids)))
    fields = " ".join(
        f"t{n}: node(id: $i{n}) {{ {GH_THREAD_FRAGMENT} }}" for n in range(len(ids))
    )
    command = ["gh", "api", "graphql", "-f", f"query=query({variables}) {{ {fields} }}"]
    for n, node_id in enumerate(ids):
        command += ["-f", f"i{n}={node_id}"]
    return command


def _thread_answers(ids: list[str], run: Runner) -> dict[str, str | dict]:
    """Each id's pull request URL from one query, or why it is not known."""
    raw = _require_dict(run(_thread_query(ids)), GH_GRAPHQL)
    data = raw.get("data")
    if not isinstance(data, dict):
        data = {}
    found: dict[str, str | dict] = {}
    for n, node_id in enumerate(ids):
        node = data.get(f"t{n}")
        pr = node.get("pullRequest") if isinstance(node, dict) else None
        url = pr.get("url") if isinstance(pr, dict) else None
        refs = scope.artefacts_in_text(url) if isinstance(url, str) else []
        found[node_id] = (
            refs[0]
            if refs
            else _graphql_error(raw) or "not a pull request review thread"
        )
    return found


def lookup_review_threads(ids: list[str], run: Runner) -> dict[str, str | dict]:
    """The pull request (an artefact) of each review-thread node id, or the
    reason it is not known (a string). A failed batch is asked again id by id,
    so one id the forge does not know fails alone — unless the forge said
    rate limit, where every further call fails the same way."""
    if not ids:
        return {}
    try:
        return _thread_answers(ids, run)
    except Exception as exc:  # noqa: BLE001 - a lookup failure is a reason, not a crash
        if len(ids) == 1 or RATE_LIMIT_RE.search(str(exc)):
            return {i: f"{type(exc).__name__}: {exc}" for i in ids}
    answers: dict[str, str | dict] = {}
    for node_id in ids:
        answers.update(lookup_review_threads([node_id], run))
    return answers


def resolve_review_thread_writes(
    writes: list[dict[str, Any]], unresolved: list[str], run: Runner
) -> tuple[list[dict[str, Any]], list[str], list[dict[str, Any]], dict[str, str]]:
    """Turn GraphQL review-thread writes into the pull requests they wrote to.

    Returns the PRs as artefacts with origin `acted`, the unresolved commands
    that remain, one entry per write whose lookup failed (with the reason),
    and every id that resolved with its PR URL. A write stays unresolved
    unless every thread it named resolved and nothing else in the call was
    unresolved; its PR is read either way."""
    ids = list(dict.fromkeys(i for w in writes for i in w["thread_ids"]))
    answers = lookup_review_threads(ids, run)
    resolved = {i: a for i, a in answers.items() if isinstance(a, dict)}
    items = list(
        {a["url"]: dict(a, origin="acted") for a in resolved.values()}.values()
    )
    remaining, failures = list(unresolved), []
    for write in writes:
        reasons = {
            i: answers[i]
            for i in write["thread_ids"]
            if not isinstance(answers[i], dict)
        }
        if reasons:
            failures.append(
                {
                    "command": write["command"],
                    "thread_ids": write["thread_ids"],
                    "reason": "; ".join(f"{i}: {r}" for i, r in reasons.items()),
                }
            )
        elif write.get("only_review_threads") and write["command"] in remaining:
            remaining.remove(write["command"])
    return items, remaining, failures, {i: a["url"] for i, a in resolved.items()}


def items_from_scope(
    data: dict[str, Any], include_mentioned: bool
) -> list[dict[str, Any]]:
    items = [
        a for a in data["artefacts"] if include_mentioned or a["origin"] != "mentioned"
    ]
    if "reference_candidates" in data:
        items += [
            ticket_item(ref["ref"], "observed", ref["context"])
            for ref in data["reference_candidates"]
        ]
    else:
        # Legacy scope files contain only bare keys. They prove no provider.
        items += [
            ticket_item(k, "observed", "legacy-scope") for k in data.get("tickets", [])
        ]
    return items


# --------------------------------------------------------------------------
# rendering


TEXT_BODY_LIMIT = 400
TEXT_REPORT_LIMIT = 160


CONTROL_RE = re.compile(r"[\x00-\x1f\x7f-\x9f]")


def oneline(text: str) -> str:
    """One line without control characters: a title, author or error from a
    forge or a feedback file must not forge report lines or drive the terminal."""
    return " ".join(CONTROL_RE.sub(" ", text).split())


def plain(body: str) -> str:
    """Body text without HTML comments, tags, images and link targets."""
    text = re.sub(r"<!--.*?-->", " ", body, flags=re.DOTALL)
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"!\[[^\]]*\]\([^)]*\)", " ", text)
    text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", text)
    return oneline(text)


def _tally(result: dict[str, Any], mentioned_skipped: int) -> list[str]:
    arts = result["artefacts"]
    read = [a for a in arts if a["fetched"]]
    silent = sum(1 for a in read if a["findings"] == 0)
    unresolved = [a for a in arts if a.get("status") == "unresolved"]
    unsupported = [a for a in arts if a.get("status") == "unsupported"]
    failed = [a for a in arts if a.get("status") == "read_failed"]
    by_class: dict[str, int] = {}
    for f in result["findings"]:
        by_class[f["author_class"]] = by_class.get(f["author_class"], 0) + 1
    classes = ", ".join(f"{v} {k}" for k, v in sorted(by_class.items()))
    line = (
        f"{len(arts)} artefacts: {len(read)} read ({silent} with no finding), "
        f"{len(failed)} read failures, {len(unsupported)} unsupported, "
        f"{len(unresolved)} unresolved references; {len(result['findings'])} findings"
    )
    if classes:
        line += f" ({classes})"
    if result["since"]:
        line += f"; since {result['since']}"
    lines = [line]
    transcripts = result.get("transcripts") or []
    if transcripts:
        line = f"transcripts read: 1 main + {len(transcripts) - 1} subagent"
        if len(transcripts) > 1:
            line += " (--output-format json lists them)"
        lines.append(line)
    if result.get("scan_since"):
        lines.append(
            f"--scan-since {result['scan_since']}: "
            f"{len(result['transcripts_before_scan_since'])} subagent transcripts"
            f" and {result['events_before_scan_since']} events before it were not"
            " read; artefacts named only there are not listed."
        )
    if result["findings_before_since"]:
        lines.append(
            f"{result['findings_before_since']} comments predate --since and are not listed."
        )
    if mentioned_skipped:
        lines.append(
            f"{mentioned_skipped} artefacts only mentioned in the transcript were not read"
            " (--include-mentioned reads them)."
        )
    lines += [f"NOT READ  {a['url']}: {oneline(a['error'])}" for a in failed]
    lines += [
        f"PLACEHOLDER {url}: documentation example, not read"
        for url in result.get("placeholders_skipped") or []
    ]
    lines += [f"UNSUPPORTED {a['url']}: {oneline(a['error'])}" for a in unsupported]
    lines += [
        f"UNRESOLVED REF {a['url']} (context: {a['context']}): {a['reason']}"
        for a in unresolved
    ]
    lines += [
        f"TRUNCATED {a['url']}: {', '.join(a['truncated'])} held more than one page"
        for a in read
        if a.get("truncated")
    ]
    if not result.get("complete", True):
        lines.append(
            "Evidence is incomplete; unresolved does not mean absent or no feedback."
        )
    return lines + _unresolved_lines(
        result.get("unresolved_forge_commands") or [],
        {
            f["command"]: f["reason"]
            for f in result.get("review_thread_lookup_failures") or []
        },
    )


# How many unresolved writes the text rendering shows; the JSON has all.
TEXT_UNRESOLVED_LIMIT = 20


def _unresolved_lines(
    commands: list[str], reasons: dict[str, str] | None = None
) -> list[str]:
    """Forge writes whose target no transcript read names: unknown, never
    "nothing written". Each is a command to read before the retro is complete.
    A review-thread write whose lookup failed says why."""
    reasons = reasons or {}
    lines = [
        "UNRESOLVED "
        + " ".join(c.split())[:160]
        + (
            f" — review thread lookup failed: {oneline(reasons[c])}"
            if c in reasons
            else ""
        )
        for c in commands[:TEXT_UNRESOLVED_LIMIT]
    ]
    if len(commands) > TEXT_UNRESOLVED_LIMIT:
        lines.append(
            f"UNRESOLVED … {len(commands) - TEXT_UNRESOLVED_LIMIT} more;"
            " --output-format json has all"
        )
    return lines


def _where(f: dict[str, Any]) -> str:
    if not f.get("path"):
        return ""
    return f" {f['path']}" + (f":{f['line']}" if f.get("line") else "")


def _flags(f: dict[str, Any]) -> str:
    flags = []
    if f.get("resolved") is not None:
        flags.append("resolved" if f["resolved"] else "open")
    if f.get("commit_after"):
        flags.append(f"commit after: {f['commit_after'][:8]}")
    if f.get("last_self_reply"):
        flags.append("answered")
    return f" ({', '.join(flags)})" if flags else ""


def _clip(text: str, limit: int, marker: str) -> str:
    return text[:limit] + (marker if len(text) > limit else "")


def _render_artefact(a: dict[str, Any], own: list[dict[str, Any]]) -> list[str]:
    lines = [
        "",
        (
            f"== {a['url']} ({a['origin']}, {oneline(str(a.get('state')))})"
            f" — {oneline(a.get('title') or '')}"
        ),
    ]
    for f in (f for f in own if not f["report"]):
        lines.append(
            oneline(
                f"- [{f['source']} · {f['author_class']} {f['author']}{_where(f)}]"
                f"{_flags(f)}"
            )
        )
        lines.append(
            "  " + _clip(plain(f["body"]), TEXT_BODY_LIMIT, " …[trimmed; json has all]")
        )
    lines += [
        f"  report · {oneline(f['author'])}: "
        + _clip(plain(f["body"]), TEXT_REPORT_LIMIT, " …")
        for f in own
        if f["report"]
    ]
    return lines


def render_text(result: dict[str, Any], mentioned_skipped: int = 0) -> str:
    lines = _tally(result, mentioned_skipped)
    for a in result["artefacts"]:
        own = [f for f in result["findings"] if f["artefact"] == a["url"]]
        if a["fetched"] and own:
            lines += _render_artefact(a, own)
    return "\n".join(lines)


def gitlab_hosts_from(named: list[str], env: str | None) -> tuple[str, ...]:
    """The hosts glab may be sent to. glab accepts GITLAB_HOST with or without a
    scheme; the allowlist compares bare hosts."""
    return tuple(
        host.removeprefix("https://").removeprefix("http://").rstrip("/")
        for host in named or [env or "gitlab.com"]
    )


def with_thread_prs(
    artefacts: list[dict[str, Any]], prs: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """The transcript's artefacts plus the PRs its review-thread writes wrote
    to. A PR the transcript only mentioned becomes `acted`; one it already
    attributes keeps its origin."""
    acted = {p["url"] for p in prs}
    merged = [
        dict(a, origin="acted")
        if a["url"] in acted and a["origin"] == "mentioned"
        else a
        for a in artefacts
    ]
    known = {a["url"] for a in merged}
    return merged + [p for p in prs if p["url"] not in known]


def _scan_skipped(data: dict[str, Any], cutoff: datetime | None) -> dict[str, Any]:
    """What `--scan-since` left unread, for the output; empty without it."""
    if cutoff is None:
        return {}
    return {
        "scan_since": cutoff.isoformat(),
        "transcripts_before_scan_since": [
            _masking.mask(str(p)) for p in data["transcripts_before_scan_since"]
        ],
        "events_before_scan_since": data["events_before_scan_since"],
    }


def _items_from_args(
    args, gitlab_host: str, listed: list[dict[str, Any]], run: Runner = default_runner
):
    """The artefacts to read, how many mentioned ones were skipped, the
    transcript's start, the forge writes whose target no transcript names,
    what the review-thread lookup found (`review_threads`) and could not
    (`review_thread_lookup_failures`), and the transcripts read: the given
    one and its subagents' (`scope.session_transcripts`), minus those
    `--scan-since` skipped, and what it skipped (empty without it).
    A listed PR the transcript already names keeps the transcript's origin.
    Raises ValueError on a bad transcript path or ref, before any network call."""
    items: list[dict[str, Any]] = []
    mentioned_skipped, start, unresolved = 0, None, []
    threads: dict[str, Any] = {
        "review_threads": {},
        "review_thread_lookup_failures": [],
    }
    transcripts: list[Path] = []
    skipped: dict[str, Any] = {}
    cutoff = getattr(args, "scan_cutoff", None)
    listed_urls = {i["url"] for i in listed}
    refs: list[dict[str, Any]] = []
    for ref in args.ref:
        item = parse_ref(ref)
        if item is None:
            raise ValueError(
                f"not an artifact URL or unresolved short reference: {ref}"
            )
        refs.append(item)
    if args.transcript_file:
        if not args.transcript_file.is_file():
            raise ValueError(f"no such transcript: {args.transcript_file}")
        data = scope.scan_transcripts(
            scope.session_transcripts(args.transcript_file), gitlab_host, cutoff
        )
        transcripts = data["transcripts_read"]
        skipped = _scan_skipped(data, cutoff)
        prs, unresolved, failures, urls = resolve_review_thread_writes(
            data["review_thread_writes"], data["unresolved_forge_commands"], run
        )
        threads = {"review_threads": urls, "review_thread_lookup_failures": failures}
        data = dict(data, artefacts=with_thread_prs(data["artefacts"], prs))
        items = items_from_scope(data, args.include_mentioned)
        if not args.include_mentioned:
            mentioned_skipped = sum(
                1
                for a in data["artefacts"]
                if a["origin"] == "mentioned"
                and a["url"] not in listed_urls
                and not is_placeholder(a)
            )
        # The main loop starts the session; a subagent starts after it.
        start = transcript_start(args.transcript_file)
    # After the transcript's own: collect() reads a URL once, first come.
    items += listed + refs
    return items, mentioned_skipped, start, unresolved, threads, transcripts, skipped


def _scan_cutoff(parser: argparse.ArgumentParser, args) -> datetime | None:
    """`--scan-since` as a time; a parser error when unreadable or when there
    is no transcript to bound."""
    # `is None`: an empty value is given, not omitted, and must not widen the
    # scan to the whole session.
    if args.scan_since is None:
        return None
    cutoff = parse_time(args.scan_since)
    if cutoff is None:
        parser.error(f"--scan-since is not an ISO 8601 time: {args.scan_since}")
    if not args.transcript_file:
        parser.error("--scan-since needs --transcript-file")
    return cutoff


def main(argv: list[str]) -> int:
    parser = _MaskingParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--transcript-file", type=Path)
    parser.add_argument(
        "--ref",
        action="append",
        default=[],
        help="artifact URL or unresolved short reference",
    )
    parser.add_argument(
        "--since", help="ISO time; default: the transcript's first timestamp"
    )
    parser.add_argument(
        "--scan-since",
        help="ISO time; read only transcript events at or after it, so only the"
        " artefacts that window names (default: every event). --since still"
        " decides which comments are listed",
    )
    parser.add_argument("--include-mentioned", action="store_true")
    parser.add_argument("--self-login", action="append", default=[])
    parser.add_argument(
        "--feedback-file",
        type=Path,
        action="append",
        default=[],
        help="local version-1 normalized feedback JSON from the owning integration; repeatable",
    )
    parser.add_argument(
        "--pr-list",
        type=Path,
        action="append",
        default=[],
        help="PRs/MRs a script opened, one per line: a URL or a JSON object with"
        " `url` (a fleet driver's opened.jsonl); repeatable",
    )
    parser.add_argument(
        "--gitlab-host",
        action="append",
        default=[],
        help="GitLab host glab may be sent to; repeatable (default: $GITLAB_HOST"
        " or gitlab.com). A linked MR/issue on any other host is not read.",
    )
    parser.add_argument("--output-format", choices=("text", "json"), default="text")
    args = parser.parse_args(argv[1:])

    if not (args.transcript_file or args.ref or args.feedback_file or args.pr_list):
        parser.error("give --transcript-file, --ref, --feedback-file or --pr-list")
    since = parse_time(args.since) if args.since else None
    if args.since and since is None:
        parser.error(f"--since is not an ISO 8601 time: {args.since}")
    args.scan_cutoff = _scan_cutoff(parser, args)
    gitlab_hosts = gitlab_hosts_from(args.gitlab_host, os.environ.get("GITLAB_HOST"))
    try:
        external = load_feedback(args.feedback_file)
        listed = load_pr_list(args.pr_list, gitlab_hosts)
        (
            items,
            mentioned_skipped,
            start,
            unresolved,
            threads,
            transcripts,
            skipped,
        ) = _items_from_args(args, gitlab_hosts[0], listed)
    except ValueError as exc:
        # The message quotes the rejected input: a --pr-list line or a
        # --feedback-file URL, which can carry a token in its query string.
        print(_masking.mask(str(exc)), file=sys.stderr)
        return 2
    since = since or start

    result = collect(
        items,
        since,
        self_logins=set(args.self_login),
        external=external,
        gitlab_hosts=gitlab_hosts,
    )
    result["unresolved_forge_commands"] = unresolved
    # Review threads named only by node id: the PR each one resolved to, and
    # why a lookup failed. A failed write stays in unresolved_forge_commands.
    result.update(_masked_text(threads))
    # The population the artefact list was derived from, so a reader can tell
    # "no PRs" from "the transcripts that held them were not read".
    # Masked like every other string in the output (set after collect()'s pass).
    result["transcripts"] = [_masking.mask(str(p)) for p in transcripts]
    # What --scan-since left unread: the files, and the events in files read.
    result.update(skipped)
    result["complete"] = result["complete"] and not unresolved
    if args.output_format == "json":
        print(json.dumps(result, indent=2, default=str))
    else:
        print(render_text(result, mentioned_skipped))
    unread = [
        a
        for a in result["artefacts"]
        if not a["fetched"]
        and not (
            a.get("status") == "unresolved" and a["origin"] in {"linked", "observed"}
        )
    ]
    return 1 if unread else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
