# SPDX-License-Identifier: MIT
# SPDX-FileCopyrightText: Lufox Digital GmbH

"""Regression tests for the review findings on detect-mechanical.py.

Each class pins one finding; the first case in each is the reviewer's
reproducer, copied event for event.
"""

from __future__ import annotations

import importlib.util
import json
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import ClassVar

SCRIPT = (
    Path(__file__).resolve().parent.parent
    / "skills"
    / "retro"
    / "scripts"
    / "detect-mechanical.py"
)


def _load():
    spec = importlib.util.spec_from_file_location("detect_mechanical_review", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


detect = _load()


def _write(lines: list[str]) -> Path:
    tmp = tempfile.NamedTemporaryFile(mode="w", suffix=".jsonl", delete=False)  # noqa: SIM115 -- path returned; caller unlinks
    tmp.write("\n".join(lines) + "\n")
    tmp.close()
    return Path(tmp.name)


def _run_cli(lines: list[str], signals: str | None = None):
    path = _write(lines)
    try:
        cmd = [sys.executable, str(SCRIPT), "--transcript-file", str(path)]
        if signals:
            cmd += ["--signals", signals]
        return subprocess.run(
            cmd, capture_output=True, text=True, timeout=120, check=False
        )
    finally:
        path.unlink(missing_ok=True)


def _uses(events: list[dict]):
    path = _write([json.dumps(e) for e in events])
    try:
        return detect.extract_tool_uses(detect.load_jsonl(path))
    finally:
        path.unlink(missing_ok=True)


def call(msg_id, tool_id, name, input_, result="ok"):
    """One tool call as Claude Code writes it: its own assistant event, carrying
    the message id, followed by its own tool_result event."""
    assistant = {"type": "assistant", "message": {"role": "assistant", "content": []}}
    if msg_id is not None:
        assistant["message"]["id"] = msg_id
    assistant["message"]["content"].append(
        {"type": "tool_use", "id": tool_id, "name": name, "input": input_}
    )
    return [
        assistant,
        {
            "type": "user",
            "message": {
                "role": "user",
                "content": [
                    {
                        "type": "tool_result",
                        "tool_use_id": tool_id,
                        "content": result,
                        "is_error": False,
                    }
                ],
            },
        },
    ]


def bash(msg_id, tool_id, command, result="ok"):
    return call(msg_id, tool_id, "Bash", {"command": command}, result)


def user(text):
    return {"type": "user", "message": {"role": "user", "content": text}}


# --- A-F2: parallel calls are one message, not a sequence ------------------------


class TestParallelCallsAreOneMessage(unittest.TestCase):
    # a5.jsonl: three Reads sharing message.id msg_1, each in its own event,
    # interleaved with their results.
    A5_REPRODUCER: ClassVar[list[dict]] = [
        user("look at the three files"),
        *call("msg_1", "t0", "Read", {"file_path": "/r/a.py"}, "x"),
        *call("msg_1", "t1", "Read", {"file_path": "/r/b.py"}, "x"),
        *call("msg_1", "t2", "Read", {"file_path": "/r/c.py"}, "x"),
    ]

    # The layout the pre-existing test uses: every call in ONE assistant event.
    SINGLE_EVENT: ClassVar[list[dict]] = [
        {
            "type": "assistant",
            "message": {
                "id": "msg_1",
                "content": [
                    {
                        "type": "tool_use",
                        "id": f"p{n}",
                        "name": "Read",
                        "input": {"file_path": f"/{n}.py"},
                    }
                    for n in range(3)
                ],
            },
        },
        {
            "type": "user",
            "message": {
                "content": [
                    {"type": "tool_result", "tool_use_id": f"p{n}", "content": "ok"}
                    for n in range(3)
                ]
            },
        },
    ]

    def test_A5_interleaved_parallel_batch_does_not_fire(self):
        uses = _uses(self.A5_REPRODUCER)
        self.assertEqual(detect.signal_sequential_parallelizable(uses), [])

    def test_A2_interleaved_parallel_batch_does_not_fire(self):
        uses = _uses(self.A5_REPRODUCER)
        self.assertEqual(detect.signal_retry_clusters(uses), [])

    def test_A2_single_event_parallel_batch_does_not_fire(self):
        uses = _uses(self.SINGLE_EVENT)
        self.assertEqual(detect.signal_retry_clusters(uses), [])

    def test_cli_interleaved_parallel_batch_reports_neither(self):
        lines = [json.dumps(e) for e in self.A5_REPRODUCER]
        proc = _run_cli(lines, "A2,A5")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(json.loads(proc.stdout)["findings"], [])

    def test_A5_sequential_calls_with_distinct_message_ids_still_fire(self):
        # The control: the same three Reads, each its own message.
        evs = [user("look")]
        for n in range(3):
            evs += call(f"msg_{n}", f"t{n}", "Read", {"file_path": f"/r/{n}.py"})
        findings = detect.signal_sequential_parallelizable(_uses(evs))
        self.assertEqual(len(findings), 1, findings)
        self.assertEqual(findings[0]["assistant_messages"], [1, 3, 5])

    def test_A2_sequential_retries_with_distinct_message_ids_still_fire(self):
        evs = []
        for n in range(3):
            evs += bash(f"msg_{n}", f"t{n}", "gh pr view 7 --json state", "{}")
        findings = detect.signal_retry_clusters(_uses(evs))
        self.assertEqual([f["signal"] for f in findings], ["A2"])

    @staticmethod
    def _script(message_id, use_id, calls, poll_message_id=None, code="…"):
        # Code Mode, as Claude Code wrote it on 2026-11-25: the REPL call and its
        # result, a Poll in the same message, then each call of the script as its
        # own event with a generated message id. With poll_message_id, a second
        # Poll in a message of its own sits between the calls of the script.
        repl = call(message_id, use_id, "REPL", {"code": code}, "dispatched")
        poll = call(message_id, f"{use_id}-poll", "Poll", {}, "")
        nested = []
        for n, command in enumerate(calls):
            if poll_message_id and n == 1:
                nested += call(poll_message_id, f"{use_id}-poll2", "Poll", {}, "")
            nested += bash(f"{use_id}-uuid-{n}", f"repl_{use_id}_{n}", command, "x")
        return [*repl, *poll, *nested]

    def test_calls_of_one_code_mode_script_are_one_message(self):
        # The invocations of the retro run that exposed it.
        evs = self._script(
            "msg_1",
            "toolu_1",
            [
                "uv run detect-mechanical.py --transcript-file t.jsonl",
                "uv run collect-review-findings.py --transcript-file t.jsonl",
                "uv run find-org-skills.py",
            ],
        )
        uses = _uses(evs)
        self.assertEqual({u.message_id for u in uses}, {"msg_1"})
        self.assertEqual(detect.signal_retry_clusters(uses), [])
        self.assertEqual(detect.signal_sequential_parallelizable(uses), [])

    def test_poll_between_the_calls_of_one_script_starts_no_new_script(self):
        # Seen 21 times in 500 calls on 2026-11-26: a script still running when
        # the next message held only a Poll.
        evs = self._script(
            "msg_1",
            "toolu_1",
            ["gh pr view 1", "gh pr view 2"],
            poll_message_id="msg_2",
        )
        uses = _uses(evs)
        nested = [u for u in uses if u[1] == "Bash"]
        self.assertEqual(len(nested), 2)
        self.assertEqual({u.message_id for u in nested}, {"msg_1"})

    def test_calls_of_separate_scripts_keep_separate_messages(self):
        evs = []
        for n in range(3):
            evs += self._script(f"msg_{n}", f"toolu_{n}", [f"gh pr view {n}"])
        nested = [u for u in _uses(evs) if u[1] == "Bash"]
        self.assertEqual([u.message_id for u in nested], ["msg_0", "msg_1", "msg_2"])

    def test_A2_retry_across_code_mode_scripts_fires(self):
        # netresearch/retro-skill#295: three scripts that each run the same
        # command lie 12 events apart, but only three messages.
        evs = []
        for n in range(3):
            evs += self._script(f"msg_{n}", f"toolu_{n}", ["gh pr view 7"])
        findings = detect.signal_retry_clusters(_uses(evs))
        self.assertIn("gh pr view", [f["tool"] for f in findings])

    def test_A2_window_counts_messages(self):
        # Third call five messages after the first fires; six messages after
        # does not. Each filler message is one Read of a different file.
        def run(gap):
            evs, n = [], 0
            for k in range(3):
                evs += bash(f"m{n}", f"t{n}", "gh pr view 7", "{}")
                n += 1
                if k < 2:
                    for _ in range(gap if k == 1 else 0):
                        evs += call(f"m{n}", f"t{n}", "Read", {"file_path": f"/f{n}"})
                        n += 1
            return detect.signal_retry_clusters(_uses(evs))

        self.assertEqual(len(run(3)), 1)
        self.assertEqual(run(4), [])

    @staticmethod
    def _script_error(n, message):
        # A failed script as Claude Code records it: a virtual REPL call with
        # no input under a message id of its own, its result the error text.
        return call(f"uuid-err-{n}", f"repl-error-{n}", "REPL", {}, message)

    def test_A2_error_records_of_different_scripts_are_no_retry(self):
        # Seen in a stored transcript on 2026-11-26: three scripts failing
        # with three unrelated errors within five messages.
        evs = []
        for n, error in enumerate(
            ["Error: tail anchor", "Nothing ran", "Error: edit 1 of 2"]
        ):
            evs += self._script(
                f"msg_{n}", f"toolu_{n}", [f"gh pr view {n}"], code=f"script {n}"
            )
            evs += self._script_error(n, error)
        # The fixture's Poll repeats in each message, so A2 rightly flags it.
        tools_flagged = [f["tool"] for f in detect.signal_retry_clusters(_uses(evs))]
        self.assertEqual(tools_flagged, ["Poll"])

    def test_error_record_takes_no_message_of_its_own(self):
        # Three scripts run one command; two Reads sit between the first two.
        # Counted as messages, the third call comes four messages after the
        # first, so A2 fires. Each error record counted as a message would
        # push the span to six.
        evs = []
        for n in range(3):
            evs += self._script(f"msg_{n}", f"toolu_{n}", ["gh pr view 7"])
            evs += self._script_error(n, "Error: x")
            if n == 0:
                for k in range(2):
                    evs += call(
                        f"m_read{k}", f"t_read{k}", "Read", {"file_path": f"/f{k}"}
                    )
        uses = _uses(evs)
        errors = [u for u in uses if u[1] == "REPL" and not u[2]]
        self.assertEqual([u.message_id for u in errors], ["msg_0", "msg_1", "msg_2"])
        self.assertIn(
            "gh pr view", [f["tool"] for f in detect.signal_retry_clusters(uses)]
        )

    def test_A2_compares_the_description_of_other_tools(self):
        # For an MCP tool the description is a real argument.
        evs = []
        for n in range(3):
            evs += call(
                f"msg_{n}",
                f"t{n}",
                "mcp__tt__log_time",
                {"ticket": "X-1", "description": f"work {n}"},
                "{}",
            )
        self.assertEqual(detect.signal_retry_clusters(_uses(evs)), [])

    def test_A2_orders_calls_by_message(self):
        # The late call of a detached script, at event 2 of message 1, is read
        # after a call of message 6: in message order the span is six.
        cmd = {"command": "gh pr view 7"}
        uses = [
            (0, "Bash", cmd, "", False),
            (12, "Bash", cmd, "", False),
            (2, "Bash", cmd, "", False),
        ]
        self.assertEqual(detect.signal_retry_clusters(uses), [])

    def test_A2_window_counts_messages_without_blocks(self):
        # A message whose content is a string, and an event marked only by its
        # type, are messages too: four of them push the third call out.
        def text_message(n, envelope):
            if envelope == "empty":
                return {
                    "type": "assistant",
                    "message": {"role": "assistant", "id": f"s{n}", "content": ""},
                }
            if envelope == "string":
                return {
                    "type": "assistant",
                    "message": {"role": "assistant", "id": f"s{n}", "content": "ok"},
                }
            return {
                "type": "assistant",
                "message": {"id": f"s{n}", "content": [{"type": "text", "text": "ok"}]},
            }

        for envelope in ("string", "empty", "type"):
            with self.subTest(envelope=envelope):
                evs = []
                for n in range(3):
                    evs += bash(f"m{n}", f"t{n}", "gh pr view 7", "{}")
                    if n == 1:
                        evs += [text_message(k, envelope) for k in range(4)]
                self.assertEqual(detect.signal_retry_clusters(_uses(evs)), [])

    def test_A2_ignores_the_bash_description(self):
        evs = []
        for n in range(3):
            evs += call(
                f"msg_{n}",
                f"t{n}",
                "Bash",
                {"command": "gh pr view 7", "description": f"look {n}"},
                "{}",
            )
        self.assertEqual(len(detect.signal_retry_clusters(_uses(evs))), 1)

    def test_A5_run_mixing_one_batch_and_two_singles_counts_messages(self):
        # Two parallel Reads (one message) then two single-call messages:
        # three messages, four calls -> still a sequential run of three.
        evs = [
            *call("m_a", "t0", "Read", {"file_path": "/0"}),
            *call("m_a", "t1", "Read", {"file_path": "/1"}),
            *call("m_b", "t2", "Read", {"file_path": "/2"}),
            *call("m_c", "t3", "Read", {"file_path": "/3"}),
        ]
        findings = detect.signal_sequential_parallelizable(_uses(evs))
        self.assertEqual(len(findings), 1, findings)
        self.assertEqual(findings[0]["assistant_messages"], [0, 4, 6])

    def test_extract_tool_uses_carries_the_message_id(self):
        uses = _uses(self.A5_REPRODUCER)
        self.assertEqual([len(u) for u in uses], [5, 5, 5])
        self.assertEqual([u.message_id for u in uses], ["msg_1"] * 3)


# --- A-F5: `git -C <dir>` / `git -c k=v` before the subcommand -------------------


def a14(evs):
    return detect.signal_main_branch_work(_uses(evs))


class TestGitGlobalOptions(unittest.TestCase):
    # a14c.jsonl
    A14C_REPRODUCER: ClassVar[list[dict]] = [
        user("commit it"),
        *bash(
            "m1",
            "g1",
            "git -C /p/proj/main status",
            "On branch main\nnothing to commit",
        ),
        *bash(
            "m2",
            "g2",
            "git -C /p/proj/main commit -m x",
            "[main 1a2b3c4] x\n 1 file changed",
        ),
        *bash(
            "m3",
            "g3",
            "git -C /p/proj/main push origin main",
            "To github.com:o/r.git\n   0000000..1a2b3c4  main -> main",
        ),
        *bash("m4", "g4", "git push origin main", "ok"),
    ]

    def test_A14_dash_C_commit_and_push_on_main_are_reported(self):
        commands = [f["command"] for f in a14(self.A14C_REPRODUCER)]
        self.assertEqual(
            commands,
            [
                "git -C /p/proj/main commit -m x",
                "git -C /p/proj/main push origin main",
                "git push origin main",
            ],
        )

    def test_command_shape_skips_git_global_options(self):
        """A2/A19 group by shape; `git -C <dir> push` is `git push`, not `git`."""
        self.assertEqual(
            detect.command_shapes("git -C /p/proj/main push origin main"), ["git push"]
        )
        self.assertEqual(
            detect.command_shapes("git -c core.pager=cat -C /p log -1"), ["git log"]
        )

    def test_A15_dash_C_commit_with_bot_attribution_fires(self):
        cmd = 'git -C /p/proj commit -m "fix: x\n\nCo-Authored-By: Claude <noreply@anthropic.com>"'
        findings = detect.signal_bot_attribution(
            [(0, "Bash", {"command": cmd}, "", False)]
        )
        self.assertEqual([f["signal"] for f in findings], ["A15"])

    def test_A17_failed_dash_C_push_fires(self):
        use = (
            0,
            "Bash",
            {"command": "git -C /p/proj push origin feat"},
            "rejected",
            True,
        )
        findings = detect.signal_upstream_failure([use])
        self.assertEqual([f["signal"] for f in findings], ["A17"])

    def test_A14_dash_c_config_before_commit_on_main_fires(self):
        evs = bash("m1", "g1", "git status", "On branch main")
        evs += bash(
            "m2",
            "g2",
            "git -c user.name=x -c user.email=y commit -m x",
            "1 file changed",
        )
        self.assertEqual(len(a14(evs)), 1)

    def test_A14_dash_C_push_of_a_feature_branch_does_not_fire(self):
        # "main" sits in the -C path, before the subcommand.
        evs = bash("m1", "g1", "git -C /p/proj/main push origin feat", "ok")
        self.assertEqual(a14(evs), [])

    def test_A14_dash_C_checkout_main_then_commit_fires(self):
        evs = bash(
            "m1", "g1", "git -C /p/proj checkout main", "Your branch is up to date."
        )
        evs += bash("m2", "g2", "git -C /p/proj commit -m x", "1 file changed")
        self.assertEqual(len(a14(evs)), 1)

    def test_A14_dash_C_worktree_add_feature_branch_does_not_fire(self):
        # The repository's own convention: add a feature worktree from .bare.
        evs = bash("m1", "g1", "git status", "On branch main")
        evs += bash(
            "m2",
            "g2",
            "git -C .bare worktree add ../feat -b feat origin/main",
            "Preparing worktree (new branch 'feat')",
        )
        evs += bash("m3", "g3", "git commit -m x", "1 file changed")
        self.assertEqual(a14(evs), [])

    def test_A14_worktree_add_with_dash_b_after_the_path_does_not_fire(self):
        evs = bash("m1", "g1", "git status", "On branch main")
        evs += bash(
            "m2",
            "g2",
            "git worktree add ../feat -b feat origin/main",
            "Preparing worktree (new branch 'feat')",
        )
        evs += bash("m3", "g3", "git commit -m x", "1 file changed")
        self.assertEqual(a14(evs), [])

    def test_A14_dash_C_worktree_add_existing_branch_does_not_fire(self):
        evs = bash("m1", "g1", "git status", "On branch main")
        evs += bash(
            "m2", "g2", "git -C .bare worktree add ../feat feat", "Preparing worktree"
        )
        evs += bash("m3", "g3", "git commit -m x", "1 file changed")
        self.assertEqual(a14(evs), [])


# --- A-F6: `git checkout <ref> -- <path>` restores a file, it does not switch ----


class TestCheckoutPathIsNotASwitch(unittest.TestCase):
    # a14b.jsonl
    A14B_REPRODUCER: ClassVar[list[dict]] = [
        user("commit the fix"),
        *bash("m0", "h0", "git checkout -b feat", "Switched to a new branch 'feat'"),
        *bash(
            "m1", "h1", "git checkout main -- src/app.py", "Updated 1 path from 1a2b3c4"
        ),
        *bash(
            "m2",
            "h2",
            "git commit -m 'fix: restore app.py'",
            "[feat 5d6e7f8] fix: restore app.py",
        ),
    ]

    def test_A14_path_restore_from_main_then_commit_does_not_fire(self):
        self.assertEqual(a14(self.A14B_REPRODUCER), [])

    def test_A14_path_restore_without_branch_in_commit_output_does_not_fire(self):
        # Same as the reproducer, but the commit output names no branch, so only
        # the `--` rule can keep the tracked branch on feat.
        evs = bash(
            "m0", "h0", "git checkout -b feat", "Switched to a new branch 'feat'"
        )
        evs += bash("m1", "h1", "git checkout main -- src/app.py", "Updated 1 path")
        evs += bash("m2", "h2", "git commit -m x", "1 file changed")
        self.assertEqual(a14(evs), [])

    def test_A14_path_restore_on_main_keeps_main(self):
        # The mirror: `git checkout -- f` while on main must not read as a
        # switch to a branch called `f`, which silenced the later commit.
        evs = bash("m0", "h0", "git status", "On branch main")
        evs += bash("m1", "h1", "git checkout -- src/app.py", "Updated 1 path")
        evs += bash("m2", "h2", "git commit -m x", "1 file changed")
        self.assertEqual(len(a14(evs)), 1)

    def test_A14_restore_then_real_switch_in_one_command(self):
        evs = bash(
            "m0", "h0", "git checkout -b feat", "Switched to a new branch 'feat'"
        )
        evs += bash("m1", "h1", "git checkout main -- a.py && git checkout main", "")
        evs += bash("m2", "h2", "git commit -m x", "1 file changed")
        self.assertEqual(len(a14(evs)), 1)

    def test_A14_commit_output_naming_main_fires_without_prior_tracking(self):
        evs = bash("m0", "h0", "git commit -m x", "[main 1a2b3c4] x\n 1 file changed")
        self.assertEqual(len(a14(evs)), 1)

    def test_A14_root_commit_output_naming_main_fires(self):
        evs = bash("m0", "h0", "git commit -m x", "[main (root-commit) 1a2b3c4] x")
        self.assertEqual(len(a14(evs)), 1)

    def test_A14_detached_head_commit_does_not_fire(self):
        evs = bash("m0", "h0", "git status", "On branch main")
        evs += bash("m1", "h1", "git commit -m x", "[detached HEAD 1a2b3c4] x")
        self.assertEqual(a14(evs), [])


# --- A-F11: paging through a file is not re-reading it ----------------------------


def read(msg_id, tool_id, path, **rng):
    return call(msg_id, tool_id, "Read", {"file_path": path, **rng}, "...")


def a12(evs):
    return detect.signal_reread_same_file(_uses(evs))


class TestPagedReads(unittest.TestCase):
    # a12.jsonl
    A12_REPRODUCER: ClassVar[list[dict]] = [
        user("review big.py"),
        *read("m0", "r0", "/r/big.py", offset=1, limit=700),
        *read("m1", "r1", "/r/big.py", offset=700, limit=750),
        *read("m2", "r2", "/r/big.py", offset=1450, limit=740),
    ]

    def test_A12_consecutive_ranges_are_not_a_reread(self):
        self.assertEqual(a12(self.A12_REPRODUCER), [])

    def test_A12_default_read_then_next_page_is_not_a_reread(self):
        # Read defaults to 2000 lines; the next page starts at the boundary.
        evs = read("m0", "r0", "/f") + read("m1", "r1", "/f", offset=2000)
        self.assertEqual(a12(evs), [])

    def test_A12_overlapping_ranges_fire(self):
        evs = read("m0", "r0", "/f", offset=1, limit=700)
        evs += read("m1", "r1", "/f", offset=600, limit=200)
        self.assertEqual([f["turns"] for f in a12(evs)], [[0, 2]])

    def test_A12_whole_file_after_a_range_fires(self):
        evs = read("m0", "r0", "/f", offset=1, limit=700) + read("m1", "r1", "/f")
        self.assertEqual(len(a12(evs)), 1)

    def test_A12_same_whole_file_twice_fires(self):
        evs = read("m0", "r0", "/f") + read("m1", "r1", "/f")
        self.assertEqual(len(a12(evs)), 1)

    def test_A12_overlap_with_an_earlier_non_adjacent_read_fires(self):
        evs = read("m0", "r0", "/f", offset=1, limit=100)
        evs += read("m1", "r1", "/f", offset=500, limit=100)
        evs += read("m2", "r2", "/f", offset=50, limit=10)
        self.assertEqual(len(a12(evs)), 1)

    def test_A12_edit_between_overlapping_reads_does_not_fire(self):
        evs = read("m0", "r0", "/f", offset=1, limit=700)
        evs += call("m1", "e1", "Edit", {"file_path": "/f"})
        evs += read("m2", "r2", "/f", offset=600, limit=200)
        self.assertEqual(a12(evs), [])


# --- A-F12: malformed lines must not crash the run ---------------------------------


class TestMalformedTranscriptLines(unittest.TestCase):
    HI = '{"type": "user", "message": {"role": "user", "content": "hi"}}'
    CASES: ClassVar[dict[str, list[str]]] = {
        "bad_null_msg": [HI, '{"type":"user","message":null}'],
        "bad_nondict": [HI, "[1,2]"],
        "bad_toolu_noid": [
            HI,
            '{"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "Bash", "input": {}}]}}',
        ],
        "bad_input_null": [
            HI,
            '{"type": "assistant", "message": {"id": "m", "role": "assistant", "content": [{"type": "tool_use", "id": "x", "name": "Bash", "input": null}]}}',
            '{"type": "user", "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "x", "content": "ok", "is_error": false}]}}',
        ],
    }

    def test_each_malformed_shape_exits_cleanly(self):
        for name, lines in self.CASES.items():
            with self.subTest(name):
                proc = _run_cli(lines)
                self.assertEqual(proc.returncode, 0, proc.stderr)
                self.assertNotIn("Traceback", proc.stderr)
                json.loads(proc.stdout)

    def test_load_jsonl_keeps_only_objects(self):
        path = _write(self.CASES["bad_nondict"] + ['"a string"', "3"])
        try:
            events = detect.load_jsonl(path)
        finally:
            path.unlink(missing_ok=True)
        self.assertEqual(len(events), 1)
        self.assertTrue(all(isinstance(e, dict) for e in events))


class TestUnsupportedTranscriptCoverage(unittest.TestCase):
    """An unread rollout is not evidence that a session was friction-free."""

    HI = '{"type":"user","message":{"content":"hi"}}'

    CODEX_ROWS: ClassVar[list[dict]] = [
        {"type": "session_meta", "payload": {"id": "redacted-session"}},
        {
            "type": "response_item",
            "payload": {
                "type": "message",
                "role": "user",
                "content": [{"type": "input_text", "text": "ALLES erledigt?"}],
            },
        },
        {
            "type": "response_item",
            "payload": {
                "type": "custom_tool_call",
                "name": "exec",
                "input": 'text(await tools.exec_command({cmd:"git status"}));',
            },
        },
    ]

    def test_native_codex_rollout_fails_explicitly_instead_of_reporting_clean(self):
        proc = _run_cli([json.dumps(row) for row in self.CODEX_ROWS])
        self.assertEqual(proc.returncode, 2)
        report = json.loads(proc.stdout)
        self.assertEqual(report["coverage"]["status"], "unsupported")
        self.assertIsNone(report["findings_total"])
        self.assertIn("Codex", proc.stderr)
        self.assertIn("adapter", proc.stderr)

    def test_one_supported_message_does_not_hide_native_codex_records(self):
        proc = _run_cli([self.HI, *(json.dumps(row) for row in self.CODEX_ROWS)])
        self.assertEqual(proc.returncode, 2)
        self.assertEqual(json.loads(proc.stdout)["coverage"]["status"], "unsupported")

    def test_unknown_nonempty_object_format_fails_without_scanning(self):
        proc = _run_cli(['{"role":"user","text":"not the supported format"}'])
        self.assertEqual(proc.returncode, 2)
        report = json.loads(proc.stdout)
        self.assertEqual(report["coverage"]["recognized_events"], 0)
        self.assertIsNone(report["findings_total"])

    def test_non_string_event_types_fail_cleanly(self):
        for kind in ([], {}, None, 17):
            with self.subTest(kind=kind):
                row = {"type": kind, "message": {"content": []}}
                proc = _run_cli([json.dumps(row)])
                self.assertEqual(proc.returncode, 2)
                self.assertEqual(
                    json.loads(proc.stdout)["coverage"]["status"], "unsupported"
                )
                self.assertNotIn("Traceback", proc.stderr)

    def test_supported_claude_with_metadata_is_still_scanned(self):
        proc = _run_cli(['{"type":"system","subtype":"turn_duration"}', self.HI])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(json.loads(proc.stdout)["coverage"]["status"], "supported")

    def test_supported_tool_only_cursor_shape_is_still_scanned(self):
        events = [
            {
                "type": "assistant",
                "message": {
                    "content": [
                        {
                            "type": "tool_use",
                            "name": "Shell",
                            "input": {"command": "git status"},
                        }
                    ]
                },
            }
        ]
        proc = _run_cli([json.dumps(row) for row in events])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(json.loads(proc.stdout)["tool_uses"], 1)

    def test_supported_pending_tool_is_not_misclassified_as_unknown(self):
        events = call("m1", "t1", "Bash", {"command": "git status"})[:1]
        proc = _run_cli([json.dumps(row) for row in events])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(json.loads(proc.stdout)["coverage"]["status"], "supported")

    def test_empty_and_unparseable_inputs_keep_the_loader_contract(self):
        for lines in ([], [""], ["not json", "[1,2]", "null"]):
            with self.subTest(lines=lines):
                proc = _run_cli(lines)
                self.assertEqual(proc.returncode, 0, proc.stderr)
                self.assertEqual(json.loads(proc.stdout)["coverage"]["status"], "empty")


# --- A-F13: --help names every signal the default run executes --------------------


class TestDocstringNamesEverySignal(unittest.TestCase):
    def test_every_signal_func_is_listed_in_the_module_docstring(self):
        doc = detect.__doc__ or ""
        missing = [
            sid
            for sid in detect.SIGNAL_FUNCS
            if not re.search(rf"^\s+{sid}\s", doc, re.MULTILINE)
        ]
        self.assertEqual(missing, [])


if __name__ == "__main__":
    unittest.main()
