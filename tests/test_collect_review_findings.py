#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# SPDX-FileCopyrightText: Lufox Digital GmbH

"""Unit tests for collect-review-findings.py and the artefact detection in
derive-session-scope.py it builds on.

The GitHub fixture is a recorded GraphQL answer for netresearch/retro-skill#122
(bodies cut to 240 characters). The GitLab fixture keeps the recorded API shape with internal names replaced.
The tracker fixture is normalized external evidence, not a provider API payload.
"""

from __future__ import annotations

import contextlib
import importlib.util
import io
import itertools
import json
import os
import subprocess
import tempfile
import time
import typing
import unittest
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from unittest import mock

from git_env import clean_git_env

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = REPO_ROOT / "skills" / "retro" / "scripts"
FIXTURES = Path(__file__).resolve().parent / "fixtures" / "review-findings"


def _load(name: str, file: str):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / file)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


crf = _load("collect_review_findings", "collect-review-findings.py")
dss = _load("derive_session_scope", "derive-session-scope.py")


# Removed when the interpreter exits.
TMP = tempfile.TemporaryDirectory()
_COUNTER = itertools.count()


def _fixture(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def _transcript(pairs: list[tuple[dict, str]], texts: Sequence[str] = ()) -> Path:
    """A JSONL transcript: one tool_use + tool_result per (input, result) pair."""
    lines = [{"timestamp": "2026-09-20T09:36:50.553Z", "message": {"content": "start"}}]
    for i, (payload, result) in enumerate(pairs):
        name = payload.pop("__name", "Bash")
        error = payload.pop("__error", False)
        lines.append(
            {
                "type": "assistant",
                "message": {
                    "content": [
                        {
                            "type": "tool_use",
                            "id": f"t{i}",
                            "name": name,
                            "input": payload,
                        }
                    ]
                },
            }
        )
        lines.append(
            {
                "type": "user",
                "message": {
                    "content": [
                        {
                            "type": "tool_result",
                            "tool_use_id": f"t{i}",
                            "content": result,
                            "is_error": error,
                        }
                    ]
                },
            }
        )
    for text in texts:
        lines.append({"message": {"content": [{"type": "text", "text": text}]}})
    path = Path(TMP.name) / f"t{next(_COUNTER)}.jsonl"
    path.write_text("\n".join(json.dumps(line) for line in lines), encoding="utf-8")
    return path


class SessionArtefactsTest(unittest.TestCase):
    def test_the_recorded_create_and_comment_pair_is_found(self):
        # Copied from the session that prompted #123 (t3x-nr-passkeys-be#152).
        create = (
            {
                "command": 'cd /home/cybot/projects/t3x-nr-passkeys-be/ci-e2e && gh pr create --repo netresearch/t3x-nr-passkeys-be --base main --head ci/e2e-workflow --title "ci: run the end-to-end suite in CI" --body-file /tmp/pr-e2e.md; echo "EXIT: $?"'
            },
            "https://github.com/netresearch/t3x-nr-passkeys-be/pull/152\nEXIT: 0",
        )
        comment = (
            {
                "command": 'gh pr comment 152 --repo netresearch/t3x-nr-passkeys-be --body-file /tmp/comment-152b.md; echo "EXIT: $?"'
            },
            "https://github.com/netresearch/t3x-nr-passkeys-be/pull/152#issuecomment-5749411350\nEXIT: 0",
        )
        data = dss.collect_artefacts(_transcript([create, comment]))
        self.assertEqual(
            [(a["url"], a["origin"]) for a in data["artefacts"]],
            [("https://github.com/netresearch/t3x-nr-passkeys-be/pull/152", "created")],
        )

    def test_create_takes_the_printed_url_not_one_from_its_body(self):
        cmd = 'gh pr create -R o/r --title t --body "follows https://github.com/o/r/pull/1"'
        data = dss.collect_artefacts(
            _transcript([({"command": cmd}, "https://github.com/o/r/pull/2")])
        )
        created = [a["url"] for a in data["artefacts"] if a["origin"] == "created"]
        self.assertEqual(created, ["https://github.com/o/r/pull/2"])

    def test_number_and_repo_flag_without_url(self):
        data = dss.collect_artefacts(
            _transcript([({"command": "gh pr edit 151 --repo o/r --add-label x"}, "")])
        )
        self.assertEqual(data["artefacts"][0]["url"], "https://github.com/o/r/pull/151")
        self.assertEqual(data["artefacts"][0]["origin"], "acted")

    def test_a_url_inside_the_body_is_not_the_target(self):
        cmd = (
            'gh pr comment 7 -R o/r --body "same as https://github.com/o/other/pull/9"'
        )
        data = dss.collect_artefacts(_transcript([({"command": cmd}, "")]))
        urls = {a["url"]: a["origin"] for a in data["artefacts"]}
        self.assertEqual(urls, {"https://github.com/o/r/pull/7": "acted"})

    def test_read_only_and_placeholder_urls_are_only_mentioned(self):
        data = dss.collect_artefacts(
            _transcript(
                [({"command": "gh pr view 3 -R o/r"}, "https://github.com/o/r/pull/3")],
                texts=["see https://github.com/OWNER/REPO/pull/431"],
            )
        )
        self.assertEqual({a["origin"] for a in data["artefacts"]}, {"mentioned"})

    def test_gitlab_mr_nested_group(self):
        result = "https://git.example.org/group/sub/app/-/merge_requests/88\n"
        data = dss.collect_artefacts(
            _transcript([({"command": "glab mr create --fill --yes"}, result)])
        )
        item = data["artefacts"][0]
        self.assertEqual(
            (item["project"], item["kind"], item["origin"]),
            ("group/sub/app", "merge_request", "created"),
        )

    def test_edit_without_target_is_reported_unresolved(self):
        data = dss.collect_artefacts(
            _transcript([({"command": "gh pr edit --add-label x"}, "")])
        )
        self.assertEqual(data["artefacts"], [])
        self.assertEqual(len(data["unresolved_forge_commands"]), 1)

    def test_keys_from_successful_tool_calls_not_standards(self):
        data = dss.collect_artefacts(
            _transcript(
                [
                    (
                        {
                            "command": 'python3 jira-comment.py add NRS-4763 "UTF-8, SHA-256"'
                        },
                        "✓ Comment added to NRS-4763",
                    ),
                    ({"__name": "mcp__tt__log_time", "ticket": "OPS-12"}, ""),
                    ({"command": "echo UTF-8 SHA-256 NRS-1 | wc"}, ""),
                ]
            )
        )
        self.assertEqual(data["tickets"], ["NRS-4763", "OPS-12"])


class AuthorClassTest(unittest.TestCase):
    def test_classes(self):
        me = {"CybotTM"}
        self.assertEqual(crf.author_class("CybotTM", "User", me), "self")
        self.assertEqual(crf.author_class("coderabbitai", "Bot", me), "bot")
        self.assertEqual(crf.author_class("renovate[bot]", None, me), "bot")
        self.assertEqual(crf.author_class("project_42_bot_3f9a1c", None, me), "bot")
        self.assertEqual(crf.author_class("team.lead", None, me), "human")
        self.assertEqual(crf.author_class("abbot", None, me), "human")
        self.assertEqual(crf.author_class(None, None, me), "human")


class GitHubParseTest(unittest.TestCase):
    def setUp(self):
        self.parsed = crf.parse_github_pr(
            _fixture("github-pr-retro-skill-122.json"), set()
        )

    def test_threads_carry_resolution_reply_and_fix_commit(self):
        threads = [f for f in self.parsed["findings"] if f["source"] == "review-thread"]
        self.assertEqual(len(threads), 3)
        self.assertTrue(
            all(t["resolved"] and t["author_class"] == "bot" for t in threads)
        )
        self.assertTrue(all(t["last_self_reply"] for t in threads))
        self.assertEqual(
            [t["commit_after"][:8] for t in threads],
            ["d4fc3406", "d4fc3406", "82e54205"],
        )

    def test_empty_envelopes_and_own_comments_are_not_findings(self):
        reviews = [f for f in self.parsed["findings"] if f["source"] == "review"]
        # 9 reviews: 3 own and 3 bot ones are empty envelopes of inline
        # threads; 3 bot reviews carry a body. Self: the own reply in each of
        # the 3 threads, and the one own PR comment.
        self.assertEqual(len(reviews), 3)
        self.assertEqual(self.parsed["self_comments"], 4)
        # A bot review body can carry findings outside the diff: not a report.
        # Copilot saying it could not review (quota) is one.
        self.assertEqual(
            [f["author"] for f in reviews if f["report"]],
            ["copilot-pull-request-reviewer"],
        )

    def test_viewer_login_counts_as_self_without_a_flag(self):
        self.assertNotIn("CybotTM", {f["author"] for f in self.parsed["findings"]})

    def test_bot_auto_approval_is_dropped(self):
        raw = _fixture("github-pr-retro-skill-122.json")
        reviews = raw["data"]["repository"]["pullRequest"]["reviews"]["nodes"]
        reviews.append(
            {"state": "APPROVED", "body": "Auto-approved", "submittedAt": "2026-09-22T06:00:00Z",
             "url": None, "author": {"login": "github-actions", "__typename": "Bot"}}
        )  # fmt: skip
        reviews.append(
            {"state": "APPROVED", "body": "", "submittedAt": "2026-09-22T06:00:00Z",
             "url": None, "author": {"login": "team.lead", "__typename": "User"}}
        )  # fmt: skip
        parsed = crf.parse_github_pr(raw, set())
        verdicts = [f for f in parsed["findings"] if f.get("state") == "APPROVED"]
        self.assertEqual([f["author"] for f in verdicts], ["team.lead"])
        self.assertFalse(verdicts[0]["report"])

    def test_missing_pr_is_an_error_not_an_empty_list(self):
        with self.assertRaises(LookupError):
            crf.parse_github_pr(
                {"errors": [{"message": "Could not resolve"}], "data": None}, set()
            )


class IssueKeywordTest(unittest.TestCase):
    def test_closes_keyword_resolves_on_github(self):
        self.assertEqual(
            crf._issue_urls_in("Closes #5", "https://github.com/o/r/pull/7"),
            ["https://github.com/o/r/issues/5"],
        )

    def test_github_in_a_foreign_path_is_not_github(self):
        own = "https://git.example.org/github.com/r/-/merge_requests/7"
        self.assertEqual(crf._issue_urls_in("Closes #5", own), [])


class GitLabParseTest(unittest.TestCase):
    def setUp(self):
        self.parsed = crf.parse_gitlab(_fixture("gitlab-mr.json"), set())
        self.by_body = {f["body"][:20]: f for f in self.parsed["findings"]}

    def test_sources_and_classes(self):
        self.assertEqual(
            sorted((f["source"], f["author_class"]) for f in self.parsed["findings"]),
            [
                ("mr-comment", "bot"),
                ("mr-comment", "human"),
                ("review-thread", "human"),
            ],
        )
        # The own note and the own reply in the thread; the system note is not counted.
        self.assertEqual(self.parsed["self_comments"], 2)

    def test_thread_resolution_position_and_fix_commit(self):
        thread = self.by_body["The variable check r"]
        self.assertEqual(
            (thread["path"], thread["line"], thread["resolved"]),
            ("ci/deploy.yml", 41, True),
        )
        # Opened 14:02; 5b1e2c0 was committed at 14:25, a1b2c3d at 12:30.
        self.assertEqual(
            thread["commit_after"], "5b1e2c0d9f8e7a6b5c4d3e2f1a0b9c8d7e6f5a4b"
        )

    def test_links_and_tickets(self):
        self.assertEqual(
            self.parsed["linked"],
            [
                "https://git.example.org/group/app/-/issues/12",
                "https://git.example.org/group/app/-/issues/13",
            ],
        )
        self.assertEqual(self.parsed["tickets"], ["OPS-901"])


class ExternalParseTest(unittest.TestCase):
    def setUp(self):
        data = crf.contract.parse_document(_fixture("normalized-feedback.json"))
        self.parsed = next(iter(data["artefacts"].values()))

    def test_foreign_comments_and_status_changes(self):
        self.assertEqual(
            [(f["source"], f["author"]) for f in self.parsed["findings"]],
            [
                ("ticket-comment", "team.lead"),
                ("ticket-comment", "colleague"),
                ("ticket-transition", "team.lead"),
            ],
        )
        self.assertEqual(self.parsed["findings"][-1]["body"], "QA \u2192 In Progress")
        self.assertEqual(self.parsed["self_comments"], 1)

    def test_canonical_url_is_supplied_not_inferred_from_a_key(self):
        self.assertEqual(self.parsed["url"], "https://jira.example.org/browse/OPS-901")

    def test_more_comments_than_returned_is_named(self):
        raw = _fixture("normalized-feedback.json")
        raw["artefacts"][0]["truncated"] = ["comments"]
        parsed = crf.contract.parse_document(raw)
        self.assertEqual(
            next(iter(parsed["artefacts"].values()))["truncated"], ["comments"]
        )


class CollectTest(unittest.TestCase):
    """The orchestration with a recorded runner: no network."""

    def runner(self, command):
        if command[:3] == ["gh", "api", "graphql"]:
            if "number=122" in command:
                return _fixture("github-pr-retro-skill-122.json")
            raise RuntimeError("HTTP 404: Could not resolve to a Repository")
        raise AssertionError(f"unexpected command {command}")

    def test_failure_is_listed_apart_from_silence(self):
        items = [
            dss.artefact("github.com", "netresearch/retro-skill", "pull", 122)
            | {"origin": "created"},
            dss.artefact("github.com", "netresearch/no-such-repo", "pull", 431)
            | {"origin": "mentioned"},
        ]
        result = crf.collect(items, None, run=self.runner)
        state = {a["url"]: a["fetched"] for a in result["artefacts"]}
        self.assertEqual(
            state,
            {
                "https://github.com/netresearch/retro-skill/pull/122": True,
                "https://github.com/netresearch/no-such-repo/pull/431": False,
            },
        )
        failed = next(a for a in result["artefacts"] if not a["fetched"])
        self.assertIn("404", failed["error"])

    def test_since_counts_what_it_hides(self):
        items = [
            dss.artefact("github.com", "netresearch/retro-skill", "pull", 122)
            | {"origin": "created"}
        ]
        late = datetime(2026, 9, 22, 5, 0, tzinfo=UTC)
        result = crf.collect(items, late, run=self.runner)
        everything = crf.collect(items, None, run=self.runner)
        self.assertGreater(result["findings_before_since"], 0)
        self.assertEqual(
            len(result["findings"]) + result["findings_before_since"],
            len(everything["findings"]),
        )

    def test_links_are_followed_one_level(self):
        raw = _fixture("gitlab-mr.json")

        def runner(command):
            endpoint = command[3] if command[2] == "--paginate" else command[2]
            if endpoint == "user":
                return raw["self"]
            if "/issues/" in endpoint:
                if endpoint.endswith("discussions?per_page=100"):
                    return []
                # The linked issue links back to an MR: followed no further.
                return {
                    **raw["item"],
                    "web_url": "https://git.example.org/group/app/-/issues/"
                    + endpoint.rsplit("/", 1)[1],
                    "description": "https://git.example.org/group/app/-/merge_requests/99",
                    "title": "NRS-1 unrelated",
                }
            if endpoint.endswith("discussions?per_page=100"):
                return raw["notes"]
            if endpoint.endswith("commits?per_page=100"):
                return raw["commits"]
            if "/closes_issues" in endpoint:
                return raw["closes"]
            return raw["item"]

        item = dss.artefact("git.example.org", "group/app", "merge_requests", 88) | {
            "origin": "created"
        }
        result = crf.collect(
            [item], None, run=runner, gitlab_hosts=("git.example.org",)
        )
        origins = sorted((a["origin"], a["url"]) for a in result["artefacts"])
        self.assertEqual(
            origins,
            [
                ("created", "https://git.example.org/group/app/-/merge_requests/88"),
                ("linked", "OPS-901"),
                ("linked", "https://git.example.org/group/app/-/issues/12"),
                ("linked", "https://git.example.org/group/app/-/issues/13"),
            ],
        )
        jira = next(a for a in result["artefacts"] if a["url"] == "OPS-901")
        self.assertFalse(jira["fetched"])
        self.assertEqual(jira["status"], "unresolved")


class ReviewFixesArtefactTest(unittest.TestCase):
    """Inputs from the independent review of eb232d8 that produced a wrong target."""

    def urls(self, pairs, **kw):
        data = dss.collect_artefacts(_transcript(pairs), **kw)
        return {a["url"]: a["origin"] for a in data["artefacts"]}, data

    def test_a_number_inside_the_body_is_not_the_pr(self):
        urls, data = self.urls(
            [({"command": 'gh pr comment -R o/r --body "fixed 12 nits"'}, "")]
        )
        self.assertEqual(urls, {})
        self.assertEqual(len(data["unresolved_forge_commands"]), 1)

    def test_a_silent_write_with_the_number_after_a_flag_is_unresolved(self):
        # Only `<verb> <number>` is read without output; anything else is not guessed.
        urls, data = self.urls([({"command": "gh pr merge --merge 12 -R o/r"}, "")])
        self.assertEqual((urls, len(data["unresolved_forge_commands"])), ({}, 1))

    def test_create_keeps_only_its_own_url(self):
        cmd = "gh pr create -R o/r --fill && gh pr view 1 -R x/y --comments"
        result = "https://github.com/o/r/pull/2\nsee https://github.com/x/y/issues/4"
        urls, _ = self.urls([({"command": cmd}, result)])
        self.assertEqual(urls["https://github.com/o/r/pull/2"], "created")
        self.assertEqual(urls["https://github.com/x/y/issues/4"], "mentioned")

    def test_mcp_write_takes_its_input_not_an_echoed_link(self):
        payload = {
            "__name": "mcp__github__add_issue_comment",
            "owner": "o",
            "repo": "r",
            "issue_number": 5,
        }
        urls, _ = self.urls(
            [(payload, '{"body": "see https://github.com/z/z/issues/77"}')]
        )
        self.assertEqual(urls["https://github.com/o/r/issues/5"], "acted")
        self.assertEqual(urls["https://github.com/z/z/issues/77"], "mentioned")

    def test_commands_in_heredocs_and_quotes_are_text(self):
        doc = "cat > /tmp/doc.md <<'EOF'\nRun gh pr merge 3 -R someone/else\nEOF"
        echo = 'echo "gh pr merge 4 -R someone/else"'
        urls, _ = self.urls([({"command": doc}, ""), ({"command": echo}, "")])
        self.assertEqual(urls, {})

    def test_rest_writes_through_gh_api_and_glab_api(self):
        pairs = [
            ({"command": "gh api -X POST repos/o/r/issues/9/comments -f body=x"}, ""),
            ({"command": "gh api repos/o/r/pulls/8"}, ""),  # a read
            (
                {
                    "command": 'glab api --method POST "projects/group%2Fapp/merge_requests/4/notes"'
                    " --hostname git.example.org -f body=x"
                },
                "",
            ),
        ]
        urls, _ = self.urls(pairs)
        self.assertEqual(
            urls,
            {
                "https://github.com/o/r/issues/9": "acted",
                "https://git.example.org/group/app/-/merge_requests/4": "acted",
            },
        )

    def test_jira_key_inside_the_comment_text_is_not_the_ticket(self):
        self.assertEqual(
            dss.command_reference_candidates(
                'uv run jira-comment.py add NRS-1 "see ABC-2"',
                "added to NRS-1, see ABC-2",
            ),
            {"NRS-1"},
        )


def _git(*args: str, cwd: Path) -> None:
    subprocess.run(
        ["git", *args], cwd=cwd, check=True, capture_output=True, env=clean_git_env()
    )


def _pr(threads=(), reviews=(), commits_total=None):
    commits = [
        {
            "commit": {
                "oid": "c1",
                "committedDate": "2026-09-21T12:00:00Z",
                "messageHeadline": "x",
            }
        }
    ]
    return {
        "data": {
            "viewer": {"login": "me"},
            "repository": {
                "pullRequest": {
                    "url": "https://github.com/o/r/pull/1",
                    "title": "t",
                    "headRefName": "b",
                    "reviewThreads": {
                        "totalCount": len(threads),
                        "nodes": list(threads),
                    },
                    "reviews": {"totalCount": len(reviews), "nodes": list(reviews)},
                    "comments": {"totalCount": 0, "nodes": []},
                    "commits": {"totalCount": commits_total or 1, "nodes": commits},
                    "closingIssuesReferences": {"totalCount": 0, "nodes": []},
                }
            },
        }
    }


def _comment(login, typename, when, body):
    return {
        "author": {"login": login, "__typename": typename},
        "createdAt": when,
        "body": body,
        "url": f"u-{when}",
    }


class ReviewFixesParseTest(unittest.TestCase):
    def test_a_human_reply_in_a_bot_thread_is_its_own_finding(self):
        thread = {
            "path": "a.py",
            "line": 3,
            "isResolved": True,
            "comments": {
                "totalCount": 3,
                "nodes": [
                    _comment("coderabbitai", "Bot", "2026-09-20T10:00:00Z", "fix this"),
                    _comment("me", "User", "2026-09-20T10:05:00Z", "won't fix"),
                    _comment(
                        "team.lead", "User", "2026-09-21T11:00:00Z", "please do fix it"
                    ),
                ],
            },
        }
        found = crf.parse_github_pr(_pr(threads=[thread]), set())["findings"]
        reply = next(f for f in found if f["source"] == "review-reply")
        self.assertEqual(
            (reply["author"], reply["author_class"], reply["path"]),
            ("team.lead", "human", "a.py"),
        )

    def test_since_keeps_a_thread_answered_later(self):
        thread = {
            "comments": {
                "totalCount": 2,
                "nodes": [
                    _comment("coderabbitai", "Bot", "2026-09-20T10:00:00Z", "fix this"),
                    _comment("team.lead", "User", "2026-09-21T11:00:00Z", "agreed"),
                ],
            }
        }
        found = crf.parse_github_pr(_pr(threads=[thread]), set())["findings"]
        kept, hidden = crf._split_by_since(found, datetime(2026, 9, 21, tzinfo=UTC))
        self.assertEqual(
            ({f["source"] for f in kept}, hidden),
            ({"review-thread", "review-reply"}, 0),
        )

    def test_an_own_thread_with_only_own_replies_is_not_listed(self):
        thread = {
            "comments": {
                "totalCount": 2,
                "nodes": [
                    _comment("me", "User", "2026-09-20T10:00:00Z", "note"),
                    _comment("Me", "User", "2026-09-20T10:01:00Z", "note 2"),
                ],
            }
        }
        parsed = crf.parse_github_pr(_pr(threads=[thread]), set())
        self.assertEqual((parsed["findings"], parsed["self_comments"]), ([], 2))

    def test_dismissed_bot_review_with_a_body_is_kept_approval_is_not(self):
        reviews = [
            {"state": "DISMISSED", "body": "SQL injection in x.php", "submittedAt": "2026-09-20T10:00:00Z", "author": {"login": "sonarqubecloud", "__typename": "Bot"}},
            {"state": "DISMISSED", "body": "", "submittedAt": "2026-09-20T10:00:00Z", "author": {"login": "sonarqubecloud", "__typename": "Bot"}},
            {"state": "APPROVED", "body": "Auto-approved", "submittedAt": "2026-09-20T10:00:00Z", "author": {"login": "github-actions", "__typename": "Bot"}},
        ]  # fmt: skip
        found = crf.parse_github_pr(_pr(reviews=reviews), set())["findings"]
        self.assertEqual([f["body"] for f in found], ["SQL injection in x.php"])

    def test_a_rebased_commit_written_before_the_thread_is_not_its_fix(self):
        # TYPO3-Documentation/TYPO3CMS-Guide-HowToDocument#571: the thread was
        # opened 2026-09-22, the branch was rebased 2026-09-26. The first two
        # commits were written 2026-09-17; only 5f5f9e9a answered the thread.
        raw = _pr(threads=[{"isResolved": True, "comments": {"totalCount": 1, "nodes": [
            _comment("linawolf", "User", "2026-09-22T14:40:28Z", "please show it"),
        ]}}])  # fmt: skip
        raw["data"]["repository"]["pullRequest"]["commits"]["nodes"] = [
            {"commit": {"oid": oid, "authoredDate": authored, "committedDate": committed, "messageHeadline": "x"}}
            for oid, authored, committed in [
                ("5a258485", "2026-09-17T11:01:46Z", "2026-09-26T22:34:28Z"),
                ("2c035170", "2026-09-17T11:38:30Z", "2026-09-26T22:34:28Z"),
                ("5f5f9e9a", "2026-09-26T22:35:53Z", "2026-09-26T22:37:09Z"),
            ]
        ]  # fmt: skip
        found = crf.parse_github_pr(raw, set())["findings"]
        self.assertEqual([f["commit_after"] for f in found], ["5f5f9e9a"])

    def test_a_rebased_gitlab_commit_written_before_the_thread_is_not_its_fix(self):
        raw = _fixture("gitlab-mr.json")
        # Both commits rebased after the 14:02 thread; a1b2c3d was written before it.
        for commit, authored in zip(
            raw["commits"][0],
            ["2026-09-18T12:30:00.000+02:00", "2026-09-18T14:25:00.000+02:00"],
        ):
            commit["committed_date"] = "2026-09-18T15:00:00.000+02:00"
            commit["authored_date"] = authored
        thread = next(
            f
            for f in crf.parse_gitlab(raw, set())["findings"]
            if f["body"].startswith("The variable check r")
        )
        self.assertEqual(
            thread["commit_after"], "5b1e2c0d9f8e7a6b5c4d3e2f1a0b9c8d7e6f5a4b"
        )

    def test_without_an_author_date_after_the_thread_the_committer_date_decides(self):
        commits = [
            {"sha": "a", "date": datetime(2026, 9, 26, 12, tzinfo=UTC),
             "authored": datetime(2026, 9, 17, tzinfo=UTC)},
            {"sha": "b", "date": datetime(2026, 9, 26, 13, tzinfo=UTC),
             "authored": None},
        ]  # fmt: skip
        moment = datetime(2026, 9, 22, tzinfo=UTC)
        self.assertEqual(crf.first_commit_after(commits, moment), "a")

    def test_more_commits_than_read_is_named(self):
        self.assertIn(
            "commits", crf.parse_github_pr(_pr(commits_total=150), set())["truncated"]
        )

    def test_details_text_survives_plain(self):
        body = "<details><summary>Outside diff (1)</summary>Qualify the grep -r rule</details>"
        self.assertIn("Qualify the grep -r rule", crf.plain(body))

    def test_tickets_only_from_title_prefix_and_branch_segment(self):
        self.assertEqual(
            crf.tickets_named("ci: test PHP-8.4 and TYPO3-14", "ci/matrix"), []
        )
        self.assertEqual(
            crf.tickets_named("[NRS-12] x", "feature/OPS-3-y"), ["NRS-12", "OPS-3"]
        )
        # The recorded MR whose feedback sat only in the ticket.
        title = (
            "Draft: OPS-901: ci: resolve every pipeline variable before set-pipeline"
        )
        self.assertEqual(
            crf.tickets_named(title, "ops-901-pipeline-var-check"), ["OPS-901"]
        )

    def test_external_identity_is_classified_by_owning_integration(self):
        raw = _fixture("normalized-feedback.json")
        for finding in raw["artefacts"][0]["findings"]:
            finding["author"] = "account-id-not-a-login"
        parsed = crf.contract.parse_document(raw)
        record = next(iter(parsed["artefacts"].values()))
        self.assertEqual(record["self_comments"], 1)
        self.assertEqual(
            {f["author"] for f in record["findings"]}, {"account-id-not-a-login"}
        )
        with self.assertRaises(ValueError):
            crf.contract.parse_document(
                {"version": 1, "artefacts": [{"errorMessages": ["denied"]}]}
            )


class ReviewFixesCollectTest(unittest.TestCase):
    item = dss.artefact("github.com", "o/r", "pull", 1) | {"origin": "created"}

    def test_a_timeout_is_one_unread_artefact_not_a_crash(self):
        def runner(command):
            raise subprocess.TimeoutExpired(command, 120)

        result = crf.collect([self.item], None, run=runner)
        self.assertEqual([a["fetched"] for a in result["artefacts"]], [False])
        self.assertIn("TimeoutExpired", result["artefacts"][0]["error"])

    def test_a_list_where_an_object_belongs_is_unread(self):
        result = crf.collect([self.item], None, run=lambda command: [])
        self.assertFalse(result["artefacts"][0]["fetched"])
        self.assertIn("expected a JSON object", result["artefacts"][0]["error"])

    def test_empty_output_is_an_error(self):
        with self.assertRaises(RuntimeError):
            crf._decode_stream("  \n")

    def test_default_runner_turns_a_timeout_into_an_error(self):
        timeout = subprocess.TimeoutExpired(["gh"], 120)
        with (
            mock.patch.object(crf.subprocess, "run", side_effect=timeout),
            self.assertRaisesRegex(RuntimeError, "timed out"),
        ):
            crf.default_runner(["gh", "api"])

    def test_a_foreign_gitlab_host_is_not_contacted(self):
        calls = []
        item = dss.artefact("evil.example", "g/p", "issues", 1) | {"origin": "linked"}
        result = crf.collect(
            [item], None, run=calls.append, gitlab_hosts=("git.example.org",)
        )
        self.assertEqual(calls, [])
        self.assertIn("not allowed", result["artefacts"][0]["error"])

    def test_an_issue_number_that_is_a_pr_is_read_as_one(self):
        def runner(command):
            if any("issue(number" in part for part in command):
                # What gh prints, with exit 1, for a PR number asked as an issue.
                raise RuntimeError(
                    "gh: Could not resolve to an Issue with the number of 1."
                )
            return _pr()

        item = dss.artefact("github.com", "o/r", "issues", 1) | {"origin": "acted"}
        result = crf.collect([item], None, run=runner)
        self.assertTrue(result["artefacts"][0]["fetched"])


class SecondRoundTest(unittest.TestCase):
    """Inputs from the second review round (4243db7)."""

    def urls(self, pairs):
        data = dss.collect_artefacts(_transcript(pairs))
        return {a["url"]: a["origin"] for a in data["artefacts"]}, data

    def repo(self, origin: str) -> Path:
        path = Path(TMP.name) / f"r2repo{next(_COUNTER)}"
        path.mkdir()
        _git("init", "-q", cwd=path)
        _git("remote", "add", "origin", origin, cwd=path)
        return path

    def test_a_quoted_repo_flag_wins_over_the_cd(self):
        wrong = self.repo("git@github.com:wrong/repo.git")
        urls, _ = self.urls(
            [({"command": f'cd {wrong} && gh pr merge 5 -R "o/r" --merge'}, "")]
        )
        self.assertEqual(urls, {"https://github.com/o/r/pull/5": "acted"})

    def test_a_cd_inside_a_quoted_string_is_text(self):
        wrong = self.repo("git@github.com:wrong/repo.git")
        cmd = f'git commit -m "note; cd {wrong} " && gh pr merge 5 --merge'
        urls, data = self.urls([({"command": cmd}, "")])
        self.assertEqual((urls, len(data["unresolved_forge_commands"])), ({}, 1))

    def test_an_explicit_get_with_fields_is_a_read(self):
        urls, _ = self.urls(
            [
                (
                    {
                        "command": "gh api -X GET repos/o/r/issues/9/comments -f per_page=100"
                    },
                    "",
                ),
                # CodeRabbit on cbccd69: the GET after the fields.
                (
                    {
                        "command": "gh api repos/o/r/issues/8/comments -f per_page=100 -X GET"
                    },
                    "",
                ),
                (
                    {"command": "gh api repos/o/r/issues/7 -F per_page=1 --method GET"},
                    "",
                ),
            ]
        )
        self.assertEqual(urls, {})

    def test_a_value_flag_before_the_number_is_not_guessed(self):
        cmd = 'gh pr close -c "5" 10 -R o/r'
        urls, data = self.urls([({"command": cmd}, "")])
        self.assertEqual((urls, len(data["unresolved_forge_commands"])), ({}, 1))
        urls, _ = self.urls([({"command": cmd}, "✓ Closed pull request o/r#10")])
        self.assertEqual(urls, {"https://github.com/o/r/pull/10": "acted"})

    def test_more_heredoc_forms_are_text(self):
        body = "Run gh pr merge 3 -R x/y"
        pairs = [
            ({"command": f"cat > a.md <<'PR-BODY'\n{body}\nPR-BODY"}, ""),
            ({"command": f"cat > b.md <<\\EOF\n{body}\nEOF"}, ""),
            ({"command": f"cat > c.md <<EOF\n{body}\n"}, ""),  # never closed
        ]
        urls, _ = self.urls(pairs)
        self.assertEqual(urls, {})

    def test_create_inside_a_command_substitution_counts(self):
        cmd = 'PR_URL="$(gh pr create --repo o/r --fill)"; echo "$PR_URL"'
        urls, _ = self.urls([({"command": cmd}, "https://github.com/o/r/pull/3")])
        self.assertEqual(urls, {"https://github.com/o/r/pull/3": "created"})

    def test_a_quoted_jira_script_path_is_found(self):
        self.assertEqual(
            dss.command_reference_candidates(
                'uv run "$HOME/x/jira-issue.py" get NRS-5', "NRS-5: x"
            ),
            {"NRS-5"},
        )

    def test_owner_and_name_are_passed_as_strings(self):
        seen = []
        crf.fetch_github(
            {"project": "gabrielecirulli/2048", "kind": "pull", "number": 1},
            seen.append,
        )
        command = seen[0]
        self.assertEqual(command[command.index("name=2048") - 1], "-f")

    def test_a_dismissed_bot_approval_is_dropped(self):
        pr = _pr(
            reviews=[
                {"state": "DISMISSED", "body": "Automated approval for maintainer PR", "url": "rv1",
                 "submittedAt": "2026-09-20T10:00:00Z", "author": {"login": "github-actions", "__typename": "Bot"}},
            ]
        )  # fmt: skip
        node = pr["data"]["repository"]["pullRequest"]
        node["timelineItems"] = {
            "nodes": [{"previousReviewState": "APPROVED", "review": {"url": "rv1"}}]
        }
        self.assertEqual(crf.parse_github_pr(pr, set())["findings"], [])

    def test_the_opening_bots_follow_up_is_not_feedback(self):
        thread = {
            "comments": {
                "totalCount": 3,
                "nodes": [
                    _comment("coderabbitai", "Bot", "2026-09-20T10:00:00Z", "fix this"),
                    _comment("me", "User", "2026-09-20T10:05:00Z", "fixed in abc"),
                    _comment(
                        "coderabbitai", "Bot", "2026-09-20T10:06:00Z", "confirmed"
                    ),
                ],
            }
        }
        found = crf.parse_github_pr(_pr(threads=[thread]), set())["findings"]
        self.assertEqual([f["source"] for f in found], ["review-thread"])

    def test_a_refusal_is_a_report_a_long_review_is_not(self):
        refusal = crf.finding(
            "u",
            "review",
            "copilot",
            "bot",
            None,
            "Copilot was unable to review this pull request because the user reached their quota limit.",
        )
        long_one = crf.finding(
            "u",
            "review",
            "coderabbitai",
            "bot",
            None,
            "Actionable comments posted: 2. " + "x" * 700 + " rate limit",
        )
        self.assertEqual((refusal["report"], long_one["report"]), (True, False))  # fmt: skip

    def test_a_key_shaped_product_version_is_unresolved_not_absent(self):
        runner = mock.Mock(side_effect=AssertionError("must not fetch a guessed key"))
        result = crf.collect([crf.ticket_item("TYPO3-14", "linked")], None, run=runner)
        runner.assert_not_called()
        self.assertEqual(result["artefacts"][0]["status"], "unresolved")
        text = crf.render_text(result)
        self.assertIn("UNRESOLVED REF TYPO3-14", text)
        self.assertNotIn("NO SUCH", text)

    def test_truncated_changelog_and_thread_comments_are_named(self):
        raw = _fixture("normalized-feedback.json")
        raw["artefacts"][0]["truncated"] = ["changelog"]
        parsed = crf.contract.parse_document(raw)
        self.assertIn(
            "changelog", next(iter(parsed["artefacts"].values()))["truncated"]
        )
        thread = {
            "comments": {
                "totalCount": 150,
                "nodes": [_comment("x", "User", "2026-09-20T10:00:00Z", "a")],
            }
        }
        self.assertIn("reviewThreads.comments", crf.parse_github_pr(_pr(threads=[thread]), set())["truncated"])  # fmt: skip

    def test_installed_plugins_are_not_a_source_of_tracker_authority(self):
        with mock.patch.object(
            crf.Path, "home", side_effect=AssertionError("no discovery")
        ):
            runner = mock.Mock(side_effect=AssertionError("no hidden subprocess"))
            result = crf.collect(
                [crf.ticket_item("GH-160", "linked")], None, run=runner
            )
        runner.assert_not_called()
        self.assertEqual(result["artefacts"][0]["status"], "unresolved")

    def test_gitlab_host_with_a_scheme_is_compared_bare(self):
        self.assertEqual(
            crf.gitlab_hosts_from([], "https://git.example.org/"), ("git.example.org",)
        )


class CorroborationTest(unittest.TestCase):
    """A forge write counts when its output names the target (review round 3)."""

    def urls(self, pairs):
        data = dss.collect_artefacts(_transcript(pairs))
        return {a["url"]: a["origin"] for a in data["artefacts"]}, data

    def test_a_refused_call_ran_nothing(self):
        refused = "PreToolUse:Bash hook error: This body runs past five lines"
        urls, data = self.urls([({"command": "gh pr merge 3 -R o/r --merge"}, refused)])
        self.assertEqual((urls, data["unresolved_forge_commands"]), ({}, []))

    def test_a_failed_silent_call_is_not_guessed(self):
        failed = {"command": "gh pr merge 3 -R o/r --merge", "__error": True}
        urls, data = self.urls([(failed, "Exit code 1")])
        self.assertEqual((urls, len(data["unresolved_forge_commands"])), ({}, 1))

    def test_a_graphql_query_is_a_read_a_mutation_a_write(self):
        query = "gh api graphql -F owner=o -F repo=r -f query='query{repository{id}}'"
        mutation = "gh api graphql -f query='mutation{addPullRequestReviewThreadReply(input:{}){comment{url}}}'"
        printed = "https://github.com/o/r/pull/7#discussion_r1"
        q_urls, _ = self.urls([({"command": query}, printed)])
        m_urls, _ = self.urls([({"command": mutation}, printed)])
        self.assertEqual(q_urls, {"https://github.com/o/r/pull/7": "mentioned"})
        self.assertEqual(m_urls, {"https://github.com/o/r/pull/7": "acted"})

    def test_a_gitlab_work_item_is_an_issue(self):
        printed = "- Creating issue in g/p https://git.example.org/g/p/-/work_items/4"
        urls, _ = self.urls([({"command": "glab issue create -R g/p -t x"}, printed)])
        self.assertEqual(urls, {"https://git.example.org/g/p/-/issues/4": "created"})

    def test_owner_repo_hash_number_in_the_output(self):
        printed = 'Pull request o/r#124 is marked as "ready for review"'
        urls, _ = self.urls([({"command": "gh pr ready 124 --repo o/r"}, printed)])
        self.assertEqual(urls, {"https://github.com/o/r/pull/124": "acted"})

    def test_a_bare_number_needs_the_writes_own_repo(self):
        merged = "✓ Merged pull request #9 (title)"
        own, _ = self.urls([({"command": "gh pr merge 9 -R o/r --merge"}, merged)])
        # The `-R` belongs to another command in the call, not to the merge.
        other = "gh pr merge 9 --merge; gh pr view 1 -R x/y"
        foreign, data = self.urls([({"command": other}, merged)])
        self.assertEqual(own, {"https://github.com/o/r/pull/9": "acted"})
        self.assertEqual((foreign, len(data["unresolved_forge_commands"])), ({}, 1))

    def test_links_in_running_text_are_not_what_a_write_did(self):
        # Round 4: a PR body read after the write, a JSON answer, an error line.
        cmd = "gh pr ready 113 --repo o/r && gh pr view 107 --repo o/r --json body"
        printed = (
            '✓ Pull request o/r#113 is marked as "ready for review"\n'
            '{"body":"Fixes https://github.com/o/r/issues/104"}'
        )
        urls, _ = self.urls([({"command": cmd}, printed)])
        self.assertEqual(urls["https://github.com/o/r/pull/113"], "acted")
        self.assertEqual(urls["https://github.com/o/r/issues/104"], "mentioned")
        scanning = (
            "gh api -X PATCH repos/o/r/code-scanning/alerts/119 -f state=dismissed"
        )
        alert = '{"html_url": "https://github.com/ossf/scorecard/issues/1773"}'
        urls, data = self.urls([({"command": scanning}, alert)])
        self.assertEqual(
            urls, {"https://github.com/ossf/scorecard/issues/1773": "mentioned"}
        )
        self.assertEqual(data["unresolved_forge_commands"], [])

    def test_the_endpoint_beats_a_listing_printed_after_it(self):
        cmd = "gh api -X PUT repos/o/r/pulls/37/merge -f merge_method=merge; gh issue list -R o/r"
        urls, _ = self.urls([({"command": cmd}, "#33 open thing\n#28 other")])
        self.assertEqual(urls, {"https://github.com/o/r/pull/37": "acted"})

    def test_an_error_line_number_is_not_a_target(self):
        cmd = "glab mr merge 258 -R g/main --yes"
        out = "Exit code 1\nx #1: PUT https://git.example.org/api/v4/... 405"
        urls, _ = self.urls([({"command": cmd, "__error": True}, out)])
        self.assertEqual(urls, {})

    def test_a_silent_rest_write_is_named_by_its_endpoint(self):
        rest = "gh api -X PUT repos/o/r/pulls/5/merge -f merge_method=merge --silent"
        numeric = 'glab api "projects/3424/merge_requests/10/merge" --method PUT -f squash=false'
        urls, data = self.urls(
            [({"command": rest}, ""), ({"command": numeric}, "merged")]
        )
        self.assertEqual(urls, {"https://github.com/o/r/pull/5": "acted"})
        self.assertEqual(len(data["unresolved_forge_commands"]), 1)

    def test_a_jira_script_named_inside_a_commit_message_is_not_a_call(self):
        cmd = 'git commit -m "docs: jira-issue.py get NRS-9 example"'
        result = "[b 1a2b] docs: jira-issue.py get NRS-9"
        self.assertEqual(dss.command_reference_candidates(cmd, result), set())

    def test_a_create_beside_another_write(self):
        cmd = "gh pr create -R o/r --fill && gh pr comment 3 -R x/y --body hi"
        printed = "https://github.com/o/r/pull/2\nhttps://github.com/x/y/pull/3#issuecomment-1"
        urls, _ = self.urls([({"command": cmd}, printed)])
        self.assertEqual(
            urls,
            {
                "https://github.com/o/r/pull/2": "created",
                "https://github.com/x/y/pull/3": "acted",
            },
        )

    def test_a_refused_jira_call_quoting_its_key_names_no_ticket(self):
        cmd = "uv run jira-comment.py add NRS-9 -"
        refused = "PreToolUse:Bash hook error: [uv run jira-comment.py add NRS-9 -] lint failed"
        self.assertEqual(dss.command_reference_candidates(cmd, refused), set())

    def test_a_jira_call_that_failed_names_no_ticket(self):
        cmd = "uv run jira-comment.py add NRS-9 -"
        result = "Usage: jira-comment.py add [OPTIONS] ISSUE_KEY"
        self.assertEqual(dss.command_reference_candidates(cmd, result), set())


class ThirdRoundCollectorTest(unittest.TestCase):
    """Collector inputs from the third review round (dcf6bcf)."""

    def test_a_finding_about_limits_is_not_a_refusal(self):
        bodies = [
            "Consider adding a rate limit to this endpoint; it is unauthenticated.",
            "The quota limit check in line 42 is off by one.",
        ]
        reports = [
            crf.finding("u", "review", "b", "bot", None, b)["report"] for b in bodies
        ]
        self.assertEqual(reports, [False, False])
        copilot = (
            "Copilot was unable to review this pull request because the user who"
            " requested the review has reached their quota limit."
        )
        self.assertTrue(
            crf.finding("u", "review", "copilot", "bot", None, copilot)["report"]
        )

    def test_no_permission_is_a_read_failure_not_absent(self):
        url = "https://tracker.example/items/1"
        feedback = crf.contract.parse_document(
            {
                "version": 1,
                "artefacts": [
                    {
                        "url": url,
                        "status": "read_failed",
                        "error": "Issue does not exist or you do not have permission to see it.",
                    }
                ],
            }
        )
        result = crf.collect([crf.parse_ref(url)], None, external=feedback)
        record = result["artefacts"][0]
        self.assertEqual(record["status"], "read_failed")
        self.assertNotIn("absent", record)
        self.assertIn("NOT READ", crf.render_text(result))

    def test_an_issue_read_as_the_pr_already_read_is_not_read_twice(self):
        def runner(command):
            if any("issue(number" in part for part in command):
                raise RuntimeError(
                    "gh: Could not resolve to an Issue with the number of 1."
                )
            return _pr()

        items = [
            dss.artefact("github.com", "o/r", "pull", 1) | {"origin": "created"},
            dss.artefact("github.com", "o/r", "issues", 1) | {"origin": "acted"},
        ]
        result = crf.collect(items, None, run=runner)
        self.assertEqual(
            [a["url"] for a in result["artefacts"]], ["https://github.com/o/r/pull/1"]
        )

    def test_malformed_feedback_cannot_look_like_an_empty_success(self):
        with self.assertRaisesRegex(ValueError, "findings list"):
            crf.contract.parse_document(
                {
                    "version": 1,
                    "artefacts": [
                        {
                            "url": "https://tracker.example/items/1",
                            "status": "fetched",
                        }
                    ],
                }
            )

    def test_more_dismissals_than_read_is_named(self):
        pr = _pr()
        pr["data"]["repository"]["pullRequest"]["timelineItems"] = {
            "totalCount": 150,
            "pageInfo": {"hasNextPage": True},
            "nodes": [],
        }
        self.assertIn("timelineItems", crf.parse_github_pr(pr, set())["truncated"])


class FourthRoundTest(unittest.TestCase):
    """Inputs from the fourth review round (cbccd69)."""

    def urls(self, pairs):
        data = dss.collect_artefacts(_transcript(pairs))
        return {a["url"]: a["origin"] for a in data["artefacts"]}, data

    def test_a_refusal_without_the_prefix_ran_nothing(self):
        # The bare-reference gate echoes `#721`; `is_error` without `Exit code`.
        gate = "Bare references in a message you are about to send to people: #721."
        cmd = {
            "command": "gh issue comment 721 -R o/r --body-file c.md",
            "__error": True,
        }
        urls, data = self.urls([(cmd, gate)])
        self.assertEqual((urls, data["unresolved_forge_commands"]), ({}, []))
        jira = "uv run jira-comment.py add NRS-9999 -"
        self.assertEqual(
            dss.command_reference_candidates(jira, "lint: NRS-9999", True), set()
        )

    def test_a_failed_run_is_still_a_run(self):
        cmd = {"command": "gh pr merge 3 -R o/r --merge", "__error": True}
        _, data = self.urls([(cmd, "Exit code 1\nx Cannot perform merge action")])
        self.assertEqual(len(data["unresolved_forge_commands"]), 1)

    def test_an_apostrophe_in_a_heredoc_does_not_hide_the_next_command(self):
        cmd = (
            "cat > b.md <<'MD'\nthe runner's own check\nMD\n"
            "gh pr create -R o/r --body-file b.md"
        )
        urls, _ = self.urls([({"command": cmd}, "https://github.com/o/r/pull/194")])
        self.assertEqual(urls, {"https://github.com/o/r/pull/194": "created"})

    def test_error_output_behind_a_pipe_is_not_a_silent_success(self):
        cmds = [
            (
                "gh pr merge 202 -R o/r --merge 2>&1 | tail -2",
                "gh: Pull Request is still a draft (HTTP 405)",
            ),
            (
                "gh pr review 684 -R o/r --approve 2>&1 | tail -1",
                "GraphQL: Can not approve your own pull request",
            ),
            (
                "gh pr merge 5 -R o/r --merge",
                "Command running in background with ID: b1.",
            ),
        ]
        urls, data = self.urls([({"command": c}, r) for c, r in cmds])
        # The background run reports nothing, failure included; its own words
        # name its PR (#188). The two failures stay unresolved.
        self.assertEqual(
            (urls, data["unresolved_forge_commands"]),
            ({"https://github.com/o/r/pull/5": "acted"}, [c for c, _ in cmds[:2]]),
        )

    def test_a_create_counts_only_its_own_kind(self):
        cmd = "gh pr create -R o/r --fill"
        printed = "https://github.com/o/r/issues/169#issuecomment-1\nhttps://github.com/o/r/pull/170"
        urls, _ = self.urls([({"command": cmd}, printed)])
        self.assertEqual(urls["https://github.com/o/r/pull/170"], "created")
        self.assertEqual(urls["https://github.com/o/r/issues/169"], "mentioned")

    def test_rate_limited_in_a_finding_is_not_a_refusal(self):
        body = "The new /login handler is not rate-limited, so a client can brute-force it."
        self.assertFalse(crf.finding("u", "review", "b", "bot", None, body)["report"])

    def test_no_dismissals_on_a_long_timeline_is_not_truncated(self):
        pr = _pr()
        pr["data"]["repository"]["pullRequest"]["timelineItems"] = {
            # totalCount counts the whole timeline, not the dismissals.
            "totalCount": 13,
            "filteredCount": 0,
            "pageInfo": {"hasNextPage": False},
            "nodes": [],
        }
        self.assertNotIn("timelineItems", crf.parse_github_pr(pr, set())["truncated"])

    def test_a_write_without_a_number_takes_only_report_lines(self):
        cmd = "gh pr edit --add-label x; gh pr view --json body"
        printed = (
            "https://github.com/o/r/pull/7\n"
            '{"body":"see https://github.com/o/r/issues/104"}'
        )
        urls, _ = self.urls([({"command": cmd}, printed)])
        self.assertEqual(urls["https://github.com/o/r/pull/7"], "acted")
        self.assertEqual(urls["https://github.com/o/r/issues/104"], "mentioned")

    def test_a_write_takes_only_its_own_number(self):
        cmd = "gh pr ready 113 --repo o/r && gh pr view 107 --repo o/r --json url --jq .url"
        printed = (
            "✓ Pull request o/r#113 is marked as ready\nhttps://github.com/o/r/pull/107"
        )
        urls, _ = self.urls([({"command": cmd}, printed)])
        self.assertEqual(urls["https://github.com/o/r/pull/113"], "acted")
        self.assertEqual(urls["https://github.com/o/r/pull/107"], "mentioned")

    def test_a_write_takes_only_its_own_repository(self):
        cmd = "gh pr merge 5 -R o/r --merge && gh pr view 5 -R x/y --json url --jq .url"
        printed = "✓ Merged pull request o/r#5\nhttps://github.com/x/y/pull/5"
        urls, _ = self.urls([({"command": cmd}, printed)])
        self.assertEqual(urls["https://github.com/o/r/pull/5"], "acted")
        self.assertEqual(urls["https://github.com/x/y/pull/5"], "mentioned")

    def test_a_jira_call_after_a_heredoc_with_an_apostrophe(self):
        # Unmasked, the apostrophe in the heredoc and the quote in `echo 'done'`
        # would form one quoted span over the jira call.
        cmd = (
            "cat > c.txt <<'EOF'\nthe runner's note\nEOF\n"
            "uv run jira-comment.py add NRS-5 - < c.txt; echo 'all done'"
        )
        self.assertEqual(
            dss.command_reference_candidates(cmd, "Comment added to NRS-5"), {"NRS-5"}
        )

    def test_a_feedback_artifact_must_be_an_object(self):
        with self.assertRaisesRegex(ValueError, "object"):
            crf.contract.parse_document({"version": 1, "artefacts": [[]]})


class FifthRoundTest(unittest.TestCase):
    """Inputs from the fifth review round (f2a4784)."""

    def urls(self, pairs):
        data = dss.collect_artefacts(
            _transcript(
                pairs,
            ),
            gitlab_host="git.example.org",
        )
        return {a["url"]: a["origin"] for a in data["artefacts"]}, data

    def test_a_variable_in_the_path_is_unresolved_not_dropped(self):
        cmd = 'gh api -X PUT "repos/$R/pulls/29/merge" -f merge_method=merge'
        urls, data = self.urls([({"command": cmd}, "")])
        self.assertEqual((urls, len(data["unresolved_forge_commands"])), ({}, 1))
        printed = '{"sha":"1","merged":true}\nhttps://github.com/o/r/pull/29'
        urls, _ = self.urls([({"command": cmd}, printed)])
        self.assertEqual(urls, {"https://github.com/o/r/pull/29": "acted"})

    def test_a_glab_create_by_path(self):
        cmd = "glab api projects/g%2Fp/merge_requests -X POST -f title=x -f source_branch=b"
        printed = "https://git.example.org/g/p/-/merge_requests/21"
        urls, _ = self.urls([({"command": cmd}, printed)])
        self.assertEqual(urls, {printed: "created"})

    def test_a_numeric_project_create_is_unresolved(self):
        cmd = 'glab api "projects/907/issues" --method POST -f title=x'
        urls, data = self.urls([({"command": cmd}, '{"iid": 4}')])
        self.assertEqual((urls, len(data["unresolved_forge_commands"])), ({}, 1))

    def test_a_numeric_project_create_names_its_url(self):
        cmd = 'glab api "projects/907/issues" --method POST -f title=x'
        printed = (
            '{\n  "iid": 4,\n  "web_url": "https://git.example.org/g/p/-/issues/4"\n}'
        )
        urls, _ = self.urls([({"command": cmd}, printed)])
        self.assertEqual(urls, {"https://git.example.org/g/p/-/issues/4": "created"})

    def test_editing_a_comment_by_id(self):
        cmd = "gh api -X PATCH repos/o/r/issues/comments/99 -f body=x"
        printed = '{"id":99,"html_url":"https://github.com/o/r/pull/5#issuecomment-99","body":"x"}'
        urls, _ = self.urls([({"command": cmd}, printed)])
        self.assertEqual(urls, {"https://github.com/o/r/pull/5": "acted"})

    def test_several_creates_in_one_call(self):
        cmd = "gh issue create -R o/r -t a -b a; gh issue create -R o/r -t b -b b"
        printed = "https://github.com/o/r/issues/1\nhttps://github.com/o/r/issues/2"
        urls, _ = self.urls([({"command": cmd}, printed)])
        self.assertEqual(
            urls,
            {
                "https://github.com/o/r/issues/1": "created",
                "https://github.com/o/r/issues/2": "created",
            },
        )

    def test_a_refused_mcp_write_wrote_nothing(self):
        payload = {
            "__name": "mcp__github__merge_pull_request",
            "__error": True,
            "owner": "o",
            "repo": "r",
            "pullNumber": 117,
        }
        refusal = "Permission for this action was denied by the Claude Code auto mode classifier."
        urls, _ = self.urls([(payload, refusal)])
        self.assertEqual(urls, {})

    def test_a_gitlab_json_answer_names_its_web_url(self):
        cmd = "glab api projects/g%2Fp/issues -X POST -f title=x"
        printed = '{"iid":7,"web_url":"https://git.example.org/g/p/-/issues/7"}'
        urls, _ = self.urls([({"command": cmd}, printed)])
        self.assertEqual(urls, {"https://git.example.org/g/p/-/issues/7": "created"})

    def test_a_continued_line_is_one_command(self):
        cmd = 'glab api "projects/g%2Fp/merge_requests/434" --hostname git.example.org \\\n  --method PUT -f title=x'
        urls, _ = self.urls([({"command": cmd}, "")])
        self.assertEqual(
            urls, {"https://git.example.org/g/p/-/merge_requests/434": "acted"}
        )

    def test_cannot_in_a_body_is_not_a_failure(self):
        cmd = "gh api -X POST repos/o/r/pulls/5/requested_reviewers -f 'reviewers[]=x'"
        printed = '{"body":"This cannot happen twice"}'
        urls, _ = self.urls([({"command": cmd}, printed)])
        self.assertEqual(urls, {"https://github.com/o/r/pull/5": "acted"})

    def test_a_rest_write_in_quoted_text_is_not_a_call(self):
        cmd = 'echo "run gh api -X PUT repos/o/r/pulls/5/merge -f merge_method=merge"'
        urls, data = self.urls([({"command": cmd}, "")])
        self.assertEqual((urls, data["unresolved_forge_commands"]), ({}, []))


class SixthRoundTest(unittest.TestCase):
    """Inputs from the sixth review round (1e2b0cb)."""

    def urls(self, pairs):
        data = dss.collect_artefacts(_transcript(pairs), gitlab_host="git.example.org")
        return {a["url"]: a["origin"] for a in data["artefacts"]}, data

    def test_a_create_in_a_loop_takes_every_url(self):
        cmd = "for r in a b c; do gh pr create --repo netresearch/$r --fill; done"
        printed = (
            "https://github.com/netresearch/a/pull/1\n"
            "https://github.com/netresearch/b/pull/2\n"
            "https://github.com/netresearch/c/pull/3"
        )
        urls, _ = self.urls([({"command": cmd}, printed)])
        self.assertEqual(set(urls.values()), {"created"})
        self.assertEqual(len(urls), 3)

    def test_a_loop_word_in_quoted_text_is_not_a_loop(self):
        cmd = 'echo "for a in b do"; gh pr create -R o/r --fill; echo "done"'
        printed = "https://github.com/o/r/pull/2\nhttps://github.com/o/r/pull/9"
        urls, data = self.urls([({"command": cmd}, printed)])
        self.assertEqual(urls["https://github.com/o/r/pull/2"], "created")
        self.assertEqual(urls["https://github.com/o/r/pull/9"], "mentioned")
        # pull/9 is a report line no write claimed: the call is not complete.
        self.assertEqual(len(data["unresolved_forge_commands"]), 1)

    def test_an_unclaimed_report_line_makes_any_call_unresolved(self):
        cmd = "gh pr create -R o/r --fill && gh pr view 1 -R o/r --json url --jq .url"
        printed = "https://github.com/o/r/pull/2\nhttps://github.com/o/r/pull/1"
        urls, data = self.urls([({"command": cmd}, printed)])
        self.assertEqual(urls["https://github.com/o/r/pull/2"], "created")
        self.assertEqual(urls["https://github.com/o/r/pull/1"], "mentioned")
        self.assertEqual(len(data["unresolved_forge_commands"]), 1)

    def test_a_heredoc_script_the_call_runs_is_unresolved_not_dropped(self):
        cmd = "cat > x.sh <<'EOF'\nfor n in 3 4; do gh issue edit \"$n\" -R o/r --add-label x; done\nEOF\nbash x.sh"
        printed = "https://github.com/o/r/issues/3\nhttps://github.com/o/r/issues/4"
        urls, data = self.urls([({"command": cmd}, printed)])
        self.assertEqual(set(urls.values()), {"mentioned"})
        self.assertEqual(len(data["unresolved_forge_commands"]), 1)

    def test_graphql_after_a_colon_is_a_failure(self):
        cmd = 'gh pr review 684 -R o/r --approve; echo "exit=$?"'
        # The recorded line starts with "failed to"; this one only has the
        # mid-line "GraphQL:".
        printed = "review not created: GraphQL: Review Can not approve your own pull request\nexit=1"
        urls, data = self.urls([({"command": cmd}, printed)])
        self.assertEqual((urls, len(data["unresolved_forge_commands"])), ({}, 1))

    def test_an_x_line_is_a_failure(self):
        cmd = "gh pr merge 5 -R o/r --merge; echo done"
        urls, _ = self.urls(
            [({"command": cmd}, "X Pull request o/r#5 is not mergeable\ndone")]
        )
        self.assertEqual(urls, {})

    def test_several_rest_creates_in_one_call(self):
        cmd = "gh api repos/o/r/issues -X POST -f title=a; gh api repos/o/r/issues -X POST -f title=b"
        printed = "https://github.com/o/r/issues/1\nhttps://github.com/o/r/issues/2"
        urls, _ = self.urls([({"command": cmd}, printed)])
        self.assertEqual(
            urls,
            {
                "https://github.com/o/r/issues/1": "created",
                "https://github.com/o/r/issues/2": "created",
            },
        )

    def test_an_endpoint_in_a_variable_reads_the_report_line(self):
        cmd = 'gh api -X POST "$R/4061866425/replies" -f body=x --jq .html_url'
        printed = "https://github.com/o/r/pull/133#discussion_r9"
        urls, _ = self.urls([({"command": cmd}, printed)])
        self.assertEqual(urls, {"https://github.com/o/r/pull/133": "acted"})

    def test_the_rest_fallback_keeps_its_own_number(self):
        cmd = (
            'gh api -X POST "repos/$R/pulls/29/requested_reviewers" -f "reviewers[]=x"'
        )
        printed = "https://github.com/o/r/pull/29\nhttps://github.com/o/r/pull/30"
        urls, _ = self.urls([({"command": cmd}, printed)])
        self.assertEqual(urls["https://github.com/o/r/pull/29"], "acted")
        self.assertEqual(urls["https://github.com/o/r/pull/30"], "mentioned")

    def test_the_rest_fallback_keeps_its_own_kind_and_number(self):
        cmd = (
            "gh pr ready 87 -R o/r; "
            'gh api "repos/$1/pulls/$2/requested_reviewers" -X POST -f "reviewers[]=x"'
        )
        printed = '✓ Pull request o/r#87 is marked as "ready for review"'
        urls, _ = self.urls([({"command": cmd}, printed)])
        self.assertEqual(urls, {"https://github.com/o/r/pull/87": "acted"})

    def test_more_verbs_and_tools_write(self):
        pairs = [
            ({"command": "glab mr rebase 12 -R g/p"}, "✓ Rebase successful"),
            ({"command": "gh issue delete 9 -R o/r --yes"}, "✓ Deleted issue o/r#9"),
            (
                {
                    "__name": "mcp__github__request_copilot_review",
                    "owner": "o",
                    "repo": "r",
                    "pullNumber": 5,
                },
                "ok",
            ),
        ]
        urls, _ = self.urls(pairs)
        self.assertEqual(
            urls,
            {
                "https://git.example.org/g/p/-/merge_requests/12": "acted",
                "https://github.com/o/r/issues/9": "acted",
                "https://github.com/o/r/pull/5": "acted",
            },
        )

    def test_a_create_in_a_variable_project_is_a_create(self):
        cmd = 'for p in 1 2; do glab api "projects/$p/merge_requests" --method POST -f title=x; done'
        printed = "https://git.example.org/g/a/-/merge_requests/7\nhttps://git.example.org/g/b/-/merge_requests/8"
        urls, _ = self.urls([({"command": cmd}, printed)])
        self.assertEqual(set(urls.values()), {"created"})
        self.assertEqual(len(urls), 2)


class SeventhRoundTest(unittest.TestCase):
    """Inputs from the seventh review round (fc610d5)."""

    def urls(self, pairs):
        data = dss.collect_artefacts(_transcript(pairs), gitlab_host="git.example.org")
        return {a["url"]: a["origin"] for a in data["artefacts"]}, data

    def test_the_merge_wrapper_reports_its_writes(self):
        cmd = "pr-merge.sh -R o/r 150 --self-reviewed"
        printed = (
            "pr-merge: posted Self-review attestation for 1a2b3c4d5e6f on o/r#150\n"
            "pr-merge: o/r#150 merged (--merge)"
        )
        urls, data = self.urls([({"command": cmd}, printed)])
        self.assertEqual(urls, {"https://github.com/o/r/pull/150": "acted"})
        self.assertEqual(data["unresolved_forge_commands"], [])

    def test_the_merge_wrapper_that_wrote_nothing(self):
        shut = "pr-merge: not merging o/r#150 — request-review: no review on the current head"
        urls, data = self.urls([({"command": "pr-merge.sh -R o/r 150"}, shut)])
        self.assertEqual((urls, data["unresolved_forge_commands"]), ({}, []))
        urls, data = self.urls([({"command": "pr-merge.sh -R o/r 150"}, "")])
        self.assertEqual((urls, len(data["unresolved_forge_commands"])), ({}, 1))

    def test_a_status_line_of_the_same_pr_is_not_unclaimed(self):
        ready = '✓ Pull request o/r#682 is marked as "ready for review"'
        urls, data = self.urls([({"command": "gh pr ready 682 -R o/r"}, ready)])
        self.assertEqual(urls, {"https://github.com/o/r/pull/682": "acted"})
        self.assertEqual(data["unresolved_forge_commands"], [])
        urls, data = self.urls(
            [({"command": "glab mr rebase 12 -R g/p"}, "✓ Rebased g/p!12")]
        )
        self.assertEqual(
            urls, {"https://git.example.org/g/p/-/merge_requests/12": "acted"}
        )
        self.assertEqual(data["unresolved_forge_commands"], [])

    def test_a_quoted_number_names_the_artefact(self):
        # Code Mode's shell helper quotes every value it inserts.
        for number in ("'280'", '"280"'):
            with self.subTest(number=number):
                cmd = f"gh pr ready {number} --repo o/r"
                urls, data = self.urls([({"command": cmd}, "")])
                self.assertEqual(urls, {"https://github.com/o/r/pull/280": "acted"})
                self.assertEqual(data["unresolved_forge_commands"], [])
        for text in ("'280-fix'", "'280", "'280\""):
            with self.subTest(text=text):
                cmd = f"gh pr ready {text} --repo o/r"
                urls, _ = self.urls([({"command": cmd}, "")])
                self.assertEqual(urls, {})

    def test_an_edit_and_a_create_in_one_call(self):
        cmd = "gh pr edit 92 -R o/r --add-label x; gh pr create -R o/r --fill"
        printed = "https://github.com/o/r/pull/92\nhttps://github.com/o/r/pull/97"
        urls, _ = self.urls([({"command": cmd}, printed)])
        self.assertEqual(
            urls,
            {
                "https://github.com/o/r/pull/92": "acted",
                "https://github.com/o/r/pull/97": "created",
            },
        )

    def test_a_create_before_an_edit_in_one_call(self):
        cmd = "gh pr create -R o/r --fill; gh pr edit 92 -R o/r --add-label x"
        printed = "https://github.com/o/r/pull/92\nhttps://github.com/o/r/pull/97"
        urls, _ = self.urls([({"command": cmd}, printed)])
        self.assertEqual(
            urls,
            {
                "https://github.com/o/r/pull/92": "acted",
                "https://github.com/o/r/pull/97": "created",
            },
        )

    def test_a_script_printing_urls_in_running_text_is_unresolved(self):
        cmd = "cat > s.sh <<'EOF'\ngh pr merge 5 -R o/r --merge\nEOF\nbash s.sh"
        urls, data = self.urls(
            [({"command": cmd}, "o/r: https://github.com/o/r/pull/5 done")]
        )
        self.assertEqual(set(urls.values()), {"mentioned"})
        self.assertEqual(len(data["unresolved_forge_commands"]), 1)

    def test_a_loop_with_do_on_the_next_line(self):
        cmd = "for r in a b\ndo\n  gh pr create --repo netresearch/$r --fill\ndone"
        printed = "https://github.com/netresearch/a/pull/1\nhttps://github.com/netresearch/b/pull/2"
        urls, _ = self.urls([({"command": cmd}, printed)])
        self.assertEqual(set(urls.values()), {"created"})
        self.assertEqual(len(urls), 2)


class EighthRoundTest(unittest.TestCase):
    """Inputs from the eighth review round (190e282) and CodeRabbit on it."""

    def urls(self, pairs):
        data = dss.collect_artefacts(_transcript(pairs), gitlab_host="git.example.org")
        return {a["url"]: a["origin"] for a in data["artefacts"]}, data

    def test_a_nested_repository_is_kept_whole(self):
        cmd = "glab mr merge 73 -R support/typo3-11/app --yes"
        printed = "✓ Merged!\nhttps://git.example.org/support/typo3-11/app/-/merge_requests/73"
        urls, _ = self.urls([({"command": cmd}, printed)])
        self.assertEqual(
            urls,
            {
                "https://git.example.org/support/typo3-11/app/-/merge_requests/73": "acted"
            },
        )
        silent, _ = self.urls(
            [({"command": "glab mr note 5 -R group/sub/app -m x"}, "")]
        )
        self.assertEqual(
            silent,
            {"https://git.example.org/group/sub/app/-/merge_requests/5": "acted"},
        )

    def test_a_host_in_the_repository_is_the_host(self):
        cmd = "glab mr merge 4 -R git.example.org/ci-components/board --yes"
        printed = "https://git.example.org/ci-components/board/-/merge_requests/4"
        urls, _ = self.urls([({"command": cmd}, printed)])
        self.assertEqual(urls, {printed: "acted"})
        gh, _ = self.urls(
            [({"command": "gh pr merge 9 -R github.com/o/r --merge"}, "")]
        )
        self.assertEqual(gh, {"https://github.com/o/r/pull/9": "acted"})

    def test_no_guess_when_the_output_names_the_number_elsewhere(self):
        cmd = "glab mr merge 73 -R g/p --yes"
        printed = "https://git.example.org/other/proj/-/merge_requests/73"
        urls, data = self.urls([({"command": cmd}, printed)])
        self.assertNotIn("https://git.example.org/g/p/-/merge_requests/73", urls)
        self.assertEqual(len(data["unresolved_forge_commands"]), 1)

    def test_a_heredoc_script_the_call_runs_is_unresolved(self):
        for cmd in (
            'cat > "$S/mr.sh" <<\'EOF\'\nglab api "projects/$g%2Fboard/merge_requests/$iid/merge" -X PUT\nEOF\nbash "$S/mr.sh"',
            'python3 - <<\'PY\'\nimport subprocess\nsubprocess.run(["gh", "pr", "create", "--fill"])\nPY',
            "cat > $S/m.sh <<'EOF'\ngh pr merge 3 -R x/y\nEOF\nchmod +x $S/m.sh; $S/m.sh",
        ):
            with self.subTest(cmd=cmd[:30]):
                urls, data = self.urls([({"command": cmd}, "netresearch!36: merged")])
                self.assertEqual(
                    (urls, len(data["unresolved_forge_commands"])), ({}, 1)
                )

    def test_a_heredoc_written_only_as_a_document_is_not_unresolved(self):
        urls, data = self.urls(
            [({"command": "cat > doc.md <<'EOF'\nRun gh pr merge 3 -R x/y\nEOF"}, "")]
        )
        self.assertEqual((urls, data["unresolved_forge_commands"]), ({}, []))

    def test_get_inside_a_quoted_body_is_text(self):
        cmd = (
            "gh api graphql -f query='mutation($t:ID!,$b:String!){addPullRequestReviewThreadReply("
            "input:{pullRequestReviewThreadId:$t,body:$b}){comment{url}}}' -F t=X"
            " -f b='use -X GET for reads'"
        )
        urls, _ = self.urls(
            [({"command": cmd}, "https://github.com/o/r/pull/124#discussion_r1")]
        )
        self.assertEqual(urls, {"https://github.com/o/r/pull/124": "acted"})

    def test_a_rest_edit_before_a_create_keeps_its_url(self):
        cmd = "gh api -X PATCH repos/o/r/pulls/92 -f body=x; gh pr create -R o/r --fill"
        printed = '{"html_url":"https://github.com/o/r/pull/92"}\nhttps://github.com/o/r/pull/97'
        urls, _ = self.urls([({"command": cmd}, printed)])
        self.assertEqual(
            urls,
            {
                "https://github.com/o/r/pull/92": "acted",
                "https://github.com/o/r/pull/97": "created",
            },
        )

    def test_c_style_and_substitution_loops(self):
        for cmd in (
            "for ((i=1;i<=2;i++)); do gh pr create -R o/r --fill; done",
            "for r in $(echo a; echo b); do gh pr create -R o/r --fill; done",
        ):
            with self.subTest(cmd=cmd[:20]):
                printed = "https://github.com/o/r/pull/1\nhttps://github.com/o/r/pull/2"
                urls, _ = self.urls([({"command": cmd}, printed)])
                self.assertEqual(set(urls.values()), {"created"})

    def test_a_loop_head_full_of_substitutions_does_not_backtrack(self):
        # CodeQL py/redos on 3e701ea: overlapping regex head alternatives took
        # ~5 s here. The loop is now read from the parse tree (#130).
        started = time.perf_counter()
        self.assertFalse(dss._in_loop("for x " + "$()" * 26, 6))
        self.assertLess(time.perf_counter() - started, 1.0)
        # A lone `$` and `(` still belong to the head.
        cmd = "for f in $HOME (x) $(ls); do gh pr create -R o/r --fill; done"
        printed = "https://github.com/o/r/pull/1\nhttps://github.com/o/r/pull/2"
        urls, _ = self.urls([({"command": cmd}, printed)])
        self.assertEqual(set(urls.values()), {"created"})

    def test_already_queued_is_not_a_write(self):
        cmd = "gh pr merge 803 -R o/r --merge"
        urls, data = self.urls(
            [({"command": cmd}, "! Pull request o/r#803 is already queued to merge")]
        )
        self.assertEqual((urls, data["unresolved_forge_commands"]), ({}, []))
        # The line names only its own PR: the other merge in the call stands.
        cmd = "gh pr merge 803 -R o/r --merge; gh pr merge 9 -R o/r --merge"
        printed = "! Pull request o/r#803 is already queued to merge\n✓ Merged pull request o/r#9"
        urls, _ = self.urls([({"command": cmd}, printed)])
        self.assertEqual(urls, {"https://github.com/o/r/pull/9": "acted"})

    def test_already_queued_counts_for_the_named_repository(self):
        printed = "! Pull request a/r#280 is already queued to merge"
        silent = "gh pr merge {n} -R b/r >/dev/null 2>&1"
        for n in ("280", "'280'"):
            with self.subTest(number=n):
                cmd = f"gh pr merge {n} -R a/r --auto; " + silent.format(n=n)
                urls, data = self.urls([({"command": cmd}, printed)])
                self.assertEqual(urls, {})
                self.assertEqual(len(data["unresolved_forge_commands"]), 1)
        # Without -R the report is the write's own.
        for cmd in ("gh pr merge 280 --auto", "gh pr merge 280 -R A/R --auto"):
            with self.subTest(command=cmd):
                urls, data = self.urls([({"command": cmd}, printed)])
                self.assertEqual((urls, data["unresolved_forge_commands"]), ({}, []))

    def test_a_create_keeps_its_url_when_a_rest_call_names_it_too(self):
        cmd = (
            "gh pr create -R o/r --fill; gh api repos/o/r/pulls/164/requested_reviewers"
            " -X POST -f 'reviewers[]=x' --silent"
        )
        urls, data = self.urls([({"command": cmd}, "https://github.com/o/r/pull/164")])
        self.assertEqual(urls, {"https://github.com/o/r/pull/164": "created"})
        self.assertEqual(data["unresolved_forge_commands"], [])

    def test_a_heredoc_that_cannot_run_a_command_is_text(self):
        for cmd in (
            (
                "python3 - <<'PY'\nbody = 'Run gh pr merge 3 -R x/y first.'\n"
                "open('b.md', 'w').write(body)\nPY"
            ),
            "cat > bump.sh <<'EOS'\ngh pr merge 3 -R x/y\nEOS",
            "cat > b.md <<'EOF'\nbash b.md\ngh pr merge 3 -R x/y\nEOF\ngrep -c . b.md",
        ):
            with self.subTest(cmd=cmd[:20]):
                urls, data = self.urls([({"command": cmd}, "")])
                self.assertEqual((urls, data["unresolved_forge_commands"]), ({}, []))

    def test_a_dry_run_of_the_wrapper_writes_nothing(self):
        urls, data = self.urls(
            [({"command": "pr-merge.sh -R o/r 5 --dry-run"}, "gh pr merge 5 --merge")]
        )
        self.assertEqual((urls, data["unresolved_forge_commands"]), ({}, []))

    def test_more_mcp_writes(self):
        payload = {
            "__name": "mcp__github__sub_issue_write",
            "owner": "o",
            "repo": "r",
            "issue_number": 3,
        }
        urls, _ = self.urls([(payload, "ok")])
        self.assertEqual(urls, {"https://github.com/o/r/issues/3": "acted"})


class NinthRoundTest(unittest.TestCase):
    """Inputs from the ninth review round (eb63b53)."""

    def urls(self, pairs, host="git.example.org"):
        data = dss.collect_artefacts(_transcript(pairs), gitlab_host=host)
        return {a["url"]: a["origin"] for a in data["artefacts"]}, data

    def test_a_dry_run_elsewhere_keeps_the_wrapper_merge(self):
        for cmd in (
            "pr-merge.sh -R o/r 5 && git push --dry-run origin main",
            "pr-merge.sh -R o/r 5 --dry-run && pr-merge.sh -R o/r 5",
        ):
            with self.subTest(cmd=cmd):
                urls, _ = self.urls([({"command": cmd}, "pr-merge: o/r#5 merged (x)")])
                self.assertEqual(urls, {"https://github.com/o/r/pull/5": "acted"})

    def test_every_way_to_write_and_run_a_script_is_unresolved(self):
        for cmd in (
            "cat > x.sh <<'EOF'\ngh pr merge 5 -R o/r --merge\nEOF\nchmod +x x.sh && ./x.sh",
            "cat <<'EOF' > /tmp/x.sh\ngh pr merge 5 -R o/r --merge\nEOF\nbash /tmp/x.sh",
            "tee x.sh <<'EOF' >/dev/null\ngh pr merge 5 -R o/r --merge\nEOF\nsh x.sh",
            (
                "python3 -c 'import subprocess; "
                'subprocess.run(["gh", "pr", "merge", "5", "-R", "o/r"])\''
            ),
        ):
            with self.subTest(cmd=cmd[:30]):
                urls, data = self.urls([({"command": cmd}, "")])
                self.assertEqual(
                    (urls, len(data["unresolved_forge_commands"])), ({}, 1)
                )

    def test_an_interpreter_name_in_a_title_is_text(self):
        cmd = (
            'gh pr create -R o/r --title "fix: bash completion" --body "$(cat <<\'EOF\'\n'
            'After merge run gh pr merge 7 -R o/r.\nEOF\n)"'
        )
        urls, data = self.urls([({"command": cmd}, "https://github.com/o/r/pull/9")])
        self.assertEqual(urls, {"https://github.com/o/r/pull/9": "created"})
        self.assertEqual(data["unresolved_forge_commands"], [])

    def test_an_unknown_host_in_the_repository_names_no_url(self):
        for cmd, printed in (
            ("glab mr update 5 -R https://gitlab.com/g/p --label x", ""),
            ("glab mr approve 5 -R gitlab.com/g/p", "✓ Approved merge request !5"),
        ):
            with self.subTest(cmd=cmd):
                urls, data = self.urls(
                    [({"command": cmd}, printed)], "git.netresearch.de"
                )
                self.assertEqual(
                    (urls, len(data["unresolved_forge_commands"])), ({}, 1)
                )

    def test_a_rest_call_printing_its_url_keeps_it_from_a_create(self):
        cmd = (
            "gh api -X PATCH repos/o/r/pulls/5 -f title=x --jq .html_url;"
            " gh pr create -R o/r --title t --body b"
        )
        printed = "https://github.com/o/r/pull/5\nhttps://github.com/o/r/pull/6"
        urls, data = self.urls([({"command": cmd}, printed)])
        self.assertEqual(
            urls,
            {
                "https://github.com/o/r/pull/5": "acted",
                "https://github.com/o/r/pull/6": "created",
            },
        )
        self.assertEqual(data["unresolved_forge_commands"], [])

    def test_a_script_that_may_only_read_is_still_unresolved(self):
        # Deliberate: a lost write costs more than a false UNRESOLVED line, and
        # a list call can hide its verb (`base + ['close', …]`).
        for cmd in (
            (
                "python3 - <<'PY'\nimport subprocess\n"
                "print(subprocess.run(['gh', 'pr', 'view', '5', '--json', 'url']).stdout)\nPY"
            ),
            "python3 -c \"import subprocess; subprocess.run(['gh','api','rate_limit'])\"",
            "cat > x.sh <<'EOF'\necho hi\nEOF\nbash x.sh; gh pr comment 5 -R o/r --body 'use gh pr merge'",
        ):
            with self.subTest(cmd=cmd[:30]):
                _, data = self.urls([({"command": cmd}, "")])
                self.assertEqual(len(data["unresolved_forge_commands"]), 1)

    def test_text_that_no_program_runs_leaves_the_call_resolved(self):
        cases = (
            # a JSON parser beside a write quoted in a body
            (
                (
                    'gh pr comment 5 -R o/r --body "run gh pr merge 5 -R o/r"; '
                    "gh api repos/o/r/pulls/5 | python3 -c \"import json,sys; print(json.load(sys.stdin)['url'])\""
                ),
                "https://github.com/o/r/pull/5#c1",
                {"https://github.com/o/r/pull/5": "acted"},
            ),
            # a PR body written to a file and handed to gh
            (
                (
                    "cat > pr.md <<'EOF'\nThen run gh pr merge 5 -R o/r.\nEOF\n"
                    "gh pr create -R o/r --title t --body-file pr.md"
                ),
                "https://github.com/o/r/pull/9",
                {"https://github.com/o/r/pull/9": "created"},
            ),
        )
        for cmd, printed, expected in cases:
            with self.subTest(cmd=cmd[:30]):
                urls, data = self.urls([({"command": cmd}, printed)])
                self.assertEqual(
                    (urls, data["unresolved_forge_commands"]), (expected, [])
                )

    def test_a_list_form_api_write_counts(self):
        cmd = (
            "python3 - <<'PY'\nimport subprocess\n"
            "subprocess.run(['gh', 'api', '-X', 'PATCH', 'repos/o/r/pulls/5', '-f', 'title=x'])\nPY"
        )
        urls, data = self.urls([({"command": cmd}, "")])
        self.assertEqual((urls, len(data["unresolved_forge_commands"])), ({}, 1))


WRITE = "gh api -X PATCH repos/o/r/pulls/5 -f state=closed --silent"
SCRIPT = f"cat > /tmp/x.sh <<'EOF'\n{WRITE}\nEOF\n"


class TenthRoundTest(unittest.TestCase):
    """Inputs from the tenth review round (055a0f1), as the reviewer ran them."""

    def urls(self, pairs, host="git.example.org"):
        data = dss.collect_artefacts(_transcript(pairs), gitlab_host=host)
        return {a["url"]: a["origin"] for a in data["artefacts"]}, data

    def assert_unresolved(self, commands):
        for cmd in commands:
            with self.subTest(cmd=cmd[-40:]):
                urls, data = self.urls([({"command": cmd}, "")])
                self.assertEqual(
                    (urls, len(data["unresolved_forge_commands"])), ({}, 1)
                )

    def test_a_script_run_from_another_program_is_unresolved(self):
        self.assert_unresolved(
            (
                SCRIPT + "bash <<'EOF'\n/tmp/x.sh\nEOF",
                SCRIPT + "python3 - <<'PY'\nimport subprocess\n"
                "subprocess.run(['bash', '/tmp/x.sh'], check=True)\nPY",
                f"CMD='{WRITE}'\nbash <<EOF\n$CMD\nEOF",
            )
        )

    def test_a_single_quoted_shell_program_reads_as_its_commands(self):
        # The shape of a real call (2026-12-02), project renamed: bash expands
        # nothing in single quotes, so the wrapper adds nothing to the write.
        note = "bash -c 'cd /home/x && glab mr note 254 --repo g/p -m hi'"
        out = "https://git.example.org/g/p/-/merge_requests/254#note_1"
        urls, data = self.urls([({"command": note}, out)])
        self.assertEqual(
            urls,
            {"https://git.example.org/g/p/-/merge_requests/254": "acted"},
        )
        self.assertEqual(data["unresolved_forge_commands"], [])
        for flags in ("-c", "-lc", "-xc"):
            for shell in ("bash", "sh", "/bin/bash"):
                cmd = f"{shell} {flags} '{WRITE}'"
                with self.subTest(cmd=cmd[:12]):
                    self.assertEqual(
                        self.urls([({"command": cmd}, "")]),
                        self.urls([({"command": WRITE}, "")]),
                    )

    def test_a_folded_heredoc_in_a_shell_program_keeps_the_rule(self):
        # Review of 9def1d4: the program reads like the same commands given
        # directly, also after a backslash-newline in a quoted heredoc.
        program = (
            'cat <<"EOF" > n.md\nline \\\nmore\nEOF\ngh pr comment 5 -R o/r -F n.md'
        )
        for cmd in (f"bash -c '{program}'", program):
            with self.subTest(cmd=cmd[:8]):
                urls, data = self.urls([({"command": cmd}, "")])
                self.assertEqual(
                    (urls, len(data["unresolved_forge_commands"])), ({}, 1)
                )

    def test_a_script_given_a_dash_c_string_is_not_its_program(self):
        # Review of 9def1d4: deploy.sh gets `-c` and the string as arguments;
        # the string is no program the call runs, so its write is not attributed.
        urls, _data = self.urls([({"command": f"bash ./deploy.sh -c '{WRITE}'"}, "")])
        self.assertEqual(urls, {})

    def test_an_option_value_needs_an_option_that_takes_one(self):
        # Review of 08e0a6b: `-i src` is no shell option with a value.
        for text in ("grep bash -i src -c x ", "rg sh -t py -c foo "):
            with self.subTest(text=text):
                self.assertIsNone(dss.INLINE_PROGRAM_RE.search(text))

    def test_a_shell_program_that_runs_more_stays_unresolved(self):
        # CodeRabbit on e5e75d7: a quoted nested shell, and a name built by
        # a command substitution that runs a write of its own.
        curl = "curl -X POST https://t.example/api/issues -o /dev/null"
        named = f"$({curl}; printf /bin)/bash -c 'true'"
        for head in ('"/bin/bash"', '"$SHELL"', "sudo bash", "env bash"):
            nested = f"bash -c '{head} -c \"{WRITE}\"'"
            with self.subTest(head=head):
                _urls, data = self.urls([({"command": nested}, "")])
                self.assertEqual(len(data["unresolved_forge_commands"]), 1)
        _urls, data = self.urls([({"command": named}, "")])
        self.assertEqual(
            data["unresolved_forge_commands"],
            ["curl -X POST https://t.example/api/issues"],
        )

    def test_a_trailing_comment_is_nothing_beside_the_shell(self):
        cmd = f"bash -c '{WRITE}'  # note"
        self.assertEqual(
            self.urls([({"command": cmd}, "")]),
            self.urls([({"command": WRITE}, "")]),
        )

    def test_a_run_of_long_options_is_read_in_linear_time(self):
        # Review of 20ae4cf: an option token with two readings made 22 options
        # take 0.65 s and every further two quadruple it.
        started = time.monotonic()
        self.assertIsNone(dss.INLINE_PROGRAM_RE.search("bash " + "--aa " * 26 + "x"))
        self.assertLess(time.monotonic() - started, 1.0)

    def test_a_curl_write_as_a_shell_program_is_listed(self):
        cmd = "bash -c 'curl -X POST https://tracker.example/api/issues -d x'"
        _urls, data = self.urls([({"command": cmd}, "")])
        self.assertEqual(
            data["unresolved_forge_commands"],
            ["curl -X POST https://tracker.example/api/issues"],
        )

    def test_a_shell_program_with_anything_beside_it_stays_unresolved(self):
        self.assert_unresolved(
            (
                f"bash -c '{WRITE}' > /tmp/out",
                f"bash -c '{WRITE}' | tee /tmp/out",
                f"X=1 bash -c '{WRITE}'",
                f"bash -c 'true'; bash -c '{WRITE}'",
                # Review of 9def1d4: `-n` (nothing runs), and arguments after
                # the program.
                f"bash -n -c '{WRITE}'",
                # Review of af68acf: `-e` and `-u` may stop before the write, and a
                # long option before `-c` hid the program from the older rule too.
                f"bash -ec 'false; {WRITE}'",
                f"bash -uc 'echo $NOPE; {WRITE}'",
                f"bash --login -c '{WRITE}'",
                f"bash --norc -c '{WRITE}'",
                f"bash -o pipefail -c '{WRITE}'",
                # Review of 20ae4cf: option values with `/` or `~`, and a terminator.
                f"bash --rcfile /tmp/rc -c '{WRITE}'",
                f"bash --init-file ~/.rc -c '{WRITE}'",
                f"bash -c '{WRITE}' &",
                f"bash -c '{WRITE}';",
                f"bash -o pipefail -O extglob --init-file x -c '{WRITE}'",
                f"bash -c '{WRITE}' _ 5",
            )
        )

    def test_list_form_writes_the_verb_check_missed(self):
        head = "python3 - <<'PY'\nimport subprocess\n"
        self.assert_unresolved(
            (
                head
                + 'subprocess.run(["gh", "api", "--method=PATCH", "repos/o/r/pulls/5",'
                ' "--raw-field=state=closed"], check=True)\nPY',
                head + "subprocess.run(['gh', 'api', 'repos/o/r/issues/5',"
                " '--raw-field=state=closed', '--silent'])\nPY",
                head + "base = ['gh', 'pr']\nfor n in (5, 6):\n"
                "    subprocess.run(base + ['close', str(n), '-R', 'o/r'])\nPY",
                head + "for verb in ('close',):\n"
                '    subprocess.run(["gh", "pr", verb, "5", "-R", "o/r"])\nPY',
            )
        )

    def test_inline_program_flags(self):
        self.assert_unresolved(
            (
                f'bash -c "{WRITE}"',
                f'node -e \'cp.spawnSync("sh", ["-c", "{WRITE}"])\'',
                f"perl -e 'system(\"{WRITE}\")'",
            )
        )

    def test_every_way_to_run_or_write_a_script_file(self):
        runs = (
            "bash -x /tmp/x.sh",
            "bash -eu /tmp/x.sh",
            "sh -e /tmp/x.sh 5",
            "timeout 60 /tmp/x.sh",
            "env GH_TOKEN=x bash /tmp/x.sh",
            "GH_TOKEN=x bash /tmp/x.sh",
            "time bash /tmp/x.sh",
            "! bash /tmp/x.sh",
            "if bash /tmp/x.sh; then echo ok; fi",
            "{ bash /tmp/x.sh; }",
            "bash -c /tmp/x.sh",
        )
        self.assert_unresolved([SCRIPT + run for run in runs])
        self.assert_unresolved(
            (
                f"cat >> /tmp/x.sh <<'EOF'\n{WRITE}\nEOF\nbash /tmp/x.sh",
                f"cat <<EOF | tee /tmp/x.sh\n{WRITE}\nEOF\nbash /tmp/x.sh",
            )
        )

    def test_an_issue_endpoint_claims_the_pull_url_it_prints(self):
        for printed in (
            "https://github.com/o/r/pull/5",
            "https://github.com/o/r/pull/5#issuecomment-123",
        ):
            with self.subTest(printed=printed):
                cmd = (
                    "gh api -X PATCH repos/o/r/issues/5 -f title=x --jq .html_url"
                    " && gh pr create -R o/r --title t --body b"
                )
                urls, data = self.urls(
                    [({"command": cmd}, f"{printed}\nhttps://github.com/o/r/pull/7\n")]
                )
                self.assertEqual(
                    {u: o for u, o in urls.items() if o != "mentioned"},
                    {
                        "https://github.com/o/r/issues/5": "acted",
                        "https://github.com/o/r/pull/7": "created",
                    },
                )
                self.assertEqual(data["unresolved_forge_commands"], [])

    def test_a_dotted_gitlab_group_is_a_group(self):
        urls, data = self.urls(
            [({"command": "glab mr merge 5 -R some.group/sub/proj"}, "✓ Merged !5")]
        )
        self.assertEqual(
            urls,
            {"https://git.example.org/some.group/sub/proj/-/merge_requests/5": "acted"},
        )
        self.assertEqual(data["unresolved_forge_commands"], [])


class EleventhRoundTest(unittest.TestCase):
    """Inputs from the eleventh review round (56a0ded), found in stored transcripts."""

    def urls(self, pairs):
        data = dss.collect_artefacts(_transcript(pairs), gitlab_host="git.example.org")
        return {a["url"]: a["origin"] for a in data["artefacts"]}, data

    def test_a_write_in_a_substitution_inside_quotes_runs(self):
        # Copied shape: a Monitor loop polling `pr-merge.sh` inside `echo "#865: $(…)"`.
        # The echo prefix keeps its report off the start of the line: unresolved.
        cmd = 'echo "#5: $(pr-merge.sh -R o/r 5 --self-reviewed 2>&1 | tail -1)"'
        urls, data = self.urls(
            [({"command": cmd}, "#5: pr-merge: o/r#5 queued (--merge)")]
        )
        self.assertEqual((urls, len(data["unresolved_forge_commands"])), ({}, 1))
        cmd = 'echo "#5: $(gh pr merge 5 -R o/r --merge 2>&1 | tail -1)"'
        urls, _ = self.urls([({"command": cmd}, "")])
        self.assertEqual(urls, {"https://github.com/o/r/pull/5": "acted"})
        # The text around the substitution stays text.
        cmd = 'gh pr comment 5 -R o/r --body "Run gh pr merge 6 -R o/r after $(date)."'
        urls, _ = self.urls([({"command": cmd}, "https://github.com/o/r/pull/5#c1")])
        self.assertEqual(urls, {"https://github.com/o/r/pull/5": "acted"})

    def test_every_background_wording_is_no_success(self):
        for printed in (
            "Command running in background with ID: b1.",
            (
                "Command did not complete within its 120s timeout and was moved to the"
                " background (ID: b2)."
            ),
            "Monitor started (task b3, timeout 1800000ms).",
        ):
            with self.subTest(printed=printed[:30]):
                # A numbered write names its target in its words, wherever its
                # output went (#188); one by branch names it only in its output.
                urls, data = self.urls(
                    [({"command": "gh pr merge 5 -R o/r --merge"}, printed)]
                )
                self.assertEqual(
                    (urls, data["unresolved_forge_commands"]),
                    ({"https://github.com/o/r/pull/5": "acted"}, []),
                )
                urls, data = self.urls(
                    [({"command": "gh pr merge x -R o/r --merge"}, printed)]
                )
                self.assertEqual(
                    (urls, len(data["unresolved_forge_commands"])), ({}, 1)
                )

    def test_a_glab_merge_refused_by_the_api_is_no_success(self):
        printed = (
            "All attempts fail: #1: PUT https://git.example.org/api/v4/projects/g%2Fp/"
            "merge_requests/71/merge: 422 {message: Branch cannot be merged}\nEXIT: 1"
        )
        urls, _ = self.urls([({"command": "glab mr merge 71 -R g/p --yes"}, printed)])
        self.assertNotIn("https://git.example.org/g/p/-/merge_requests/71", urls)

    def test_the_wrapper_inside_a_script_the_call_runs_is_unresolved(self):
        cmd = "cat > m.sh <<'SH'\npr-merge.sh -R o/r 5\nSH\nbash m.sh"
        for printed in ("", "o/r  #5  pr-merge: o/r#5 merged"):
            with self.subTest(printed=printed):
                urls, data = self.urls([({"command": cmd}, printed)])
                self.assertEqual(
                    (urls, len(data["unresolved_forge_commands"])), ({}, 1)
                )


class TwelfthRoundTest(unittest.TestCase):
    """Inputs from the twelfth review round (9896fd3)."""

    def urls(self, pairs):
        data = dss.collect_artefacts(_transcript(pairs), gitlab_host="git.example.org")
        return {a["url"]: a["origin"] for a in data["artefacts"]}, data

    def test_a_merge_github_refused_in_a_json_body_is_no_success(self):
        # Copied from a stored transcript: `| head -3` cut the `(HTTP 405)` line.
        cmd = "gh api repos/o/r/pulls/795/merge -X PUT -f merge_method=merge 2>&1 | head -3"
        for printed in (
            # as recorded: both signs
            (
                '{"message":"Repository rule violations found","status":"405"}'
                "gh: Repository rule violations found\n  795: OPEN -"
            ),
            # each sign alone
            '{"message":"Repository rule violations found","status":"405"}\n  795: OPEN -',
            (
                '{"message":"Repository rule violations found"}gh: Repository rule'
                " violations found\n  795: OPEN -"
            ),
        ):
            with self.subTest(printed=printed[-40:]):
                urls, data = self.urls([({"command": cmd}, printed)])
                self.assertEqual(
                    (urls, len(data["unresolved_forge_commands"])), ({}, 1)
                )

    def test_a_get_inside_a_substitution_is_not_the_writes_method(self):
        cmd = (
            "gh api -X POST repos/o/r/issues/5/comments"
            ' -f body="state: $(gh api repos/o/r/pulls/5 -X GET --jq .state)"'
        )
        printed = '{"html_url":"https://github.com/o/r/issues/5#issuecomment-1"}'
        urls, _ = self.urls([({"command": cmd}, printed)])
        self.assertEqual(urls, {"https://github.com/o/r/issues/5": "acted"})

    def test_a_read_inside_a_substitution_stays_a_read(self):
        # Round 13 on a5052ae: blanking every `$(…)` also blanked the read's own GET.
        for cmd in (
            "N=$(gh api -X GET repos/o/r/issues/9/comments -f per_page=100 --jq length)",
            'echo "count: $(gh api -X GET repos/o/r/pulls/5/comments -f per_page=100 --jq length)"',
            "N=$(gh api repos/o/r/issues/8/comments -f per_page=100 -X GET --jq length)",
            "N=$(gh api repos/o/r/issues/7 -F per_page=1 --method GET --jq .state)",
            # Round 14 on 5313764: a `|` or `;` inside a field's `$(…)` cut the
            # segment before the read's own GET.
            "gh api repos/o/r/issues/8/comments -f per_page=$(echo 100 | tr -d ' ') -X GET",
            "gh api repos/o/r/issues/7 -F per_page=$(printf 1 | cat) --method GET",
            'gh api repos/o/r/issues/8/comments -f since="$(date -u +%F; true)" -X GET',
            "N=$(gh api repos/o/r/issues/8/comments -f per_page=$(echo 100 | cat) -X GET --jq length)",
        ):
            with self.subTest(cmd=cmd[:40]):
                urls, data = self.urls([({"command": cmd}, "")])
                self.assertEqual((urls, data["unresolved_forge_commands"]), ({}, []))
        # A real write inside a substitution still counts.
        cmd = "X=$(gh api repos/o/r/pulls/5/requested_reviewers -f 'reviewers[]=bob')"
        urls, _ = self.urls([({"command": cmd}, "")])
        self.assertEqual(urls, {"https://github.com/o/r/pull/5": "acted"})

    def test_text_inside_a_substitution_or_after_an_escape_stays_text(self):
        for cmd in (
            "gh pr comment 5 -R o/r --body \"Note: $(printf 'Run gh pr merge 6 -R o/r after CI')\"",
            'gh pr comment 5 -R o/r --body "Run \\$(gh pr merge 6 -R o/r) after CI"',
        ):
            with self.subTest(cmd=cmd[30:60]):
                urls, _ = self.urls(
                    [({"command": cmd}, "https://github.com/o/r/pull/5#issuecomment-1")]
                )
                self.assertEqual(urls, {"https://github.com/o/r/pull/5": "acted"})


class FifteenthRoundTest(unittest.TestCase):
    """Inputs from the fifteenth review round (496d0bd)."""

    def urls(self, pairs):
        data = dss.collect_artefacts(_transcript(pairs), gitlab_host="git.example.org")
        return {a["url"]: a["origin"] for a in data["artefacts"]}, data

    CMD = (
        "gh api repos/o/r/pulls/118/requested_reviewers -X POST"
        ' -f "reviewers[]=copilot-pull-request-reviewer[bot]" >/dev/null 2>&1'
        ' && echo "copilot angefragt" || echo "copilot-anfrage fehlgeschlagen"'
    )

    def test_the_failure_echo_of_the_call_is_no_success(self):
        # Copied from a stored transcript: the `||` branch ran, nothing was written.
        urls, data = self.urls(
            [({"command": self.CMD}, "copilot-anfrage fehlgeschlagen")]
        )
        self.assertEqual((urls, len(data["unresolved_forge_commands"])), ({}, 1))

    def test_the_success_echo_keeps_the_write(self):
        # The success message alone, or beside the failure one (a loop where
        # one pass wrote): at least one write happened.
        for printed in (
            "copilot angefragt",
            "copilot-anfrage fehlgeschlagen\ncopilot angefragt",
        ):
            with self.subTest(printed=printed):
                urls, data = self.urls([({"command": self.CMD}, printed)])
                self.assertEqual(urls, {"https://github.com/o/r/pull/118": "acted"})
                self.assertEqual(data["unresolved_forge_commands"], [])


class SixteenthRoundTest(unittest.TestCase):
    """Inputs from the sixteenth review round (9793a57)."""

    WRITE = (
        "gh api repos/o/r/pulls/118/requested_reviewers -X POST"
        ' -f "reviewers[]=copilot-pull-request-reviewer[bot]" >/dev/null 2>&1'
    )

    def urls(self, pairs):
        data = dss.collect_artefacts(_transcript(pairs), gitlab_host="git.example.org")
        return {a["url"]: a["origin"] for a in data["artefacts"]}, data

    def test_every_spelling_of_the_failure_echo(self):
        for tail, printed in (
            (
                ' && echo "  copilot angefragt" || echo "  copilot-anfrage fehlgeschlagen"',
                "  copilot-anfrage fehlgeschlagen",
            ),
            (
                " && echo copilot angefragt || echo copilot-anfrage fehlgeschlagen",
                "copilot-anfrage fehlgeschlagen",
            ),
            (' && echo -e "ok" || echo -e "fehlgeschlagen"', "fehlgeschlagen"),
            (
                ' && echo "ok" || { echo "copilot-anfrage fehlgeschlagen"; }',
                "copilot-anfrage fehlgeschlagen",
            ),
        ):
            with self.subTest(tail=tail[:30]):
                urls, data = self.urls([({"command": self.WRITE + tail}, printed)])
                self.assertEqual(
                    (urls, len(data["unresolved_forge_commands"])), ({}, 1)
                )

    def test_a_success_echo_with_flags_is_recognised(self):
        # Both messages (a loop where one pass wrote): the write stands.
        tail = ' && echo -e "ok" || echo -e "fehlgeschlagen"'
        urls, data = self.urls([({"command": self.WRITE + tail}, "fehlgeschlagen\nok")])
        self.assertEqual(urls, {"https://github.com/o/r/pull/118": "acted"})
        self.assertEqual(data["unresolved_forge_commands"], [])

    def test_another_commands_echo_pair_says_nothing_about_the_write(self):
        # Copied shape from a stored transcript: an unrelated `test -f` pair.
        cmd = (
            'test -f "$F" && echo "  noch da" || echo "  entfernt (Kopie im Scratchpad)"; '
            + self.WRITE
        )
        urls, data = self.urls([({"command": cmd}, "  entfernt (Kopie im Scratchpad)")])
        self.assertEqual(urls, {"https://github.com/o/r/pull/118": "acted"})
        self.assertEqual(data["unresolved_forge_commands"], [])


class SeventeenthRoundTest(unittest.TestCase):
    """Inputs from the seventeenth review round (c009c9d)."""

    def urls(self, pairs):
        data = dss.collect_artefacts(_transcript(pairs), gitlab_host="git.example.org")
        return {a["url"]: a["origin"] for a in data["artefacts"]}, data

    def test_a_separator_inside_an_argument_keeps_the_echo_pair(self):
        tail = ' && echo "ok" || echo "fehlgeschlagen"'
        for cmd in (
            "gh api repos/o/r/pulls/118/requested_reviewers -X POST"
            ' -f "reviewers[]=a;b" >/dev/null 2>&1' + tail,
            'gh api repos/o/r/issues/118/comments -f body="done; see log"'
            " >/dev/null 2>&1" + tail,
            "gh api repos/o/r/issues/118/comments -f body='a | b' >/dev/null" + tail,
            'gh api repos/o/r/issues/118/comments -f body="$(cat x.md | head -3)"'
            " >/dev/null 2>&1" + tail,
            "gh api repos/o/r/issues/118/comments -f body=$(cat x.md | head -3)"
            " >/dev/null 2>&1" + tail,
            'gh pr merge 118 -R o/r --merge --body "x; y"' + tail,
            "gh pr merge 118 -R o/r --merge --subject 'a | b'" + tail,
        ):
            with self.subTest(cmd=cmd[:50]):
                urls, data = self.urls([({"command": cmd}, "fehlgeschlagen")])
                self.assertEqual(
                    (urls, len(data["unresolved_forge_commands"])), ({}, 1)
                )

    def test_a_redirected_failure_message(self):
        cmd = (
            "gh api repos/o/r/pulls/118/requested_reviewers -X POST -f 'reviewers[]=x'"
            " >/dev/null 2>&1 && echo ok || echo fehlgeschlagen >&2"
        )
        urls, data = self.urls([({"command": cmd}, "fehlgeschlagen")])
        self.assertEqual((urls, len(data["unresolved_forge_commands"])), ({}, 1))
        urls, data = self.urls([({"command": cmd}, "ok")])
        self.assertEqual(urls, {"https://github.com/o/r/pull/118": "acted"})
        # A redirected success message: the pair is still read.
        cmd = cmd.replace("echo ok ||", "echo ok >&2 ||")
        urls, data = self.urls([({"command": cmd}, "fehlgeschlagen")])
        self.assertEqual((urls, len(data["unresolved_forge_commands"])), ({}, 1))


class EighteenthRoundTest(unittest.TestCase):
    """Inputs from the eighteenth review round (eb8c9b9)."""

    def urls(self, pairs):
        data = dss.collect_artefacts(_transcript(pairs), gitlab_host="git.example.org")
        return {a["url"]: a["origin"] for a in data["artefacts"]}, data

    def test_a_greater_than_inside_a_quoted_message_is_text(self):
        for tail, printed in (
            (' && echo "merged -> done" || echo "merge -> failed"', "merge -> failed"),
            (" && echo 'ok' || echo 'fehler: exit > 0'", "fehler: exit > 0"),
            # a quoted message with its own redirection behind the quote
            (' && echo "ok" >&2 || echo "merge -> failed" >&2', "merge -> failed"),
        ):
            with self.subTest(tail=tail):
                cmd = "gh pr merge 5 -R o/r --merge" + tail
                urls, data = self.urls([({"command": cmd}, printed)])
                self.assertEqual(
                    (urls, len(data["unresolved_forge_commands"])), ({}, 1)
                )


class ShellParserTest(unittest.TestCase):
    """The shell structure read from tree-sitter-bash (#130)."""

    def urls(self, pairs):
        data = dss.collect_artefacts(_transcript(pairs), gitlab_host="git.example.org")
        return {a["url"]: a["origin"] for a in data["artefacts"]}, data

    def test_non_ascii_text_before_a_write_keeps_positions(self):
        # Tree offsets are bytes; "ä" and "✓" take two and three.
        cmd = 'echo "Prüfung läuft ✓ äöü"; gh pr merge 5 -R o/r --merge'
        urls, _ = self.urls([({"command": cmd}, "✓ Merged pull request o/r#5")])
        self.assertEqual(urls, {"https://github.com/o/r/pull/5": "acted"})
        cmd = 'gh pr comment 5 -R o/r --body "Überprüfung ✓: gh pr merge 6 -R o/r"'
        urls, _ = self.urls([({"command": cmd}, "https://github.com/o/r/pull/5#c1")])
        self.assertEqual(urls, {"https://github.com/o/r/pull/5": "acted"})

    def test_two_lines_the_grammar_glues_together_are_unresolved(self):
        # tree-sitter-bash 0.25.1 reads `… | head` and the next `a | b` line as
        # one command without an ERROR node; 111 stored commands have the shape.
        cmd = (
            "gh pr view 5 -R o/r --json state | jq . | head\n"
            "gh pr merge 5 -R o/r --merge 2>&1 | tail -3"
        )
        self.assertTrue(dss._shell(cmd).misparsed)
        _, data = self.urls([({"command": cmd}, "✓ Merged pull request o/r#5")])
        self.assertEqual(len(data["unresolved_forge_commands"]), 1)
        # Control: two ordinary lines, and a backslash continuation, read whole.
        ordinary = "gh pr view 5 -R o/r\ngh pr merge 5 -R o/r --merge"
        self.assertFalse(dss._shell(ordinary).misparsed)
        self.assertFalse(dss._shell("gh pr merge 5 \\\n  -R o/r --merge").misparsed)

    def test_a_substitution_in_an_unquoted_heredoc_body_is_code(self):
        cmd = "cat > x.md <<EOF\nmerged: $(gh pr merge 5 -R o/r --merge)\nEOF"
        write = dss.FORGE_WRITE_RE.search(cmd)
        self.assertFalse(dss._is_text(cmd, write))
        quoted = "cat > x.md <<'EOF'\nmerged: $(gh pr merge 5 -R o/r --merge)\nEOF"
        self.assertTrue(dss._is_text(quoted, dss.FORGE_WRITE_RE.search(quoted)))

    def test_an_ansi_c_body_keeps_the_echo_pair_readable(self):
        # CodeRabbit on 6f05551: blanking `$'…'` from its `'` left a stray quote.
        for cmd in (
            "gh pr comment 5 -R o/r --body $'a b\\nc' && echo ok || echo failed",
            'gh pr comment 5 -R o/r --body $"a b c" && echo ok || echo failed',
        ):
            with self.subTest(cmd=cmd[30:45]):
                urls, data = self.urls([({"command": cmd}, "failed")])
                self.assertEqual(
                    (urls, len(data["unresolved_forge_commands"])), ({}, 1)
                )

    def test_a_quoted_script_path_stays_a_command(self):
        # A quoted word without a space is a path, not a text: blanking it
        # would hide the wrapper call.
        cmd = 'bash "$GW/scripts/pr-merge.sh" -R o/r 5 --self-reviewed'
        urls, _ = self.urls([({"command": cmd}, "pr-merge: o/r#5 merged (--merge)")])
        self.assertEqual(urls, {"https://github.com/o/r/pull/5": "acted"})

    def test_the_loop_body_counts_the_condition_does_not(self):
        cmd = "while gh pr create -R o/r --fill; do gh pr ready 5 -R o/r; done"
        self.assertFalse(dss._in_loop(cmd, cmd.index("gh pr create")))
        self.assertTrue(dss._in_loop(cmd, cmd.index("gh pr ready")))


class UnresolvedSurfacedTest(unittest.TestCase):
    def test_the_collector_lists_unresolved_writes(self):
        transcript = _transcript([({"command": "gh pr merge --merge"}, "")])
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = crf.main(["x", "--transcript-file", str(transcript)])
        self.assertEqual(code, 0)
        self.assertIn("UNRESOLVED gh pr merge --merge", out.getvalue())
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            crf.main(
                ["x", "--transcript-file", str(transcript), "--output-format", "json"]
            )
        self.assertEqual(
            json.loads(out.getvalue())["unresolved_forge_commands"],
            ["gh pr merge --merge"],
        )


class HttpWriteUnresolvedTest(unittest.TestCase):
    """An outward HTTP write through curl is listed as unresolved with its
    method and URL (#214): it may have created a ticket in a tracker the
    collector does not read, so silence there is not "no feedback"."""

    # Built from parts so the repository's own secret scanner does not
    # report the made-up value.
    PLANTED = "a1b2c3" + "d4e5f6" * 3 + "a1b2c3"

    def unresolved(self, cmd, result="", error=False):
        payload = {"command": cmd}
        if error:
            payload["__error"] = True
        data = dss.collect_artefacts(_transcript([(payload, result)]))
        return data["unresolved_forge_commands"]

    def test_a_tracker_post_is_listed_with_its_url_and_no_secret(self):
        # The shape that went unseen: an issue created with a POST that
        # printed its id, the key in a header and in the query string.
        body = json.dumps({"issue": {"subject": "x" * 400, "project_id": 3}})
        cmd = (
            f"curl -s -X POST -H 'Content-Type: application/json' "
            f"-H 'X-Tracker-API-Key: {self.PLANTED}' -d '{body}' "
            f"'https://tracker.example.org/issues.json?key={self.PLANTED}'"
        )
        result = '{"issue":{"id":111323}}'
        transcript = _transcript([({"command": cmd}, result)])
        line = "curl -X POST https://tracker.example.org/issues.json"
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = crf.main(["x", "--transcript-file", str(transcript)])
        self.assertEqual(code, 0)
        self.assertIn(f"UNRESOLVED {line}", out.getvalue())
        self.assertNotIn(self.PLANTED, out.getvalue())
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            crf.main(
                ["x", "--transcript-file", str(transcript), "--output-format", "json"]
            )
        self.assertNotIn(self.PLANTED, out.getvalue())
        data = json.loads(out.getvalue())
        self.assertEqual(data["unresolved_forge_commands"], [line])
        self.assertFalse(data["complete"])

    def test_each_write_form_names_method_and_url(self):
        cases = {
            "curl -d a=1 https://t.example.org/x": "POST https://t.example.org/x",
            "curl -dx https://t.example.org/x": "POST https://t.example.org/x",
            "curl --json '{}' https://t.example.org/x": "POST https://t.example.org/x",
            "curl -F f=@a.txt https://t.example.org/x": "POST https://t.example.org/x",
            "curl -XPUT https://t.example.org/x": "PUT https://t.example.org/x",
            "curl -T a.txt https://t.example.org/x": "PUT https://t.example.org/x",
            "curl --request patch https://t.example.org/x": (
                "PATCH https://t.example.org/x"
            ),
            'curl -X DELETE "$API/issues/5"': "DELETE $API/issues/5",
            "curl -X POST --url https://t.example.org/x": "POST https://t.example.org/x",
            "/usr/bin/curl -X POST https://u:pw@t.example.org:8443/x#a": (
                "POST https://t.example.org:8443/x"
            ),
            "curl -sf -X POST https://t.example.org/x | jq .id": (
                "POST https://t.example.org/x"
            ),
            "curl -X POST \\\n  -d a=1 \\\n  https://t.example.org/x": (
                "POST https://t.example.org/x"
            ),
        }
        for cmd, want in cases.items():
            with self.subTest(cmd=cmd):
                self.assertEqual(self.unresolved(cmd), [f"curl -X {want}"])

    def test_reads_and_texts_are_not_writes(self):
        for cmd in (
            "curl -s https://t.example.org/issues.json",
            "curl -G -d q=1 https://t.example.org/search",
            "curl -X GET -d q=1 https://t.example.org/search",
            "curl -I https://t.example.org/x",
            "curl -X POST http://localhost:8080/hook",
            "curl -d a=1 http://127.0.0.1:9000/x",
            "cat > n.md <<'E'\ncurl -X POST https://t.example.org/x\nE",
            'echo "curl -X POST https://t.example.org/x"',
            "grep -n 'curl -X POST' notes.md",
        ):
            with self.subTest(cmd=cmd):
                self.assertEqual(self.unresolved(cmd), [])

    def test_a_forge_cli_write_is_not_an_http_write(self):
        # `gh api -X POST` names its target in the endpoint; only curl is
        # listed by method and URL.
        cmd = "gh api -X POST repos/o/r/issues/5/comments -f body=x"
        result = '{"html_url": "https://github.com/o/r/issues/5#issuecomment-1"}'
        self.assertEqual(self.unresolved(cmd, result), [])

    def test_a_refused_call_ran_nothing(self):
        cmd = "curl -X POST https://t.example.org/x"
        refusal = "PreToolUse:Bash hook error: denied"
        self.assertEqual(self.unresolved(cmd, refusal, error=True), [])
        # Control: a curl that ran and failed may still have written.
        self.assertEqual(
            self.unresolved(cmd, "Exit code 22\ncurl: (22) 500", error=True),
            ["curl -X POST https://t.example.org/x"],
        )


class ArtifactTabTest(unittest.TestCase):
    """A link to a tab of a PR or MR names that PR or MR (adversarial review)."""

    def test_a_tab_url_is_read_natively_under_its_artifact_url(self):
        cases = {
            "https://github.com/netresearch/retro-skill/pull/1/files": (
                "github",
                "https://github.com/netresearch/retro-skill/pull/1",
            ),
            "https://github.com/o/r/pull/7/commits/": (
                "github",
                "https://github.com/o/r/pull/7",
            ),
            "https://git.example.org/g/p/-/merge_requests/3/diffs": (
                "gitlab",
                "https://git.example.org/g/p/-/merge_requests/3",
            ),
        }
        for ref, (forge, url) in cases.items():
            with self.subTest(ref=ref):
                item = crf.parse_ref(ref)
                self.assertEqual((item["forge"], item["url"]), (forge, url))

    def test_a_lookalike_path_on_another_host_stays_external(self):
        ref = "https://tracker.example/browse/pull/5/files"
        item = crf.parse_ref(ref)
        self.assertEqual((item["forge"], item["url"]), ("external", ref))

    def test_a_feedback_file_cannot_supply_a_pr_through_its_tab_url(self):
        tab = "https://github.com/netresearch/retro-skill/pull/1/files"
        external = {"artefacts": {tab: {}}}
        self.assertEqual(crf.native_urls_supplied(external), [tab])

    def test_a_supplied_value_that_is_no_artifact_url_is_named(self):
        # feedback-contract canonicalizes every artifact URL and binding; one
        # that is no URL is the caller's error, reported as such.
        external = {"artefacts": {"not a url": {}}, "references": {}}
        unresolved = {"forge": "unresolved", "key": "K", "context": "C"}
        calls = {
            "native_urls_supplied": lambda: crf.native_urls_supplied(external),
            "collect": lambda: crf.collect([], None, external=external),
            "_resolved": lambda: crf._resolved(
                dict(unresolved, origin="named"), {("K", "C"): "not a url"}
            ),
        }
        for name, call in calls.items():
            with self.subTest(name), self.assertRaisesRegex(ValueError, "not a url"):
                call()


class PrListTest(unittest.TestCase):
    """--pr-list: PRs a script opened, which the transcript never shows."""

    PR = "https://github.com/netresearch/retro-skill/pull/122"
    HOSTS = ("--gitlab-host", "git.example.org")

    def _file(self, *lines: str) -> Path:
        path = Path(TMP.name) / f"opened{next(_COUNTER)}.jsonl"
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return path

    def _main(self, *argv: str):
        """(exit code, JSON result or None, stderr, commands run)."""
        calls = []

        def fake(command, **_):
            calls.append(command)
            if command[:3] == ["gh", "api", "graphql"] and "number=122" in command:
                raw = json.dumps(_fixture("github-pr-retro-skill-122.json"))
                return subprocess.CompletedProcess(command, 0, raw, "")
            return subprocess.CompletedProcess(command, 1, "", "HTTP 404: Not Found")

        out, err = io.StringIO(), io.StringIO()
        with (
            mock.patch.object(crf.subprocess, "run", side_effect=fake),
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(err),
        ):
            code = crf.main(["x", *argv, *self.HOSTS, "--output-format", "json"])
        result = json.loads(out.getvalue()) if out.getvalue() else None
        return code, result, err.getvalue(), calls

    def test_both_line_forms_are_accepted(self):
        opened = (
            '{"repo": "matrix-skill", "id": 163, "host": "github.com",'
            ' "url": "https://github.com/netresearch/matrix-skill/pull/163"}'
        )
        path = self._file(
            self.PR,
            "",
            opened,
            "https://git.example.org/g/p/-/merge_requests/3",
        )
        items = crf.load_pr_list([path], ("git.example.org",))
        self.assertEqual(
            [(i["forge"], i["url"], i["origin"]) for i in items],
            [
                ("github", self.PR, "listed"),
                (
                    "github",
                    "https://github.com/netresearch/matrix-skill/pull/163",
                    "listed",
                ),
                (
                    "gitlab",
                    "https://git.example.org/g/p/-/merge_requests/3",
                    "listed",
                ),
            ],
        )

    def test_a_listed_pr_is_read_and_marked_listed(self):
        _, result, _, calls = self._main("--pr-list", str(self._file(self.PR)))
        pr = next(a for a in result["artefacts"] if a["url"] == self.PR)
        self.assertEqual((pr["origin"], pr["fetched"]), ("listed", True))
        self.assertGreater(pr["findings"], 0)
        self.assertEqual(sum("number=122" in c for c in calls), 1)

    def test_a_pr_the_transcript_names_is_read_once_under_its_own_origin(self):
        transcript = _transcript(
            [({"command": "gh pr create -R netresearch/retro-skill --fill"}, self.PR)]
        )
        _, result, _, calls = self._main(
            "--transcript-file",
            str(transcript),
            "--since",
            "2026-01-01T00:00:00Z",
            "--pr-list",
            str(self._file(self.PR + "?notification_referrer_id=1", self.PR)),
        )
        own = [a for a in result["artefacts"] if a["url"] == self.PR]
        self.assertEqual([a["origin"] for a in own], ["created"])
        self.assertEqual(sum("number=122" in c for c in calls), 1)

    def test_a_line_that_names_no_pr_or_mr_is_refused(self):
        for line in (
            "https://github.com/netresearch/retro-skill/issues/5",
            "https://git.example.org/g/p/-/issues/5",
            "https://jira.example.org/browse/OPS-901",
            "NRS-12",
            '{"repo": "retro-skill", "id": 122}',
            '{"url": ',
        ):
            with self.subTest(line=line), self.assertRaises(ValueError):
                crf.load_pr_list([self._file(line)], ("git.example.org",))

    def test_a_gitlab_host_outside_the_allowlist_is_refused(self):
        path = self._file("https://git.elsewhere.org/g/p/-/merge_requests/3")
        with self.assertRaisesRegex(ValueError, "git.elsewhere.org not allowed"):
            crf.load_pr_list([path], ("git.example.org",))

    def test_an_invalid_line_stops_the_run_before_any_network_call(self):
        path = self._file(self.PR, "https://github.com/o/r/issues/5")
        code, result, err, calls = self._main("--pr-list", str(path))
        self.assertEqual((code, result, calls), (2, None, []))
        self.assertIn(f"{path}:2", err)

    def test_a_refused_since_is_quoted_with_credentials_masked(self):
        token = "glpat-" + "q6" * 12
        err = io.StringIO()
        with (
            contextlib.redirect_stderr(err),
            self.assertRaises(SystemExit) as exit_,
        ):
            crf.main(["x", "--pr-list", "unused", "--since", f"token={token}"])
        self.assertEqual(exit_.exception.code, 2)
        self.assertNotIn(token, err.getvalue())
        self.assertIn("[REDACTED]", err.getvalue())

    def test_an_argparse_error_is_quoted_with_credentials_masked(self):
        token = "glpat-" + "q7" * 12
        err = io.StringIO()
        with (
            contextlib.redirect_stderr(err),
            self.assertRaises(SystemExit) as exit_,
        ):
            crf.main(["x", "--pr-list", "unused", "--output-format", token])
        self.assertEqual(exit_.exception.code, 2)
        self.assertNotIn(token, err.getvalue())
        self.assertIn("[REDACTED]", err.getvalue())

    def test_a_refused_line_is_quoted_with_credentials_masked(self):
        token = "glpat-" + "q5" * 12
        path = self._file(f"https://example.org/notes?private_token={token}")
        code, _, err, _ = self._main("--pr-list", str(path))
        self.assertEqual(code, 2)
        self.assertNotIn(token, err)
        self.assertIn("[REDACTED]", err)


class MainTest(unittest.TestCase):
    def test_an_unparsable_since_is_an_error(self):
        with (
            self.assertRaises(SystemExit) as caught,
            contextlib.redirect_stderr(io.StringIO()),
        ):
            crf.main(["x", "--ref", "NRS-1", "--since", "21.09.2026"])
        self.assertEqual(caught.exception.code, 2)


class DecodeTest(unittest.TestCase):
    def test_paginated_arrays(self):
        self.assertEqual(crf._decode_stream("[1,2]\n[3]"), [[1, 2], [3]])
        self.assertEqual(crf._flatten([[1, 2], [3]]), [1, 2, 3])
        self.assertEqual(crf._decode_stream('{"a": 1}'), {"a": 1})

    def test_jira_offset_without_colon(self):
        self.assertEqual(
            crf.parse_time("2026-09-17T09:15:11.286+0000"),
            datetime(2026, 9, 17, 9, 15, 11, 286000, tzinfo=UTC),
        )


class GlabTokenScopeTest(unittest.TestCase):
    """A token from the environment reaches glab only for the host it names."""

    TOKENS: typing.ClassVar[dict[str, str]] = {
        "GITLAB_TOKEN": "a",
        "GITLAB_ACCESS_TOKEN": "b",
        "OAUTH_TOKEN": "c",
        "CI_JOB_TOKEN": "d",
    }

    def _env(self, host, **extra):
        command = ["glab", "api", "user", "--hostname", host]
        return crf.glab_env(command, {**self.TOKENS, "PATH": "/bin", **extra})

    def test_token_variables_go_to_the_host_gitlab_host_names(self):
        env = self._env("git.example.org", GITLAB_HOST="https://git.example.org/")
        for name in ("GITLAB_TOKEN", "GITLAB_ACCESS_TOKEN", "OAUTH_TOKEN"):
            self.assertEqual(env.get(name), self.TOKENS[name])

    def test_token_variables_do_not_go_to_another_host(self):
        env = self._env("gitlab.com", GITLAB_HOST="git.example.org")
        for name in self.TOKENS:
            self.assertNotIn(name, env)
        self.assertEqual(env["PATH"], "/bin")

    def test_glab_host_variables_are_read_in_glabs_order(self):
        for extra in (
            {"GITLAB_URI": "https://git.example.org/"},
            {"GL_HOST": "git.example.org"},
            {"GITLAB_HOST": "git.example.org", "GL_HOST": "gitlab.com"},
        ):
            with self.subTest(extra=extra):
                self.assertEqual(
                    self._env("git.example.org", **extra)["GITLAB_TOKEN"], "a"
                )
                self.assertNotIn("GITLAB_TOKEN", self._env("gitlab.com", **extra))

    def test_without_gitlab_host_no_token_variable_is_passed(self):
        env = self._env("gitlab.com")
        for name in self.TOKENS:
            self.assertNotIn(name, env)

    def test_job_token_goes_only_to_the_ci_server(self):
        self.assertEqual(
            self._env("git.example.org", CI_SERVER_FQDN="git.example.org")[
                "CI_JOB_TOKEN"
            ],
            "d",
        )
        self.assertNotIn(
            "CI_JOB_TOKEN", self._env("gitlab.com", CI_SERVER_FQDN="git.example.org")
        )

    def test_other_commands_keep_their_environment(self):
        env = crf.glab_env(["gh", "api", "user"], dict(self.TOKENS))
        self.assertEqual(env, self.TOKENS)

    def test_default_runner_passes_the_scoped_environment(self):
        completed = subprocess.CompletedProcess([], 0, stdout="{}", stderr="")
        with (
            mock.patch.dict(
                crf.os.environ,
                {"GITLAB_TOKEN": "t", "GITLAB_HOST": "git.example.org"},
            ),
            mock.patch.object(crf.subprocess, "run", return_value=completed) as run,
        ):
            crf.default_runner(["glab", "api", "user", "--hostname", "gitlab.com"])
            crf.default_runner(["glab", "api", "user", "--hostname", "git.example.org"])
        first, second = (call.kwargs["env"] for call in run.call_args_list)
        self.assertNotIn("GITLAB_TOKEN", first)
        self.assertEqual(second["GITLAB_TOKEN"], "t")


class CollectorMaskingTest(unittest.TestCase):
    """Text from a forge is printed with credentials masked."""

    TOKEN = "glpat-" + "x1" * 12

    def test_finding_body_is_masked(self):
        found = crf.finding("u", "review", "alice", "human", None, f"use {self.TOKEN}")
        self.assertNotIn(self.TOKEN, found["body"])
        self.assertIn("[REDACTED]", found["body"])

    def test_error_of_an_unread_artefact_is_masked(self):
        entry = crf._unread({"url": "u"}, "read_failed", f"RuntimeError: {self.TOKEN}")
        self.assertNotIn(self.TOKEN, entry["error"])

    def test_the_agents_last_reply_in_a_thread_is_masked(self):
        thread = {
            "path": "a.py",
            "line": 3,
            "isResolved": True,
            "comments": {
                "totalCount": 2,
                "nodes": [
                    {
                        "author": {"login": "coderabbitai", "__typename": "Bot"},
                        "createdAt": "2026-09-20T10:00:00Z",
                        "body": "fix this",
                        "url": "u1",
                    },
                    {
                        "author": {"login": "me", "__typename": "User"},
                        "createdAt": "2026-09-20T10:05:00Z",
                        "body": f"done, rotated {self.TOKEN}",
                        "url": "u2",
                    },
                ],
            },
        }
        empty = {"totalCount": 0, "nodes": []}
        raw = {
            "data": {
                "viewer": {"login": "me"},
                "repository": {
                    "pullRequest": {
                        "url": "https://github.com/o/r/pull/1",
                        "title": "t",
                        "headRefName": "b",
                        "reviewThreads": {"totalCount": 1, "nodes": [thread]},
                        "reviews": empty,
                        "comments": empty,
                        "commits": empty,
                        "closingIssuesReferences": empty,
                    }
                },
            }
        }
        parsed = crf.parse_github_pr(raw, {"me"})
        self.assertNotIn(self.TOKEN, json.dumps(parsed))
        self.assertIn("[REDACTED]", parsed["findings"][0]["last_self_reply"])

    def test_supplied_feedback_text_is_masked(self):
        raw = _fixture("normalized-feedback.json")
        raw["artefacts"][0]["title"] = f"Rotate {self.TOKEN}"
        raw["artefacts"][0]["findings"][0]["body"] = f"the old key was {self.TOKEN}"
        feedback = crf.contract.parse_document(raw)
        url = next(iter(feedback["artefacts"]))
        result = crf.collect([crf.parse_ref(url)], None, external=feedback)
        self.assertNotIn(self.TOKEN, json.dumps(result))
        self.assertIn("[REDACTED]", result["artefacts"][0]["title"])

    def test_every_supplied_field_is_masked(self):
        """A --feedback-file field is free text whatever its name."""
        raw = _fixture("normalized-feedback.json")
        artefact = raw["artefacts"][0]
        artefact["url"] += f"?private_token={self.TOKEN}"
        artefact["state"] = f"state {self.TOKEN}"
        artefact["references"] = [
            {"ref": f"ref {self.TOKEN}", "context": f"context {self.TOKEN}"}
        ]
        # The agent's own comments are not reported; change someone else's.
        finding = next(f for f in artefact["findings"] if f["author_class"] != "self")
        for key in ("source", "author", "path", "commit_after"):
            finding[key] = f"{key} {self.TOKEN}"
        feedback = crf.contract.parse_document(raw)
        url = next(iter(feedback["artefacts"]))
        result = crf.collect([crf.parse_ref(url)], None, external=feedback)
        self.assertNotIn(self.TOKEN, json.dumps(result))
        (changed,) = [
            f for f in result["findings"] if f["source"] == "source [REDACTED]"
        ]
        self.assertEqual(changed["path"], "path [REDACTED]")
        self.assertEqual(result["artefacts"][0]["state"], "state [REDACTED]")

    def test_title_is_masked(self):
        raw = _fixture("gitlab-mr.json")
        raw["item"]["title"] = f"OPS-901: rotate {self.TOKEN}"
        parsed = crf.parse_gitlab(raw, set())
        self.assertNotIn(self.TOKEN, parsed["title"])
        self.assertEqual(parsed["tickets"], ["OPS-901"])
        self.assertIsNone(crf._mask_opt(None))


class ReviewThreadWriteTest(unittest.TestCase):
    """A GraphQL write that names a review thread only by its node id."""

    # Copied from the session that prompted this (jujutsu-workflow-skill#41).
    RESOLVE = (
        "gh api graphql -f query='mutation{resolveReviewThread(input:"
        '{threadId:"PRRT_kwDOTCREl86s5FYp"}){thread{isResolved}}}\''
        " --jq .data.resolveReviewThread.thread.isResolved"
    )
    THREAD = "PRRT_kwDOTCREl86s5FYp"
    PR = "https://github.com/netresearch/jujutsu-workflow-skill/pull/41"
    ALIASED = (
        "gh api graphql -f query='mutation{a:resolveReviewThread(input:"
        '{threadId:"PRRT_kwDOTCREl86tpde_"}){thread{isResolved}} '
        'b:resolveReviewThread(input:{threadId:"PRRT_kwDOTCREl86tpdfC"})'
        "{thread{isResolved}}}' --jq '.data'"
    )
    RATE_LIMITED = (
        "Exit code 1\n"
        '{"errors":[{"type":"RATE_LIMIT","code":"graphql_rate_limit",'
        '"message":"API rate limit already exceeded for user ID 326348."}]}'
        "gh: API rate limit already exceeded for user ID 326348."
    )

    @staticmethod
    def _node(url: str, number: int) -> dict:
        project = url.split("github.com/", 1)[1].rsplit("/pull/", 1)[0]
        return {
            "pullRequest": {
                "number": number,
                "url": url,
                "repository": {"nameWithOwner": project},
            }
        }

    def _main(self, transcript: Path, node_answer, *argv: str):
        """(exit code, stdout, every command run). `node_answer(command)` is
        the CompletedProcess for a thread lookup."""
        calls = []

        def fake(command, **_):
            calls.append(command)
            if command[:3] == ["gh", "api", "graphql"] and "node(id:" in command[4]:
                return node_answer(command)
            if command[:3] == ["gh", "api", "graphql"] and "number=41" in command:
                raw = _fixture("github-pr-retro-skill-122.json")
                raw["data"]["repository"]["pullRequest"]["url"] = self.PR
                return subprocess.CompletedProcess(command, 0, json.dumps(raw), "")
            return subprocess.CompletedProcess(command, 1, "", "HTTP 404: Not Found")

        out = io.StringIO()
        with (
            mock.patch.object(crf.subprocess, "run", side_effect=fake),
            contextlib.redirect_stdout(out),
        ):
            code = crf.main(["x", "--transcript-file", str(transcript), *argv])
        return code, out.getvalue(), calls

    def test_a_resolve_mutation_resolves_to_its_pull_request(self):
        transcript = _transcript([({"command": self.RESOLVE}, "true")])

        def answer(command):
            data = {"data": {"t0": self._node(self.PR, 41)}}
            return subprocess.CompletedProcess(command, 0, json.dumps(data), "")

        code, out, calls = self._main(transcript, answer, "--output-format", "json")
        result = json.loads(out)
        self.assertEqual(code, 0)
        self.assertEqual(result["unresolved_forge_commands"], [])
        self.assertEqual(result["review_threads"], {self.THREAD: self.PR})
        self.assertEqual(result["review_thread_lookup_failures"], [])
        (pr,) = [a for a in result["artefacts"] if a["url"] == self.PR]
        self.assertEqual((pr["origin"], pr["fetched"]), ("acted", True))
        (lookup,) = [c for c in calls if "node(id:" in c[4]]
        # The id travels as a variable, never inside the query text.
        self.assertNotIn(self.THREAD, lookup[4])
        self.assertIn(f"i0={self.THREAD}", lookup)

    def test_a_subagents_review_thread_write_is_resolved(self):
        # The write sits in a subagent's transcript, not the main one.
        root = Path(TMP.name) / f"project{next(_COUNTER)}"
        main = root / "70c16b9c-df1d-4db4-918e-10a8a9713b60.jsonl"
        (main.with_suffix("") / "subagents").mkdir(parents=True)
        _transcript([]).rename(main)
        _transcript([({"command": self.RESOLVE}, "true")]).rename(
            main.with_suffix("") / "subagents" / "agent-e.jsonl"
        )

        def answer(command):
            data = {"data": {"t0": self._node(self.PR, 41)}}
            return subprocess.CompletedProcess(command, 0, json.dumps(data), "")

        _, out, _ = self._main(main, answer, "--output-format", "json")
        result = json.loads(out)
        self.assertEqual(result["review_threads"], {self.THREAD: self.PR})
        self.assertEqual(result["unresolved_forge_commands"], [])
        (pr,) = [a for a in result["artefacts"] if a["url"] == self.PR]
        self.assertEqual(pr["origin"], "acted")

    def test_a_pr_the_transcript_only_mentioned_becomes_acted(self):
        transcript = _transcript(
            [({"command": self.RESOLVE}, "true")], texts=[f"see {self.PR}"]
        )

        def answer(command):
            data = {"data": {"t0": self._node(self.PR, 41)}}
            return subprocess.CompletedProcess(command, 0, json.dumps(data), "")

        for argv in ((), ("--include-mentioned",)):
            with self.subTest(argv=argv):
                _, out, _ = self._main(transcript, answer, *argv)
                self.assertNotIn("only mentioned", out)
                _, out, _ = self._main(
                    transcript, answer, *argv, "--output-format", "json"
                )
                (pr,) = [a for a in json.loads(out)["artefacts"] if a["url"] == self.PR]
                self.assertEqual(pr["origin"], "acted")

    def test_a_failed_lookup_keeps_the_write_unresolved_and_says_why(self):
        transcript = _transcript(
            [({"command": self.ALIASED}, '{"a":{"thread":{"isResolved":true}}}')]
        )

        def answer(command):
            return subprocess.CompletedProcess(
                command, 1, "", "gh: API rate limit already exceeded for user ID 1."
            )

        code, out, calls = self._main(transcript, answer)
        self.assertEqual(code, 0)
        (line,) = [x for x in out.splitlines() if x.startswith("UNRESOLVED ")]
        self.assertIn("gh api graphql -f query='mutation{a:resolveReviewThread", line)
        self.assertIn("review thread lookup failed: PRRT_kwDOTCREl86tpde_:", line)
        self.assertIn("API rate limit already exceeded", line)
        # Both ids went in one query, and a rate limit is not asked again.
        self.assertEqual(len([c for c in calls if "node(id:" in c[4]]), 1)
        _, out, _ = self._main(transcript, answer, "--output-format", "json")
        result = json.loads(out)
        self.assertEqual(
            result["unresolved_forge_commands"], [dss.squeeze(self.ALIASED, 200)]
        )
        (failure,) = result["review_thread_lookup_failures"]
        self.assertEqual(
            failure["thread_ids"], ["PRRT_kwDOTCREl86tpde_", "PRRT_kwDOTCREl86tpdfC"]
        )
        self.assertFalse(result["complete"])

    def test_an_unknown_id_fails_alone(self):
        known, unknown = "PRRT_kwDOTCREl86tpde_", "PRRT_kwDOTCREl86tpdfC"
        writes = [
            {
                "command": self.ALIASED,
                "thread_ids": [known, unknown],
                "only_review_threads": True,
            }
        ]
        calls = []

        def run(command):
            calls.append(command)
            ids = [a.split("=", 1)[1] for a in command[5:] if a.startswith("i")]
            if unknown in ids:
                raise RuntimeError(
                    f"Could not resolve to a node with the global id of '{unknown}'"
                )
            return {"data": {"t0": self._node(self.PR, 41)}}

        items, left, failures, urls = crf.resolve_review_thread_writes(
            writes, [self.ALIASED], run
        )
        self.assertEqual(len(calls), 3)  # the batch, then each id alone
        self.assertEqual([(i["url"], i["origin"]) for i in items], [(self.PR, "acted")])
        self.assertEqual(urls, {known: self.PR})
        self.assertEqual(left, [self.ALIASED])
        (failure,) = failures
        self.assertTrue(failure["reason"].startswith(f"{unknown}: RuntimeError"))
        self.assertNotIn(known, failure["reason"])

    def test_a_node_that_is_no_review_thread(self):
        writes = [
            {
                "command": self.RESOLVE,
                "thread_ids": [self.THREAD],
                "only_review_threads": True,
            }
        ]
        _, left, failures, _ = crf.resolve_review_thread_writes(
            writes, [self.RESOLVE], lambda c: {"data": {"t0": {}}}
        )
        self.assertEqual(left, [self.RESOLVE])
        self.assertEqual(
            failures[0]["reason"], f"{self.THREAD}: not a pull request review thread"
        )

    def test_without_thread_writes_nothing_is_looked_up(self):
        transcript = _transcript([({"command": "gh pr merge --merge"}, "")])
        _, out, calls = self._main(transcript, None)
        self.assertEqual(calls, [])
        self.assertIn("UNRESOLVED gh pr merge --merge", out)

    def test_scope_names_the_thread_ids_of_a_successful_call(self):
        loop = (
            "for t in PRRT_kwDOTCREl86tpde_ PRRT_kwDOTCREl86tpdfC; do gh api graphql"
            ' -f query="mutation{addPullRequestReviewThreadReply(input:'
            '{pullRequestReviewThreadId:\\"$t\\",body:\\"Fixed in a68e5e4\\"})'
            '{comment{url}}}"; done'
        )
        # The id after the 200 characters unresolved_forge_commands keeps.
        late = (
            "gh api graphql -f query='mutation($id: ID!){addPullRequestReviewThreadReply("
            'input:{pullRequestReviewThreadId:$id,body:"' + "x" * 200 + '"})'
            "{comment{url}}}' -f id=PRRT_kwDOTCREl86late"
        )
        mixed = "gh pr comment --body done; " + self.RESOLVE
        review = (
            "gh api graphql -f query='mutation{addPullRequestReview(input:"
            '{pullRequestId:"PR_kwDOTCREl86abc"}){pullRequestReview{id}}}\''
        )
        data = dss.collect_artefacts(
            _transcript(
                [
                    ({"command": self.RESOLVE}, "true"),
                    ({"command": loop}, "{}\n{}"),
                    ({"command": mixed}, "true"),
                    ({"command": review}, "{}"),
                    ({"command": late}, "{}"),
                ]
            )
        )
        writes = {w["command"]: w for w in data["review_thread_writes"]}
        self.assertEqual(
            writes.pop(dss.squeeze(late, 200))["thread_ids"], ["PRRT_kwDOTCREl86late"]
        )
        self.assertEqual(writes[self.RESOLVE]["thread_ids"], [self.THREAD])
        self.assertTrue(writes[self.RESOLVE]["only_review_threads"])
        (looped,) = [w for c, w in writes.items() if c.startswith("for t in")]
        self.assertEqual(
            looped["thread_ids"], ["PRRT_kwDOTCREl86tpde_", "PRRT_kwDOTCREl86tpdfC"]
        )
        # The comment names no PR: the call stays unresolved after the lookup.
        self.assertFalse(writes[mixed]["only_review_threads"])
        self.assertEqual(len(writes), 3)  # a review on a PR node id is no thread
        self.assertEqual(len(data["unresolved_forge_commands"]), 5)

    def test_a_failed_thread_mutation_names_no_thread(self):
        # Copied from the same session: the call was rate limited and wrote nothing.
        transcript = _transcript(
            [({"command": self.ALIASED, "__error": True}, self.RATE_LIMITED)]
        )
        data = dss.collect_artefacts(transcript)
        self.assertEqual(data["review_thread_writes"], [])
        self.assertEqual(
            data["unresolved_forge_commands"], [dss.squeeze(self.ALIASED, 200)]
        )


class LicenceIdNotATicketTest(unittest.TestCase):
    """An SPDX licence id with a version is not a ticket key (2026-10-18)."""

    def test_the_recorded_grep_for_a_licence_is_no_reference(self):
        # Copied from the session that reported `GPL-3` as UNRESOLVED: a
        # literal grep argument, corroborated by the licence in its output.
        cmd = "git -C .bare grep -n -i -E 'GPL-3' origin/main -- docs | head; echo ---"
        result = "origin/main:docs/LICENSE.md:3:License: GPL-3.0-or-later\n---"
        data = dss.collect_artefacts(_transcript([({"command": cmd}, result)]))
        self.assertEqual((data["reference_candidates"], data["tickets"]), ([], []))

    def test_a_licence_in_a_title_or_branch_is_no_ticket(self):
        self.assertEqual(crf.tickets_named("GPL-3: relicense", "chore/GPL-3-x"), [])
        # A title that only carries the licence in running text never matched.
        self.assertEqual(crf.tickets_named("chore: GPL-3.0-or-later", ""), [])

    def test_every_excluded_prefix_and_no_real_key(self):
        text = "AGPL-3 LGPL-2 MPL-2 EPL-2 EUPL-1 CDDL-1 BSL-1 BUSL-1 MD5-1 PROJ-456"
        # BSD stays a key: it is a real project key, as in jira-integration.
        found = dss.tickets_in(f"{text} EXAMPLE-1 NRS-1 BSD-3")
        self.assertEqual(found, {"NRS-1", "BSD-3"})


class SubagentTranscriptTest(unittest.TestCase):
    """Subagents keep their own transcript at
    `<project dir>/<session id>/subagents/agent-<id>.jsonl`; their forge writes
    are the session's (2026-10-18: 4 artefacts found, 266 with them)."""

    PR = "https://github.com/netresearch/typo3-ddev-skill/pull/86"

    def _session(self, subagent: bool = True) -> tuple[Path, Path | None]:
        root = Path(TMP.name) / f"project{next(_COUNTER)}"
        root.mkdir()
        sid = "e72080f1-e094-41a8-bcee-7378e1f24a72"
        main = root / f"{sid}.jsonl"
        lines = [
            {"timestamp": "2026-09-30T09:00:00.000Z", "message": {"content": "start"}},
            # The main loop only names the PR in its report: mentioned.
            {"message": {"content": [{"type": "text", "text": f"opened {self.PR}"}]}},
        ]
        main.write_text("\n".join(json.dumps(x) for x in lines), encoding="utf-8")
        if not subagent:
            return main, None
        subagents = root / sid / "subagents"
        subagents.mkdir(parents=True)
        # The recorded pair from agent-a03088ed73896d6f3.jsonl of that session.
        use = {
            "type": "tool_use",
            "id": "toolu_01LTTsdY6Qp1bJkypS7Pvc8d",
            "name": "Bash",
            "input": {
                "command": 'gh pr create -R netresearch/typo3-ddev-skill --draft --base main --head chore/openssf-best-practices --title "chore: implement OpenSSF best-practice measures" --body-file /tmp/pr.md',
                "description": "Create draft pull request",
            },
            "caller": {"type": "direct"},
        }
        answer = {
            "tool_use_id": "toolu_01LTTsdY6Qp1bJkypS7Pvc8d",
            "type": "tool_result",
            "content": self.PR,
            "is_error": False,
        }
        common = {"isSidechain": True, "agentId": "a03088ed73896d6f3", "sessionId": sid}
        sub = subagents / "agent-a03088ed73896d6f3.jsonl"
        sub.write_text(
            "\n".join(
                json.dumps(dict(common, **x))
                for x in (
                    {
                        "type": "assistant",
                        "timestamp": "2026-09-30T09:21:48.616Z",
                        "message": {"content": [use]},
                    },
                    {
                        "type": "user",
                        "timestamp": "2026-09-30T09:21:52.556Z",
                        "message": {"content": [answer]},
                    },
                )
            ),
            encoding="utf-8",
        )
        # The harness writes metadata beside each transcript; it is no transcript.
        (subagents / "agent-a03088ed73896d6f3.meta.json").write_text(
            '{"agentType": "general-purpose"}', encoding="utf-8"
        )
        return main, sub

    def _main(self, transcript: Path, fmt: str = "json") -> str:
        def fake(command, **_):
            return subprocess.CompletedProcess(command, 1, "", "HTTP 404: Not Found")

        out = io.StringIO()
        with (
            mock.patch.object(crf.subprocess, "run", side_effect=fake),
            contextlib.redirect_stdout(out),
        ):
            crf.main(
                ["x", "--transcript-file", str(transcript), "--output-format", fmt]
            )
        return out.getvalue()

    def test_a_pr_a_subagent_created_is_read_and_its_transcript_named(self):
        main, sub = self._session()
        assert sub is not None
        result = json.loads(self._main(main))
        origins = {a["url"]: a["origin"] for a in result["artefacts"]}
        self.assertEqual(origins, {self.PR: "created"})
        self.assertEqual(result["transcripts"], [str(main), str(sub)])
        # The main loop starts the session; the subagent's 09:21 does not.
        self.assertEqual(result["since"], "2026-09-30T09:00:00+00:00")

    def test_the_text_names_the_population_and_skips_nothing_created(self):
        main, _ = self._session()
        text = self._main(main, "text")
        self.assertIn("transcripts read: 1 main + 1 subagent", text)
        # Created by the subagent, so not "only mentioned".
        self.assertNotIn("only mentioned", text)

    def test_the_strongest_origin_wins_in_either_order(self):
        # Reverse of the fixture: the main loop creates, a subagent only
        # mentions. "Last wins" would turn the PR into "mentioned".
        main = self._as_session(
            _transcript(
                [
                    (
                        {"command": "gh pr create -R o/r --fill"},
                        "https://github.com/o/r/pull/9",
                    )
                ]
            )
        )
        subagents = main.with_suffix("") / "subagents"
        subagents.mkdir(parents=True)
        (subagents / "agent-b.jsonl").write_text(
            json.dumps({"message": {"content": "see https://github.com/o/r/pull/9"}}),
            encoding="utf-8",
        )
        result = json.loads(self._main(main))
        self.assertEqual(len(result["transcripts"]), 2)
        origins = {a["url"]: a["origin"] for a in result["artefacts"]}
        self.assertEqual(origins, {"https://github.com/o/r/pull/9": "created"})

    def _as_session(self, transcript: Path) -> Path:
        """`transcript` moved to a fresh directory under a session UUID."""
        root = Path(TMP.name) / f"project{next(_COUNTER)}"
        root.mkdir()
        return transcript.rename(root / "70c16b9c-df1d-4db4-918e-10a8a9713b60.jsonl")

    def test_a_subagents_unresolved_writes_and_references_are_kept(self):
        main, _ = self._session()
        agent = _transcript(
            [
                ({"command": "gh pr edit --add-label x"}, ""),
                (
                    {"command": 'python3 jira-comment.py add NRS-4763 "done"'},
                    "✓ Comment added to NRS-4763",
                ),
            ]
        )
        agent = agent.rename(main.with_suffix("") / "subagents" / "agent-d.jsonl")
        result = json.loads(self._main(main))
        self.assertEqual(
            result["unresolved_forge_commands"], ["gh pr edit --add-label x"]
        )
        self.assertFalse(result["complete"])
        refs = [a for a in result["artefacts"] if a["status"] == "unresolved"]
        self.assertEqual([a["url"] for a in refs], ["NRS-4763"])
        self.assertTrue(refs[0]["context"].startswith(agent.resolve().as_uri()))

    def test_a_converted_transcript_at_a_fixed_path_has_no_subagents(self):
        # workflow.md writes a Codex conversion to /tmp/retro-codex-session.jsonl;
        # a subagents/ directory beside it is nobody's session.
        main, _ = self._session()
        fixed = main.with_name("retro-codex-session.jsonl")
        main.rename(fixed)
        main.with_suffix("").rename(fixed.with_suffix(""))
        result = json.loads(self._main(fixed))
        self.assertEqual(result["transcripts"], [str(fixed)])

    def test_workflow_agents_one_level_deeper_are_read(self):
        # The Workflow tool keeps its agents at
        # subagents/workflows/wf_<id>/agent-<id>.jsonl beside a journal.jsonl.
        main, sub = self._session()
        assert sub is not None
        run = sub.parent / "workflows" / "wf_1"
        run.mkdir(parents=True)
        (run / "journal.jsonl").write_text(sub.read_text(encoding="utf-8"))
        nested = run / "agent-c.jsonl"
        nested.write_text(sub.read_text(encoding="utf-8"), encoding="utf-8")
        result = json.loads(self._main(main))
        self.assertEqual(result["transcripts"], [str(main), str(sub), str(nested)])

    def test_a_symlinked_transcript_finds_the_real_subagents(self):
        main, sub = self._session()
        assert sub is not None
        link = Path(TMP.name) / f"link{next(_COUNTER)}.jsonl"
        link.symlink_to(main)
        result = json.loads(self._main(link))
        self.assertEqual(result["transcripts"], [str(link), str(sub.resolve())])

    def test_an_agent_link_out_of_the_session_is_not_read(self):
        # CodeRabbit on #185: a symlink to another session's transcript would
        # file that session's writes under this one.
        main, sub = self._session()
        assert sub is not None
        other = _transcript([({"command": "gh pr edit 3 -R o/r --add-label x"}, "")])
        (sub.parent / "agent-z.jsonl").symlink_to(other)
        result = json.loads(self._main(main))
        self.assertEqual(result["transcripts"], [str(main), str(sub)])

    def test_an_uppercase_session_id_has_subagents(self):
        main, sub = self._session()
        assert sub is not None
        upper = main.with_name(main.name.upper().replace(".JSONL", ".jsonl"))
        main.rename(upper)
        main.with_suffix("").rename(upper.with_suffix(""))
        result = json.loads(self._main(upper))
        moved = upper.with_suffix("") / "subagents" / sub.name
        self.assertEqual(result["transcripts"], [str(upper), str(moved)])

    def test_without_a_subagents_directory_only_the_main_transcript(self):
        main, _ = self._session(subagent=False)
        result = json.loads(self._main(main))
        self.assertEqual(result["transcripts"], [str(main)])
        self.assertEqual(result["artefacts"], [])
        text = self._main(main, "text")
        self.assertIn("transcripts read: 1 main + 0 subagent\n", text)


class ScanSinceTest(unittest.TestCase):
    """`--scan-since` bounds the transcript scan to a window of a long session.

    2026-11-22: a 382 MB session with 1,091 subagent transcripts named 1,072
    artefacts; reading them all ran past 500 s, while the last hour named 13.
    Events before the cutoff are not read, subagent files last written before
    it are not opened, and what lies inside the window comes out unchanged."""

    CUT = "2026-09-30T10:00:00Z"

    @staticmethod
    def _pair(n: int, used: str | None, answered: str | None, pr: int) -> list:
        """A `gh pr create` call and its result, each stamped or not."""
        use = {"type": "tool_use", "id": f"s{n}", "name": "Bash"}
        use["input"] = {"command": f"gh pr create -R o/r --head b{pr} --fill"}
        result = {"type": "tool_result", "tool_use_id": f"s{n}", "is_error": False}
        result["content"] = f"https://github.com/o/r/pull/{pr}"
        events = [
            {"type": "assistant", "message": {"content": [use]}},
            {"type": "user", "message": {"content": [result]}},
        ]
        for event, stamp in zip(events, (used, answered)):
            if stamp:
                event["timestamp"] = stamp
        return events

    @staticmethod
    def _write(path: Path, events: list, written: str) -> Path:
        path.write_text("\n".join(json.dumps(e) for e in events), encoding="utf-8")
        moment = datetime.fromisoformat(written).timestamp()
        os.utime(path, (moment, moment))
        return path

    def _session(self) -> tuple[Path, Path, Path]:
        root = Path(TMP.name) / f"project{next(_COUNTER)}"
        root.mkdir()
        sid = "5b0c7d0e-3f1a-4c2b-9d8e-7a6f5e4d3c2b"
        start = {"timestamp": "2026-09-30T09:00:00Z", "message": {"content": "go"}}
        main = self._write(
            root / f"{sid}.jsonl",
            [start]
            # Before the cutoff: not read.
            + self._pair(1, "2026-09-30T09:10:00Z", "2026-09-30T09:10:05Z", 1)
            # Called before the cutoff, answered after it: counted.
            + self._pair(2, "2026-09-30T09:59:00Z", "2026-09-30T10:01:00Z", 2)
            + self._pair(3, "2026-09-30T10:10:00Z", "2026-09-30T10:10:05Z", 3)
            # No timestamp at all: read, as without a cutoff.
            + self._pair(4, None, None, 4),
            "2026-09-30T10:40:00Z",
        )
        subagents = root / sid / "subagents"
        subagents.mkdir(parents=True)
        # Last written before the cutoff: never opened.
        old = self._write(
            subagents / "agent-old.jsonl",
            self._pair(5, "2026-09-30T09:20:00Z", "2026-09-30T09:20:05Z", 5),
            "2026-09-30T09:30:00Z",
        )
        # Spans the cutoff: read from its events at or after it.
        new = self._write(
            subagents / "agent-new.jsonl",
            self._pair(6, "2026-09-30T09:40:00Z", "2026-09-30T09:40:05Z", 6)
            + self._pair(7, "2026-09-30T10:20:00Z", "2026-09-30T10:20:05Z", 7),
            "2026-09-30T10:30:00Z",
        )
        return main, old, new

    @staticmethod
    def _answer(number: int) -> dict:
        """A PR with one comment before and one after 10:00."""
        url = f"https://github.com/o/r/pull/{number}"
        comments = [
            _comment("alice", "User", "2026-09-30T08:00:00Z", f"early {number}"),
            _comment("alice", "User", "2026-09-30T11:00:00Z", f"late {number}"),
        ]
        raw = _pr()
        node = raw["data"]["repository"]["pullRequest"]
        node.update(url=url, comments={"totalCount": 2, "nodes": comments})
        return raw

    def _run(self, *extra: str) -> tuple[dict, list[int]]:
        read: list[int] = []

        def fake(command, **_):
            number = int(next(a for a in command if a.startswith("number="))[7:])
            read.append(number)
            body = json.dumps(self._answer(number))
            return subprocess.CompletedProcess(command, 0, body, "")

        main, _, _ = self._sessions
        out = io.StringIO()
        argv = ["x", "--transcript-file", str(main), "--since", self.CUT, *extra]
        with (
            mock.patch.object(crf.subprocess, "run", side_effect=fake),
            contextlib.redirect_stdout(out),
        ):
            crf.main([*argv, "--output-format", "json"])
        return json.loads(out.getvalue()), read

    def setUp(self) -> None:
        self._sessions = self._session()

    def test_only_the_window_is_read(self):
        result, read = self._run("--scan-since", self.CUT)
        self.assertEqual(sorted(read), [2, 3, 4, 7])
        main, old, new = self._sessions
        self.assertEqual(result["transcripts"], [str(main), str(new)])
        self.assertEqual(result["transcripts_before_scan_since"], [str(old)])
        # main: start, call 1 and its result, call 2; agent-new: call 6, result.
        self.assertEqual(result["events_before_scan_since"], 6)
        self.assertEqual(result["scan_since"], "2026-09-30T10:00:00+00:00")

    def test_the_window_comes_out_as_it_does_without_the_cutoff(self):
        whole, read_all = self._run()
        window, _ = self._run("--scan-since", self.CUT)
        self.assertEqual(sorted(read_all), [1, 2, 3, 4, 5, 6, 7])
        inside = {f"https://github.com/o/r/pull/{n}" for n in (2, 3, 4, 7)}

        def only(items, key):
            return sorted(
                (i for i in items if i[key] in inside), key=lambda i: json.dumps(i)
            )

        self.assertEqual(
            only(window["artefacts"], "url"), only(whole["artefacts"], "url")
        )
        self.assertEqual(window["findings"], only(whole["findings"], "artefact"))
        self.assertEqual(len(window["findings"]), 4)
        # The call answered after the cutoff keeps its command: created.
        origins = {a["url"]: a["origin"] for a in window["artefacts"]}
        self.assertEqual(origins["https://github.com/o/r/pull/2"], "created")
        self.assertEqual(window["findings_before_since"], 4)
        self.assertEqual(window["since"], whole["since"])

    def test_without_the_cutoff_the_output_names_no_scan(self):
        result, _ = self._run()
        self.assertNotIn("scan_since", result)
        self.assertNotIn("transcripts_before_scan_since", result)
        self.assertEqual(len(result["transcripts"]), 3)

    def test_the_text_names_what_was_skipped(self):
        main, _, _ = self._sessions
        out = io.StringIO()
        with (
            mock.patch.object(
                crf.subprocess,
                "run",
                side_effect=lambda c, **_: subprocess.CompletedProcess(c, 1, "", "x"),
            ),
            contextlib.redirect_stdout(out),
        ):
            crf.main(["x", "--transcript-file", str(main), "--scan-since", self.CUT])
        text = out.getvalue()
        self.assertIn("transcripts read: 1 main + 1 subagent", text)
        self.assertIn(
            "--scan-since 2026-09-30T10:00:00+00:00: 1 subagent transcripts"
            " and 6 events before it were not read",
            text,
        )

    def test_a_bad_cutoff_or_one_without_a_transcript_is_refused(self):
        for argv in (
            ["x", "--ref", "NRS-1", "--scan-since", self.CUT],
            ["x", "--transcript-file", "t.jsonl", "--scan-since", "30.09.2026"],
            # Given but empty is not omitted: it would read the whole session.
            ["x", "--transcript-file", "t.jsonl", "--scan-since", ""],
        ):
            with (
                self.subTest(argv=argv),
                contextlib.redirect_stderr(io.StringIO()),
                self.assertRaises(SystemExit) as raised,
            ):
                crf.main(argv)
            self.assertEqual(raised.exception.code, 2)


class CreateAndReadyTest(unittest.TestCase):
    """`gh pr create … && gh pr ready <branch> …` in one call. The ready names
    a branch, not a number, and used to run first and take the URL the create
    printed: the PR was `acted` and the create unresolved (15 of the 224
    unresolved writes in session e72080f1, 2026-10-18). The create's report is
    the URL alone on a line; the ready's is its `✓ … o/r#N` status line."""

    def _scan(self, command: str, result: str) -> dict:
        data = dss.collect_artefacts(_transcript([({"command": command}, result)]))
        return {
            "origins": {a["url"]: a["origin"] for a in data["artefacts"]},
            "unresolved": data["unresolved_forge_commands"],
        }

    def test_the_recorded_create_and_ready_by_repo_then_branch(self):
        # Verbatim from agent-a29572d7b94808120.jsonl of that session.
        command = 'gh pr create --draft -R netresearch/security-audit-skill --base main --head fix/scanner-hardening --title "fix(scanners): keep the audited project\'s code and config out of the tools" --body-file /tmp/claude-1001/-home-cybot-projects/e72080f1-e094-41a8-bcee-7378e1f24a72/scratchpad/work/agents/secfix-G12/sa-pr.md && gh pr ready --repo netresearch/security-audit-skill fix/scanner-hardening'
        result = (
            "https://github.com/netresearch/security-audit-skill/pull/144\n"
            '✓ Pull request netresearch/security-audit-skill#144 is marked as "ready for review"\n'
        )
        self.assertEqual(
            self._scan(command, result),
            {
                "origins": {
                    "https://github.com/netresearch/security-audit-skill/pull/144": "created"
                },
                "unresolved": [],
            },
        )

    def test_the_recorded_create_and_ready_by_branch_then_repo(self):
        # Verbatim from agent-a46a96d8a8caa262b.jsonl of that session.
        command = 'gh pr create --draft -R netresearch/docker-development-skill --base main --head fix/narrow-allowed-tools --title "fix: pre-approve only read-only tools in both skills" --body-file /tmp/claude-1001/-home-cybot-projects/e72080f1-e094-41a8-bcee-7378e1f24a72/scratchpad/work/agents/secfix-G11/ddev/pr.md && gh pr ready fix/narrow-allowed-tools -R netresearch/docker-development-skill'
        result = (
            "https://github.com/netresearch/docker-development-skill/pull/107\n"
            '✓ Pull request netresearch/docker-development-skill#107 is marked as "ready for review"\n'
        )
        scan = self._scan(command, result)
        self.assertEqual(
            scan["origins"],
            {
                "https://github.com/netresearch/docker-development-skill/pull/107": "created"
            },
        )
        self.assertEqual(scan["unresolved"], [])

    def test_the_recorded_create_and_ready_followed_by_a_rev_parse(self):
        # Verbatim from agent-a29572d7b94808120.jsonl: a SHA after the reports.
        command = 'gh pr create --draft -R netresearch/typo3-core-contributions-skill --base main --head fix/credential-handling --title "fix: keep the Forge key and the admin password off command lines" --body-file /tmp/claude-1001/-home-cybot-projects/e72080f1-e094-41a8-bcee-7378e1f24a72/scratchpad/work/agents/secfix-G12/cc-pr.md && gh pr ready --repo netresearch/typo3-core-contributions-skill fix/credential-handling; git -C /home/cybot/projects/typo3-core-contributions-skill/secfix rev-parse HEAD'
        result = (
            "https://github.com/netresearch/typo3-core-contributions-skill/pull/84\n"
            '✓ Pull request netresearch/typo3-core-contributions-skill#84 is marked as "ready for review"\n'
            "b58201c4634d870568912e222402c1356f160c0f\n"
        )
        scan = self._scan(command, result)
        self.assertEqual(
            scan["origins"],
            {
                "https://github.com/netresearch/typo3-core-contributions-skill/pull/84": "created"
            },
        )
        self.assertEqual(scan["unresolved"], [])

    def test_a_ready_before_the_create_keeps_its_own_pr(self):
        # The ready reports #5, the create prints #6: each takes its own.
        scan = self._scan(
            "gh pr ready old -R o/r && gh pr create -R o/r --fill",
            '✓ Pull request o/r#5 is marked as "ready for review"\n'
            "https://github.com/o/r/pull/6\n",
        )
        self.assertEqual(
            scan["origins"],
            {
                "https://github.com/o/r/pull/5": "acted",
                "https://github.com/o/r/pull/6": "created",
            },
        )
        self.assertEqual(scan["unresolved"], [])

    def test_a_create_that_printed_nothing_does_not_take_the_readys_pr(self):
        # Its output went to /dev/null; the only report is the ready's, about
        # another branch. The create stays unresolved, #5 is not "created".
        command = "gh pr create -R o/r --fill >/dev/null 2>&1; gh pr ready other -R o/r"
        scan = self._scan(
            command, '✓ Pull request o/r#5 is marked as "ready for review"\n'
        )
        self.assertEqual(scan["origins"], {"https://github.com/o/r/pull/5": "acted"})
        self.assertEqual(scan["unresolved"], [command])

    def test_a_ready_on_a_branch_that_starts_with_digits_reports_on_its_status_line(
        self,
    ):
        # CodeRabbit on #187: `123-fix` is a branch, not PR 123; the ready
        # takes the PR its status line names.
        command = "gh pr ready 123-fix -R o/r"
        scan = self._scan(
            command, '✓ Pull request o/r#5 is marked as "ready for review"\n'
        )
        self.assertEqual(scan["origins"], {"https://github.com/o/r/pull/5": "acted"})
        self.assertEqual(scan["unresolved"], [])

    def test_a_failed_create_before_a_ready_stays_unresolved(self):
        # Recorded failure text (agent-a07a270ed5037be22.jsonl): GitHub can
        # create the PR in spite of the error, so it is not "nothing written".
        command = "gh pr create -R o/r --draft --base main --head x --title t --body-file /tmp/pr.md && gh pr ready x -R o/r"
        scan = self._scan(
            command,
            "pull request create failed: GraphQL: Something went wrong while executing your query on 2026-09-29T23:23:56Z.\n",
        )
        self.assertEqual(scan["origins"], {})
        self.assertEqual(scan["unresolved"], [command])

    def test_a_create_and_an_auto_merge_by_branch(self):
        # Review round 3 on #187: `merge` without a number reports on a status
        # line too (gh's `--auto` wording).
        scan = self._scan(
            "gh pr create -R o/r --fill && gh pr merge x -R o/r --auto --merge",
            "https://github.com/o/r/pull/6\n"
            "✓ Pull request o/r#6 will be automatically merged via merge when all requirements are met\n",
        )
        self.assertEqual(scan["origins"], {"https://github.com/o/r/pull/6": "created"})
        self.assertEqual(scan["unresolved"], [])

    def test_a_create_does_not_take_the_url_of_an_existing_pr(self):
        # gh's refusal names the PR that already exists; this call made none.
        command = "gh pr create -R o/r --fill; gh pr ready x -R o/r"
        scan = self._scan(
            command,
            "Exit code 1\n"
            'a pull request for branch "x" into branch "main" already exists:\n'
            "https://github.com/o/r/pull/5\n"
            '✓ Pull request o/r#5 is marked as "ready for review"\n',
        )
        self.assertEqual(scan["origins"], {"https://github.com/o/r/pull/5": "acted"})
        self.assertEqual(scan["unresolved"], [command])

    def test_a_numbered_ready_claims_before_the_create(self):
        # Only an unnumbered ready waits for the creates; a numbered one runs
        # first and takes any line naming its PR.
        command = "gh pr create -R o/r --fill >/dev/null 2>&1; gh pr ready 5 -R o/r"
        scan = self._scan(command, "https://github.com/o/r/pull/5\n")
        self.assertEqual(scan["origins"], {"https://github.com/o/r/pull/5": "acted"})
        self.assertEqual(scan["unresolved"], [command])

    def test_a_glab_merge_by_branch_keeps_the_old_order(self):
        # glab's report forms are not measured; its writes keep running first.
        command = "glab mr create -R g/p --fill --yes && glab mr merge x -R g/p --yes"
        scan = self._scan(command, "https://gitlab.com/g/p/-/merge_requests/9\n")
        self.assertEqual(
            scan["origins"], {"https://gitlab.com/g/p/-/merge_requests/9": "acted"}
        )
        self.assertEqual(scan["unresolved"], [command])

    def test_a_create_that_printed_nothing_does_not_take_an_edits_url(self):
        # Review round 1 on #187: only a status-line write may follow the
        # create; an edit by branch prints a URL line and must claim it first.
        command = (
            "gh pr create -R o/r --fill >/dev/null 2>&1;"
            " gh pr edit other -R o/r --add-label x"
        )
        scan = self._scan(command, "https://github.com/o/r/pull/5\n")
        self.assertEqual(scan["origins"], {"https://github.com/o/r/pull/5": "acted"})
        self.assertEqual(scan["unresolved"], [command])

    def test_a_failed_create_does_not_take_a_comments_url(self):
        command = "gh pr create -R o/r --fill; gh pr comment other -R o/r --body hi"
        scan = self._scan(
            command,
            "pull request create failed: GraphQL: Something went wrong while executing your query on 2026-09-29T23:23:56Z.\n"
            "https://github.com/o/r/pull/7#issuecomment-123\n",
        )
        self.assertEqual(scan["origins"], {"https://github.com/o/r/pull/7": "acted"})
        self.assertEqual(scan["unresolved"], [command])

    def test_a_failed_create_stays_unresolved_beside_a_resolved_ready(self):
        # `;` runs the ready anyway; it resolves, the failed create does not.
        command = "gh pr create -R o/r --fill; gh pr ready 7 -R o/r"
        scan = self._scan(
            command,
            "pull request create failed: GraphQL: Something went wrong while executing your query on 2026-09-29T23:23:56Z.\n"
            '✓ Pull request o/r#7 is marked as "ready for review"\n',
        )
        self.assertEqual(scan["origins"], {"https://github.com/o/r/pull/7": "acted"})
        self.assertEqual(scan["unresolved"], [command])


class PlaceholderRefTest(unittest.TestCase):
    """Documentation placeholder URLs are skipped before any read."""

    # Case one is the session that prompted this: a skill document quoted in
    # the transcript carried this URL, and --include-mentioned tried to read it.
    REAL = "https://github.com/owner/repo/pull/123"

    def _main(self, *texts: str):
        """(exit code, text output, commands run) for a transcript holding `texts`."""
        calls = []

        def fake(command, **_):
            calls.append(command)
            return subprocess.CompletedProcess(command, 1, "", "HTTP 404: Not Found")

        transcript = _transcript([], texts=list(texts))
        out = io.StringIO()
        with (
            mock.patch.object(crf.subprocess, "run", side_effect=fake),
            contextlib.redirect_stdout(out),
        ):
            code = crf.main(
                [
                    "x",
                    "--transcript-file",
                    str(transcript),
                    "--include-mentioned",
                    "--gitlab-host",
                    "gitlab.example.com",
                ]
            )
        return code, out.getvalue(), calls

    def test_a_mentioned_placeholder_is_not_read_and_not_a_failure(self):
        code, out, calls = self._main(f"see {self.REAL} in the skill")
        self.assertEqual(calls, [])
        self.assertNotIn("NOT READ", out)
        self.assertIn(f"PLACEHOLDER {self.REAL}: documentation example, not read", out)
        self.assertEqual(code, 0)

    def test_every_placeholder_form_is_skipped(self):
        for url in (
            "https://github.com/OWNER/REPO/pull/431",
            "https://github.com/Owner/Repo/issues/42",
            "https://gitlab.example.com/group/project/-/merge_requests/42",
            "https://gitlab.example.com/GROUP/sub/Project/-/issues/7",
        ):
            with self.subTest(url=url):
                code, out, calls = self._main(f"example: {url}")
                self.assertEqual((code, calls), (0, []))
                self.assertIn("PLACEHOLDER ", out)
                self.assertNotIn("NOT READ", out)

    def test_a_real_failing_ref_beside_a_placeholder_still_exits_1(self):
        gone = "https://github.com/netresearch/no-such-repo/pull/5"
        code, out, calls = self._main(f"{self.REAL} and {gone}")
        self.assertEqual(code, 1)
        self.assertIn(f"NOT READ  {gone}:", out)
        self.assertNotIn(f"NOT READ  {self.REAL}", out)
        self.assertEqual(len(calls), 1)
        self.assertIn("number=5", calls[0])

    def test_a_near_placeholder_is_still_read(self):
        # Whole path only: a real project merely containing the word is read.
        for url in (
            "https://github.com/owner/repo-skill/pull/1",
            "https://gitlab.example.com/group/app/-/merge_requests/1",
        ):
            with self.subTest(url=url):
                self.assertFalse(crf.is_placeholder(crf.parse_ref(url)))

    def test_without_include_mentioned_a_placeholder_is_not_promised(self):
        transcript = _transcript([], texts=[f"see {self.REAL}"])
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = crf.main(["x", "--transcript-file", str(transcript)])
        self.assertEqual(code, 0)
        self.assertNotIn("--include-mentioned reads them", out.getvalue())


if __name__ == "__main__":
    unittest.main()
