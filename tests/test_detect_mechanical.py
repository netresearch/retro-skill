# SPDX-License-Identifier: MIT
# SPDX-FileCopyrightText: Lufox Digital GmbH

"""Smoke tests for skills/retro/scripts/detect-mechanical.py.

Builds tiny synthetic JSONL transcripts and asserts the detector fires the
expected signal. Not exhaustive — one synthetic case per implemented signal.
"""

from __future__ import annotations

import importlib.util
import json
import tempfile
import unittest
from pathlib import Path


def load_detect_module():
    """Import skills/retro/scripts/detect-mechanical.py despite its hyphenated filename."""
    repo_root = Path(__file__).resolve().parent.parent
    src = repo_root / "skills" / "retro" / "scripts" / "detect-mechanical.py"
    spec = importlib.util.spec_from_file_location("detect_mechanical", src)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


detect = load_detect_module()


def write_jsonl(events: list[dict]) -> Path:
    tmp = tempfile.NamedTemporaryFile(mode="w", suffix=".jsonl", delete=False)  # noqa: SIM115 -- path returned for later use; caller unlinks
    for ev in events:
        tmp.write(json.dumps(ev) + "\n")
    tmp.close()
    return Path(tmp.name)


def user_msg(text: str) -> dict:
    return {"type": "user", "message": {"content": [{"type": "text", "text": text}]}}


def tool_use_pair(
    tool_id: str, name: str, input_: dict, result_text: str, is_error: bool = False
) -> list[dict]:
    return [
        {
            "type": "assistant",
            "message": {
                "content": [
                    {"type": "tool_use", "id": tool_id, "name": name, "input": input_}
                ]
            },
        },
        {
            "type": "user",
            "message": {
                "content": [
                    {
                        "type": "tool_result",
                        "tool_use_id": tool_id,
                        "content": result_text,
                        "is_error": is_error,
                    }
                ]
            },
        },
    ]


class TestSchichtA(unittest.TestCase):
    def assert_signal(self, events: list[dict], expected_signal: str):
        signals = self._run_all(events)
        self.assertIn(
            expected_signal, signals, f"expected {expected_signal} in {signals}"
        )

    def assert_not_signal(self, events: list[dict], unexpected_signal: str):
        signals = self._run_all(events)
        self.assertNotIn(
            unexpected_signal, signals, f"unexpected {unexpected_signal} in {signals}"
        )

    def _run_all(self, events: list[dict], rules_text: str = "") -> set:
        path = write_jsonl(events)
        try:
            events_loaded = detect.load_jsonl(path)
            user_texts = detect.extract_user_texts(events_loaded)
            assistant_texts = detect.extract_assistant_texts(events_loaded)
            tool_uses = detect.extract_tool_uses(events_loaded)
            bypass_from = detect.bypass_permissions_from(events_loaded)
            findings = []
            for func in detect.SIGNAL_FUNCS.values():
                if func in (
                    detect.signal_user_corrections,
                    detect.signal_prompt_repetition,
                    detect.signal_prompt_sequence_repetition,
                ):
                    findings.extend(func(user_texts))
                elif func is detect.signal_skill_reminder_vs_invoke:
                    findings.extend(func(events_loaded))
                elif func is detect.signal_tool_count_vs_task:
                    findings.extend(func(tool_uses, user_texts))
                elif func is detect.signal_skipped_verification:
                    findings.extend(func(assistant_texts, tool_uses))
                elif func is detect.signal_wrong_tool_choice:
                    findings.extend(func(tool_uses, bypass_from))
                elif func is detect.signal_rule_exists_but_violated:
                    # Schicht C: takes the accumulated findings plus the rules
                    # text, not tool_uses. Run last, like main() does.
                    continue
                else:
                    findings.extend(func(tool_uses))
            findings.extend(
                detect.signal_rule_exists_but_violated(findings, rules_text)
            )
            return {f["signal"] for f in findings}
        finally:
            path.unlink(missing_ok=True)

    def test_A1_tool_error(self):
        evs = tool_use_pair(
            "u1", "Bash", {"command": "exit 1"}, "Exit code 1\nerror", is_error=True
        )
        self.assert_signal(evs, "A1")

    def test_A1_benign_error_word_does_not_fire(self):
        # Success output containing the word "error" must not be flagged.
        for txt in (
            "0 errors, all checks passed",
            "No errors found.",
            "lint: error-free",
            "Good signature from key",
        ):
            evs = tool_use_pair(
                "u1", "Bash", {"command": "make lint"}, txt, is_error=False
            )
            self.assert_not_signal(evs, "A1")

    def test_A1_real_error_text_fires_without_flag(self):
        # A genuine error marker fires even when is_error is not set.
        evs = tool_use_pair(
            "u1",
            "Bash",
            {"command": "git status"},
            "fatal: not a git repository",
            is_error=False,
        )
        self.assert_signal(evs, "A1")

    def test_A1_code_grep_mentioning_error_does_not_fire(self):
        # Grepping code that mentions error handling is not a tool error.
        evs = tool_use_pair(
            "u1",
            "Grep",
            {"pattern": "Error"},
            "src/Handler.php: class ErrorHandler {",
            is_error=False,
        )
        self.assert_not_signal(evs, "A1")

    def test_A1_is_error_flag_trusted_despite_benign_text(self):
        # An explicit harness failure must fire even if output reads benign.
        evs = tool_use_pair(
            "u1", "Bash", {"command": "make check"}, "0 errors", is_error=True
        )
        self.assert_signal(evs, "A1")

    def test_A1_a_planned_wait_is_no_error(self):
        for command in (
            "timeout 420 tail -f /dev/null",
            "timeout 2m tail -f /dev/null;",
            # As Claude Code recorded it for a script that uses .cwd().
            "cd '/home/cybot/projects' && timeout 60 tail -f /dev/null",
            r"cd '/home/o'\''brien' && timeout 60 tail -f /dev/null",
        ):
            with self.subTest(command=command):
                evs = tool_use_pair(
                    "u1", "Bash", {"command": command}, "Exit code 124", is_error=True
                )
                self.assert_not_signal(evs, "A1")

    def test_A1_a_run_out_of_time_or_a_failed_wait_is_an_error(self):
        for command, result in (
            ("timeout 60 make check", "Exit code 124"),
            ("timeout 60 tail -f app.log", "Exit code 124"),
            ("make check; timeout 60 tail -f /dev/null", "Exit code 124"),
            ("timeout 60 tail -f /dev/null && make check", "Exit code 124"),
            ("cd '/p' && timeout 60 make check", "Exit code 124"),
            ("cd '/p' && make && timeout 60 tail -f /dev/null", "Exit code 124"),
            ("cd '/p' && timeout 60 tail -f /dev/null && make", "Exit code 124"),
            ("cd '/p'; timeout 60 tail -f /dev/null", "Exit code 124"),
            ("cd '/p'$(make)'/q' && timeout 60 tail -f /dev/null", "Exit code 124"),
            ("cd $(make) && timeout 60 tail -f /dev/null", "Exit code 124"),
            ("cd\n'/p' && timeout 60 tail -f /dev/null", "Exit code 124"),
            ("timeout 60 tail -f /dev/null", "Exit code 137"),
            ("timeout 60 tail -f /dev/null", "Exit code 124\ntail: error"),
        ):
            with self.subTest(command=command, result=result):
                evs = tool_use_pair(
                    "u1", "Bash", {"command": command}, result, is_error=True
                )
                self.assert_signal(evs, "A1")

    def test_A11_head_on_repo_file_fires(self):
        evs = tool_use_pair(
            "h", "Bash", {"command": "head -60 tests/smoke.sh"}, "#!/usr/bin/env bash"
        )
        self.assert_signal(evs, "A11")

    def test_A11_head_on_repo_file_before_semicolon_still_fires(self):
        # The misuse is the first statement; the call doing something else
        # afterwards must not hide it.
        evs = tool_use_pair(
            "h",
            "Bash",
            {"command": "head -60 tests/smoke.sh; echo done"},
            "#!/usr/bin/env bash",
        )
        self.assert_signal(evs, "A11")

    def test_A11_loop_redirect_is_not_the_bodys_file_argument(self):
        # Segments split at `| || && ;` only, so a loop's own redirect trails
        # into the segment holding the body's sed/awk. Attributing it there
        # reports the data-tools-prescribed form — jq reads the file, sed
        # edits the stream — as a violation of data-tools, and a run of them
        # drives C6 to demand a gate against correct behaviour.
        evs = tool_use_pair(
            "r",
            "Bash",
            {
                "command": 'while read -r l; do V=$(jq -r .b <<<"$l" '
                "| sed 's|release/||'); done < data/opened.jsonl"
            },
            "ok",
        )
        self.assert_not_signal(evs, "A11")

    def test_A11_every_redirect_spelling_is_recognised(self):
        # shlex with punctuation_chars emits `&>>`, `>|`, `>&`, `<&` and `<>`
        # as single tokens. An enumerated set misses whichever nobody thought
        # of, and each miss restores the false positive for that one spelling,
        # so the shapes are asserted rather than the membership list.
        for op in (">", ">>", "&>>", ">|", ">&", "<&", "<>", "2>", "<<<"):
            with self.subTest(op=op):
                evs = tool_use_pair(
                    "r",
                    "Bash",
                    {"command": f"sed 's/x/y/' {op} data/out.jsonl"},
                    "ok",
                )
                self.assert_not_signal(evs, "A11")

    def test_A11_sed_line_range_read_does_not_fire(self):
        # `sed -n '1,80p' compose.yml` asks for a range of LINES. It keeps
        # comments and ordering, has no field to extract, and yq cannot answer
        # it at all. Reporting it feeds C6, which then demands a gate against
        # reading a file. 9 of the 15 A11 hits in the session that produced
        # this test were this shape.
        for script in ("1,80p", "75,80p", "5p", "$p", "12,+3p"):
            with self.subTest(script=script):
                evs = tool_use_pair(
                    "s",
                    "Bash",
                    {"command": f"sed -n '{script}' compose.yml"},
                    "services:",
                )
                self.assert_not_signal(evs, "A11")

    def test_A11_sed_script_that_is_not_a_bare_line_address_still_fires(self):
        # Guards the exemption above: only a line address qualifies. A content
        # address selects by value and a substitution edits, which is what A11
        # exists for.
        for script in ("/^name:/p", "1,80s/a/b/p"):
            with self.subTest(script=script):
                evs = tool_use_pair(
                    "s", "Bash", {"command": f"sed -n '{script}' compose.yml"}, "x"
                )
                self.assert_signal(evs, "A11")

    def test_A11_sed_i_substitution_does_not_fire(self):
        # A line-precise `sed -i` on a structured file is what the data-tools
        # rule prescribes: jq and json.dumps re-emit the whole document in
        # their own formatting, so a three-line change lands as a full-file
        # diff. Flagging it argued, through C6, for a gate against following
        # the rule. All three shapes below are real version bumps from the
        # session that produced this test.
        for command in (
            'sed -i \'s/"version": "1.8.5"/"version": "1.8.6"/\' plugin.json',
            "sed -i 's/0.3.11/0.3.12/' Documentation/guides.xml",
            "sed -i '5s/a/b/' data.json",
            "sed -i '/^key:/s/a/b/' conf.yml",
        ):
            with self.subTest(command=command):
                evs = tool_use_pair("e", "Bash", {"command": command}, "ok")
                self.assert_not_signal(evs, "A11")

    def test_A11_global_substitution_still_fires(self):
        # The `g` flag is where the exemption stops. Without it a substitution
        # replaces at most once per line; with it the command sweeps every
        # occurrence anywhere in the document, keys and comments included.
        # `test_A11_sed_with_pipes_in_program` asserts the same shape and is
        # the test that caught the first version of this exemption being too
        # wide.
        for command in (
            "sed -i 's|foo|bar|g' config.yaml",
            "sed -i 's/a/b/g' data.json",
        ):
            with self.subTest(command=command):
                evs = tool_use_pair("e", "Bash", {"command": command}, "ok")
                self.assert_signal(evs, "A11")

    def test_A11_trailing_unstructured_filename_is_not_a_second_script(self):
        # sed reads `script file...`, and a release bump often names two files
        # of which only one is structured. Parsing the second as a script
        # would fail the check and restore the false positive.
        evs = tool_use_pair(
            "e",
            "Bash",
            {
                "command": "sed -i 's/0.3.11/0.3.12/' ext_emconf.php Documentation/guides.xml"
            },
            "ok",
        )
        self.assert_not_signal(evs, "A11")

    def test_A11_sed_i_with_a_second_command_still_fires(self):
        # Two ways a destructive command rode in behind a substitution, both
        # found in review: a second `-e` script that the parser never looked
        # at, and a `;d` that the flag parse accepted as flags.
        for command in (
            "sed -i -e 's/a/b/' -e 'd' data.json",
            "sed -i 's/a/b/;d' data.json",
        ):
            with self.subTest(command=command):
                evs = tool_use_pair("e", "Bash", {"command": command}, "ok")
                self.assert_signal(evs, "A11")

    def test_A11_single_substitution_behind_dash_e_is_still_exempt(self):
        # Guards the parser rewrite: one `-e` is the ordinary spelling, and a
        # numeric occurrence flag is a substitution flag, not another command.
        for command in ("sed -i -e 's/a/b/' data.json", "sed -i 's/a/b/2' data.json"):
            with self.subTest(command=command):
                evs = tool_use_pair("e", "Bash", {"command": command}, "ok")
                self.assert_not_signal(evs, "A11")

    def test_A11_sed_i_that_is_not_a_substitution_still_fires(self):
        # Narrow on purpose: a delete shows nothing about what happens to the
        # document, and `-f` puts the script in a file this cannot read. Both
        # keep the finding.
        for command in ("sed -i '5d' data.json", "sed -i -f edit.sed data.json"):
            with self.subTest(command=command):
                evs = tool_use_pair("e", "Bash", {"command": command}, "ok")
                self.assert_signal(evs, "A11")

    def test_A11_substitution_without_in_place_still_fires(self):
        # Without -i the file is read and the result goes elsewhere, which is
        # the reading case A11 exists for.
        evs = tool_use_pair("e", "Bash", {"command": "sed 's/a/b/' data.json"}, "ok")
        self.assert_signal(evs, "A11")

    def test_A11_sed_without_an_actual_address_still_fires(self):
        # A bare `p` prints the whole file and is not a line address, so it
        # must not ride the exemption written for one. Found by review: the
        # first regex made both the digits and the `$` optional.
        evs = tool_use_pair("s", "Bash", {"command": "sed -n 'p' compose.yml"}, "x")
        self.assert_signal(evs, "A11")

    def test_A11_sed_with_a_second_script_still_fires(self):
        # Only the first script was validated, so an address in front of an
        # edit bought the whole call an exemption. Both spellings carry two
        # scripts — separate and bundled.
        for command in (
            "sed -n -e '1,80p' -e 's/x/y/' compose.yml",
            "sed -ne '1,80p' -e 's/x/y/' compose.yml",
        ):
            with self.subTest(command=command):
                evs = tool_use_pair("s", "Bash", {"command": command}, "x")
                self.assert_signal(evs, "A11")

    def test_A11_single_script_behind_dash_e_is_still_a_read(self):
        # Guards the counter above: one `-e` is the ordinary spelling of the
        # same read, and a long option that merely contains an "e" is not a
        # script option.
        for command in (
            "sed -n -e '1,80p' compose.yml",
            "sed -n --regexp-extended '1,80p' compose.yml",
        ):
            with self.subTest(command=command):
                evs = tool_use_pair("s", "Bash", {"command": command}, "x")
                self.assert_not_signal(evs, "A11")

    def test_A11_sed_line_address_without_quiet_flag_still_fires(self):
        # Without -n sed prints every line anyway, so an explicit address is
        # doing something other than paging through the file.
        evs = tool_use_pair("s", "Bash", {"command": "sed '1,80p' compose.yml"}, "x")
        self.assert_signal(evs, "A11")

    def test_A11_awk_reading_the_structured_file_still_fires(self):
        # Guards the fix above: the genuine misuse must survive it.
        evs = tool_use_pair(
            "a", "Bash", {"command": "awk -F: '{print $1}' data/plan.jsonl"}, "ok"
        )
        self.assert_signal(evs, "A11")

    def test_A11_tail_on_background_task_output_does_not_fire(self):
        # Read addresses files in the project and has no last-N-lines mode;
        # polling a background task's output with tail is what the harness
        # gate explicitly permits, so flagging it reports the rule's own
        # allowance as friction — and feeds C6 with it.
        evs = tool_use_pair(
            "t",
            "Bash",
            {"command": "tail -20 /tmp/claude-1001/proj/tasks/abc123.output"},
            "CHECKS EXIT: 0",
        )
        self.assert_not_signal(evs, "A11")

    def test_A11_scratchpad_read_via_shell_variable_does_not_fire(self):
        # The exemption is path-literal, and the scratchpad path is long enough
        # that assigning it once and reading "$S/out.txt" is the idiomatic form
        # the harness asks for. Matching the raw token misses the "/tmp/" the
        # exemption looks for, so the better the scratchpad discipline the more
        # false positives — and C6 reads a run of them as "the prose rule
        # failed, propose a gate" for a gate that already exists and works.
        evs = tool_use_pair(
            "t",
            "Bash",
            {"command": ('S=/tmp/claude-1001/proj/scratchpad; cat "$S/test-red.txt"')},
            "ok",
        )
        self.assert_not_signal(evs, "A11")

    def test_A11_scratchpad_outside_tmp_does_not_fire(self):
        # The scratchpad is not always rooted under /tmp — a harness may put it
        # in a cache directory. The exemption has to name the scratchpad itself,
        # not only the one prefix it usually sits behind; without that this read
        # is reported as friction and feeds C6 exactly like the /tmp case.
        evs = tool_use_pair(
            "t",
            "Bash",
            {"command": "cat /home/u/.cache/agent/sess/scratchpad/notes.md"},
            "ok",
        )
        self.assert_not_signal(evs, "A11")

    def test_A11_short_variable_does_not_eat_a_longer_name(self):
        # A per-name str.replace has no word boundary, so S assigned before SRC
        # rewrites "$SRC/main.go" to "/tmp/aRC/main.go" and a project file stops
        # being reported. The losing order is the common one — the short
        # scratchpad variable is the one assigned first.
        evs = tool_use_pair(
            "t",
            "Bash",
            {"command": "S=/tmp/a; SRC=/home/u/repo; cat $SRC/main.go"},
            "package main",
        )
        self.assert_signal(evs, "A11")

    def test_A11_variable_name_is_matched_whole(self):
        # The shell reads "$Sfoo" as the variable Sfoo, which is unset here.
        evs = tool_use_pair(
            "t",
            "Bash",
            {"command": "S=/tmp/a; cat $Sfoo/repo/main.go"},
            "package main",
        )
        self.assert_signal(evs, "A11")

    def test_A11_assignment_after_the_read_does_not_exempt_it(self):
        # Assignments take effect as the command runs: this cat read $S unset.
        evs = tool_use_pair(
            "t",
            "Bash",
            {"command": "cat $S/main.go; S=/tmp/scratch"},
            "package main",
        )
        self.assert_signal(evs, "A11")

    def test_A11_assignment_shaped_argument_does_not_register(self):
        # shlex strips quotes, so without an assignment-prefix rule the quoted
        # text — and a heredoc body — would be read as environment.
        evs = tool_use_pair(
            "t",
            "Bash",
            {"command": 'echo "S=/tmp/a"; cat $S/repo/main.go'},
            "package main",
        )
        self.assert_signal(evs, "A11")

    def test_A11_unresolvable_value_does_not_register(self):
        # A value needing the shell to evaluate cannot be resolved here, and
        # starting with a slash is not enough to make it a literal.
        evs = tool_use_pair(
            "t",
            "Bash",
            {"command": "S=/tmp/$SESSION; cat $S/repo/main.go"},
            "package main",
        )
        self.assert_signal(evs, "A11")

    def test_A11_project_local_scratchpad_dir_still_fires(self):
        # A project may have its own scratchpad/ directory. Exempting every path
        # with that component would hide reads of files in the repository, which
        # is what this signal is for.
        evs = tool_use_pair(
            "t",
            "Bash",
            {"command": "cat /home/u/projects/myrepo/scratchpad/helper.py"},
            "import os",
        )
        self.assert_signal(evs, "A11")

    def test_A11_repo_file_via_shell_variable_still_fires(self):
        # The negative control for the exemption above: resolving variables must
        # not exempt a read that merely goes through one. Only an assignment
        # whose value matches the exempt paths may silence the signal.
        evs = tool_use_pair(
            "t",
            "Bash",
            {"command": "R=/home/cybot/projects/repo; cat $R/ad/provider.go"},
            "package ad",
        )
        self.assert_signal(evs, "A11")

    def test_A11_unresolvable_variable_still_fires(self):
        # Nothing is exempted on a guess: a variable this command did not
        # assign could point anywhere, including into the project.
        evs = tool_use_pair(
            "t",
            "Bash",
            {"command": 'cat "$UNKNOWN/provider.go"'},
            "package ad",
        )
        self.assert_signal(evs, "A11")

    def test_A11_tail_on_log_then_other_command_does_not_fire(self):
        evs = tool_use_pair(
            "t",
            "Bash",
            {"command": "tail -3 /var/log/deploy.log; git status --porcelain"},
            "done",
        )
        self.assert_not_signal(evs, "A11")

    def test_A11_cat_under_bypass_permissions_does_not_fire(self):
        # Bypass-permissions mode instructs Bash-first reading, so reporting it
        # as friction flags the instructed behaviour on every such session.
        evs = [{"type": "user", "permissionMode": "bypassPermissions"}] + tool_use_pair(
            "u1", "Bash", {"command": "cat src/app.py"}, "..."
        )
        self.assert_not_signal(evs, "A11")

    def test_A11_cat_before_bypass_starts_still_fires(self):
        # The mode can be switched on mid-session; turns before it are ordinary.
        evs = (
            tool_use_pair("u1", "Bash", {"command": "cat src/app.py"}, "...")
            + [{"type": "user", "permissionMode": "bypassPermissions"}]
            + tool_use_pair("u2", "Bash", {"command": "cat src/other.py"}, "...")
        )
        path = write_jsonl(evs)
        try:
            events = detect.load_jsonl(path)
            tool_uses = detect.extract_tool_uses(events)
            bypass_from = detect.bypass_permissions_from(events)
            hits = [
                f
                for f in detect.signal_wrong_tool_choice(tool_uses, bypass_from)
                if f.get("name") == "cat_instead_of_read"
            ]
            self.assertEqual(len(hits), 1)
        finally:
            path.unlink()

    def test_A11_grep_on_json_still_fires_under_bypass_permissions(self):
        # data-tools is about the wrong parser, not about which tool opens the
        # file — bypass mode licenses cat, never grep on structured formats.
        evs = [{"type": "user", "permissionMode": "bypassPermissions"}] + tool_use_pair(
            "u1", "Bash", {"command": "grep version package.json"}, "..."
        )
        self.assert_signal(evs, "A11")

    def test_A11_presence_grep_on_json_does_not_fire(self):
        # `-l` answers whether a file contains a string. No structured parser
        # takes that question, and the harness gate exempts it by name.
        evs = tool_use_pair(
            "g", "Bash", {"command": 'grep -rl "postUpgradeTasks" renovate.json'}, "..."
        )
        self.assert_not_signal(evs, "A11")

    def test_A11_locate_grep_on_yaml_does_not_fire(self):
        # `grep -n` returns file:line:text — a location, not a field value.
        evs = tool_use_pair(
            "g", "Bash", {"command": 'grep -n -A4 "ansible:" compose.yml'}, "..."
        )
        self.assert_not_signal(evs, "A11")

    def test_A11_locate_grep_piped_into_sed_alone_does_not_fire(self):
        # Redacting a token before printing is cosmetic, not extraction — the
        # gate exempts a locate whose only downstream filter is sed.
        evs = tool_use_pair(
            "g",
            "Bash",
            {
                "command": "grep -rn \"TT_TOKEN\" settings.json | sed 's/tt_pat_[A-Za-z0-9]*/<redacted>/'"
            },
            "...",
        )
        self.assert_not_signal(evs, "A11")

    def test_A11_locate_grep_piped_into_cut_still_fires(self):
        # The exemption is for locating, not for laundering an extraction
        # through `-n` first.
        evs = tool_use_pair(
            "g",
            "Bash",
            {"command": "grep -n version package.json | cut -d: -f2"},
            "...",
        )
        self.assert_signal(evs, "A11")

    def test_A11_grep_dash_o_on_json_still_fires(self):
        # `-o` prints the match itself: that is field extraction.
        evs = tool_use_pair(
            "g", "Bash", {"command": "grep -o '\"version\":[^,]*' package.json"}, "..."
        )
        self.assert_signal(evs, "A11")

    def test_A11_a_pattern_that_looks_like_a_flag_is_not_a_flag(self):
        # `-e` takes the next token, so the `-l` here is the search pattern.
        # Reading it as a presence flag would exempt a real extraction.
        evs = tool_use_pair(
            "g", "Bash", {"command": "grep -e '-l' version package.json"}, "..."
        )
        self.assert_signal(evs, "A11")

    def test_A11_an_inline_pattern_argument_is_not_a_flag(self):
        # `-elist` is `-e` carrying the inline pattern "list". Read as a flag
        # bundle it contains an `l` and would buy the presence exemption.
        evs = tool_use_pair("g", "Bash", {"command": "grep -elist package.json"}, "...")
        self.assert_signal(evs, "A11")

    def test_A11_a_real_presence_flag_before_a_pattern_option_still_exempts(self):
        # The guard must not swallow flags that genuinely precede `-e`.
        evs = tool_use_pair(
            "g", "Bash", {"command": "grep -l -e version package.json"}, "..."
        )
        self.assert_not_signal(evs, "A11")

    def test_A11_extraction_does_not_hide_behind_a_locate_flag(self):
        # `-no` is the case the -o carve-out exists for: `n` alone would buy the
        # locate exemption, while `o` means the command prints the value.
        evs = tool_use_pair(
            "g", "Bash", {"command": "grep -no '\"version\":[^,]*' package.json"}, "..."
        )
        self.assert_signal(evs, "A11")

    def test_A11_sink_scan_stops_at_the_statement_boundary(self):
        # The awk here is a separate statement, not this grep's sink. Walking
        # past the `;` withdrew the locate exemption on the strength of a
        # command the grep never fed — the shape that produced 1 of the 7 A11
        # findings measured on the session behind this fix.
        evs = tool_use_pair(
            "g",
            "Bash",
            {
                "command": "grep -n 'ansible:' compose.yml | head; awk '{print $2}' n.txt"
            },
            "...",
        )
        self.assert_not_signal(evs, "A11")

    def test_A11_field_splitting_sink_in_the_same_pipeline_still_fires(self):
        # The other direction: a sink inside the grep's OWN pipeline still
        # disqualifies the locate, boundary fix or not.
        evs = tool_use_pair(
            "g",
            "Bash",
            {"command": "grep -n version conf.yaml | awk -F: '{print $2}'"},
            "...",
        )
        self.assert_signal(evs, "A11")

    def test_A11_conflict_marker_grep_does_not_fire(self):
        # While the markers are in the file it is not JSON at all — jq refuses
        # it, and the enforcing gate permits the search. No `-n` here on
        # purpose: with it the locate exemption already covers the call, and
        # this case would pass without the guard it exists for.
        evs = tool_use_pair(
            "g",
            "Bash",
            {
                "command": "grep '<<<<<<<\\|>>>>>>>\\|=======' "
                ".claude-plugin/marketplace.json"
            },
            "...",
        )
        self.assert_not_signal(evs, "A11")

    def test_A11_conflict_marker_awk_range_does_not_fire(self):
        evs = tool_use_pair(
            "a",
            "Bash",
            {"command": "awk '/<<<<<<</,/>>>>>>>/' .claude-plugin/plugin.json"},
            "...",
        )
        self.assert_not_signal(evs, "A11")

    def test_A11_a_second_ordinary_pattern_keeps_the_finding(self):
        # The exemption is for a search that asks ONLY about markers; a key name
        # in the same awk range is the extraction A11 exists for.
        evs = tool_use_pair(
            "a",
            "Bash",
            {"command": "awk '/<<<<<<</,/\"version\"/' plugin.json"},
            "...",
        )
        self.assert_signal(evs, "A11")

    def test_A11_conflict_marker_with_dash_o_still_fires(self):
        # `-o` prints the match itself, which the gate denies whatever the
        # pattern is. The marker exemption must not launder it. The pattern is
        # the `=======` marker on purpose: shlex keeps `<<<<<<<` and `>>>>>>>`
        # indistinguishable from a redirect operator, and the scan stops there
        # for an unrelated reason, which would make this assertion pass without
        # the guard it is testing.
        evs = tool_use_pair(
            "g", "Bash", {"command": "grep -o '=======' plugin.json"}, "..."
        )
        self.assert_signal(evs, "A11")

    def test_A11_cat_into_a_pipe_does_not_fire(self):
        evs = tool_use_pair("c", "Bash", {"command": "cat config.txt | wc -l"}, "12")
        self.assert_not_signal(evs, "A11")

    def test_A11_two_reads_in_one_call_count_once(self):
        # One call is one habit; counting it twice inflates the C6 tally that
        # decides whether the prose rule has failed.
        evs = tool_use_pair(
            "h",
            "Bash",
            {"command": "head -5 a.txt; head -5 b.txt"},
            "…",
        )
        path = write_jsonl(evs)
        try:
            tool_uses = detect.extract_tool_uses(detect.load_jsonl(path))
            hits = [
                f
                for f in detect.signal_wrong_tool_choice(tool_uses)
                if f.get("name") == "cat_instead_of_read"
            ]
        finally:
            path.unlink(missing_ok=True)
        self.assertEqual(len(hits), 1, f"expected one finding, got {hits}")

    def test_A14_checkout_main_with_flag_fires(self):
        # Optional flags (e.g. -f) before the branch name must not hide main.
        evs = tool_use_pair(
            "c",
            "Bash",
            {"command": "git checkout -f main"},
            "Switched to branch 'main'",
        )
        evs += tool_use_pair(
            "u1", "Bash", {"command": "git commit -m wip"}, "1 file changed"
        )
        self.assert_signal(evs, "A14")

    def test_A14_commit_after_checkout_main_fires(self):
        evs = tool_use_pair(
            "c", "Bash", {"command": "git checkout main"}, "Switched to branch 'main'"
        )
        evs += tool_use_pair(
            "u1", "Bash", {"command": "git commit -m wip"}, "1 file changed"
        )
        self.assert_signal(evs, "A14")

    def test_A14_worktree_feature_branch_does_not_fire(self):
        # The user's worktree workflow: each worktree is already a feature branch.
        evs = tool_use_pair(
            "w",
            "Bash",
            {"command": "git worktree add ../feat feat"},
            "Preparing worktree",
        )
        evs += tool_use_pair(
            "u1", "Bash", {"command": "git commit -m wip"}, "1 file changed"
        )
        self.assert_not_signal(evs, "A14")

    def test_A14_main_in_commit_message_does_not_fire(self):
        # "main" appearing in the commit message must not trip A14.
        evs = tool_use_pair(
            "u1",
            "Bash",
            {"command": 'git commit -m "fix main menu parser"'},
            "1 file changed",
        )
        self.assert_not_signal(evs, "A14")

    def test_A14_already_on_main_fires(self):
        # `git checkout main` when already there prints "Already on 'main'".
        evs = tool_use_pair(
            "c", "Bash", {"command": "git checkout main"}, "Already on 'main'"
        )
        evs += tool_use_pair(
            "u1", "Bash", {"command": "git commit -m wip"}, "1 file changed"
        )
        self.assert_signal(evs, "A14")

    def test_A14_push_to_main_prefixed_branch_does_not_fire(self):
        # Pushing a branch that merely starts with "main" must not fire.
        evs = tool_use_pair(
            "u1", "Bash", {"command": "git push origin main-menu"}, "done"
        )
        self.assert_not_signal(evs, "A14")

    def test_A14_tag_push_on_main_does_not_fire(self):
        # Pushing a release tag while standing on main is not branch work.
        evs = tool_use_pair(
            "c", "Bash", {"command": "git checkout main"}, "Already on 'main'"
        )
        evs += tool_use_pair(
            "u1",
            "Bash",
            {"command": "git tag -s v1.2.3 -m v1.2.3 && git push origin v1.2.3"},
            "new tag",
        )
        self.assert_not_signal(evs, "A14")

    def test_A14_push_to_main_branch_fires(self):
        # Pushing to the main branch itself is still a violation.
        evs = tool_use_pair(
            "u1", "Bash", {"command": "git push origin HEAD:main"}, "done"
        )
        self.assert_signal(evs, "A14")

    def test_A14_push_then_chained_log_of_main_does_not_fire(self):
        # A feature-branch push chained with a read-only command that mentions
        # main (`git log origin/main..HEAD`) is not work on main. The match must
        # stay inside the `git push` invocation and not run past `|` or `&&`.
        evs = tool_use_pair(
            "c",
            "Bash",
            {"command": "git checkout -b feat/x"},
            "Switched to a new branch 'feat/x'",
        )
        evs += tool_use_pair(
            "u1",
            "Bash",
            {
                "command": "git push 2>&1 | tail -2 && git log --oneline origin/main..HEAD"
            },
            "branch 'feat/x' set up to track",
        )
        self.assert_not_signal(evs, "A14")

    def test_A14_push_to_main_chained_with_another_command_fires(self):
        # The separator guard must not swallow a real violation: main is inside
        # the push invocation here, before the `&&`.
        evs = tool_use_pair(
            "u1", "Bash", {"command": "git push origin main && echo done"}, "done"
        )
        self.assert_signal(evs, "A14")

    def test_A14_checkout_main_then_feature_branch_does_not_fire(self):
        # A block that switches to main then creates a feature branch ends on
        # the feature branch; the final switch wins, so a later commit is fine.
        evs = tool_use_pair(
            "c",
            "Bash",
            {"command": "git checkout main && git checkout -b feat/x"},
            "Switched to branch 'main'\nSwitched to a new branch 'feat/x'",
        )
        evs += tool_use_pair(
            "u1", "Bash", {"command": "git commit -m wip"}, "1 file changed"
        )
        self.assert_not_signal(evs, "A14")

    def test_A2_retry_cluster(self):
        # One call, identical arguments, three times: a loop.
        evs = []
        for i in range(3):
            evs.extend(
                tool_use_pair(
                    f"u{i}", "Bash", {"command": "gh pr view 7 --json state"}, "{}"
                )
            )
        self.assert_signal(evs, "A2")

    def test_A2_same_shape_different_arguments_is_work(self):
        # Three PRs looked at once each share the shape `gh pr view` but are
        # three calls, not a retry (decided on netresearch/retro-skill#295).
        evs = []
        for i in range(3):
            evs.extend(
                tool_use_pair(
                    f"u{i}", "Bash", {"command": f"gh pr view {i} --json state"}, "{}"
                )
            )
        self.assert_not_signal(evs, "A2")

    def test_A2_distinct_commands_do_not_cluster(self):
        # Three unrelated shell calls are a session, not a retry cluster.
        # Grouping by tool name alone made this fire on almost every transcript.
        cmds = ["gh pr view 1", "git status", "docker ps"]
        evs = []
        for i, c in enumerate(cmds):
            evs.extend(tool_use_pair(f"u{i}", "Bash", {"command": c}, "ok"))
        self.assert_not_signal(evs, "A2")

    def test_A3_verbose_output(self):
        big = "x" * 10000
        evs = tool_use_pair("u1", "Bash", {"command": "cat huge"}, big)
        self.assert_signal(evs, "A3")

    def test_A6_user_correction(self):
        evs = [user_msg("no, that's wrong")]
        self.assert_signal(evs, "A6")

    def test_A6_german_line_start_opener(self):
        evs = [user_msg("Falsch, das gehört da nicht hin")]
        self.assert_signal(evs, "A6")

    def test_A6_german_midline_correction_phrase(self):
        # Mid-sentence correction the anchored EN openers would miss.
        evs = [user_msg("du hast da wieder die harten Umbrüche drin, raus damit")]
        self.assert_signal(evs, "A6")

    def test_A6_german_sei_genau(self):
        evs = [user_msg("bitte sei genau und nicht so schludrig")]
        self.assert_signal(evs, "A6")

    def test_A6_ordinary_german_prose_does_not_fire(self):
        # Benign request containing no correction marker must not trip A6.
        evs = [user_msg("Bitte den Cache leeren und die Seite neu bauen")]
        self.assert_not_signal(evs, "A6")

    def test_A7_prompt_repetition(self):
        evs = [
            user_msg("please run the tests now"),
            user_msg("please run the tests now"),
        ]
        self.assert_signal(evs, "A7")

    def test_A16_outdated_tool(self):
        evs = tool_use_pair(
            "u1", "Bash", {"command": "npm i"}, "npm WARN deprecated: use yarn instead"
        )
        self.assert_signal(evs, "A16")

    def test_A16_git_head_is_now_at_is_not_a_deprecation(self):
        evs = tool_use_pair(
            "u1",
            "Bash",
            {"command": "git worktree add ../x -b x"},
            "Preparing worktree (new branch 'x')\nHEAD is now at cff1314 Merge branch 'y'",
        )
        self.assert_not_signal(evs, "A16")

    def test_A10_builtin_slash_command_does_not_fire(self):
        evs = [user_msg("<command-name>/clear</command-name>"), user_msg("next")]
        self.assert_not_signal(evs, "A10")

    def test_A10_effort_is_a_builtin_slash_command(self):
        # The client answers /effort itself (`<local-command-stdout>Set effort level …`),
        # so no Skill call can follow it; flagging it is a false positive.
        evs = [user_msg("<command-name>/effort</command-name>"), user_msg("next")]
        self.assert_not_signal(evs, "A10")

    def test_A10_inline_expanded_skill_does_not_fire(self):
        body = "<command-name>/pr-finish</command-name>\n# /pr-finish\n" + ("x" * 1600)
        evs = [user_msg(body), user_msg("next")]
        self.assert_not_signal(evs, "A10")

    # The layout every real slash command actually has: the anchor carries only
    # the command name, and the expansion is the NEXT user event. The test above
    # inlines the body into the anchor, which is why the guard passed it and
    # still fired on all six slash commands of one session.
    def test_A10_expansion_in_the_following_event_does_not_fire(self):
        evs = [
            user_msg(
                "<command-message>git-workflow:pr-finish</command-message>\n"
                "<command-name>/git-workflow:pr-finish</command-name>"
            ),
            user_msg("# /pr-finish\n" + ("x" * 1600)),
        ]
        self.assert_not_signal(evs, "A10")

    # Length alone would let any long user message stand in for the expansion,
    # suppressing the signal for a skill that really was named and not invoked.
    # The expansion names itself in its opening lines; unrelated prose does not.
    def test_A10_unrelated_long_following_message_does_not_suppress(self):
        evs = [
            user_msg("<command-name>/some-skill</command-name>"),
            user_msg("Now about something else entirely. " + ("x" * 1600)),
        ]
        self.assert_signal(evs, "A10")

    def test_A10_bare_skill_mention_without_invoke_still_fires(self):
        evs = [user_msg("<command-name>/some-skill</command-name>"), user_msg("next")]
        self.assert_signal(evs, "A10")

    def test_A17_upstream_failure(self):
        evs = tool_use_pair(
            "u1",
            "Bash",
            {"command": "git push origin main"},
            "remote: rejected",
            is_error=True,
        )
        self.assert_signal(evs, "A17")

    def test_A4_tool_call_inefficiency(self):
        # 25 tool calls vs 2 user messages → ratio 12.5, well over threshold
        evs = [user_msg("do a lot of work"), user_msg("keep going")]
        for i in range(25):
            evs.extend(tool_use_pair(f"u{i}", "Bash", {"command": f"echo {i}"}, "ok"))
        self.assert_signal(evs, "A4")

    def test_A4_small_session_does_not_fire(self):
        # Below A4_MIN_TOOL_USES — must not fire even with extreme ratio.
        evs = [user_msg("hi")]
        for i in range(5):
            evs.extend(tool_use_pair(f"u{i}", "Bash", {"command": f"echo {i}"}, "ok"))
        self.assert_not_signal(evs, "A4")

    def test_A5_three_separate_reads_fire(self):
        # Each Read in its own assistant message → serial; should fire A5.
        evs = []
        for i, path in enumerate(["/a.py", "/b.py", "/c.py", "/d.py"]):
            evs.extend(tool_use_pair(f"u{i}", "Read", {"file_path": path}, "ok"))
        self.assert_signal(evs, "A5")

    def test_A5_parallel_batch_does_not_fire(self):
        # All three tool_use blocks live in ONE assistant message → parallel; must not fire.
        events = [
            {
                "type": "assistant",
                "message": {
                    "content": [
                        {
                            "type": "tool_use",
                            "id": "p1",
                            "name": "Read",
                            "input": {"file_path": "/a.py"},
                        },
                        {
                            "type": "tool_use",
                            "id": "p2",
                            "name": "Read",
                            "input": {"file_path": "/b.py"},
                        },
                        {
                            "type": "tool_use",
                            "id": "p3",
                            "name": "Read",
                            "input": {"file_path": "/c.py"},
                        },
                    ]
                },
            },
            {
                "type": "user",
                "message": {
                    "content": [
                        {
                            "type": "tool_result",
                            "tool_use_id": "p1",
                            "content": "ok",
                            "is_error": False,
                        },
                        {
                            "type": "tool_result",
                            "tool_use_id": "p2",
                            "content": "ok",
                            "is_error": False,
                        },
                        {
                            "type": "tool_result",
                            "tool_use_id": "p3",
                            "content": "ok",
                            "is_error": False,
                        },
                    ]
                },
            },
        ]
        self.assert_not_signal(events, "A5")

    def test_A11_grep_on_json(self):
        evs = tool_use_pair(
            "u1", "Bash", {"command": "grep version package.json"}, "..."
        )
        self.assert_signal(evs, "A11")

    def test_A11_grep_via_pipe_does_not_fire(self):
        # grep on stdin (piped) is fine — only a direct file argument is the misuse.
        evs = tool_use_pair(
            "u1", "Bash", {"command": "jq . package.json | grep version"}, "..."
        )
        self.assert_not_signal(evs, "A11")

    def test_A11_cat_instead_of_read(self):
        evs = tool_use_pair("u1", "Bash", {"command": "cat README.md"}, "...")
        self.assert_signal(evs, "A11")

    def test_A13_claim_without_verification(self):
        evs = [
            {
                "type": "assistant",
                "message": {
                    "content": [
                        {
                            "type": "text",
                            "text": "All tests pass now, the bug is fixed.",
                        }
                    ]
                },
            },
        ]
        self.assert_signal(evs, "A13")

    def test_A13_negated_fix_is_not_a_success_claim(self):
        # "nicht behoben" is a CORRECTION of an earlier claim, and the session
        # that produced this test contained exactly that sentence. The English
        # alternatives all carry a subject ("tests pass", "the bug is fixed");
        # the bare German participle did not, so the retraction counted as the
        # claim. C6 counts A13, so an inverted hit argues for a gate.
        for text in ("der 500 ist nicht behoben", "das ist noch nicht behoben"):
            with self.subTest(text=text):
                evs = [
                    {
                        "type": "assistant",
                        "message": {"content": [{"type": "text", "text": text}]},
                    },
                ]
                self.assert_not_signal(evs, "A13")

    def test_A13_plain_german_fix_claim_still_fires(self):
        # Guards the negation lookbehind: the unqualified claim must survive.
        evs = [
            {
                "type": "assistant",
                "message": {"content": [{"type": "text", "text": "Alles behoben."}]},
            },
        ]
        self.assert_signal(evs, "A13")

    def test_A13_claim_with_prior_test_run_does_not_fire(self):
        evs = tool_use_pair("u1", "Bash", {"command": "pytest tests/"}, "5 passed")
        evs.append(
            {
                "type": "assistant",
                "message": {
                    "content": [{"type": "text", "text": "All tests pass now."}]
                },
            }
        )
        self.assert_not_signal(evs, "A13")

    def test_A18_permission_reapproval_spread(self):
        # Same `git status` 4× spread far apart → allowlist candidate.
        evs = []
        for i in range(4):
            evs.extend(
                tool_use_pair(f"u{i}", "Bash", {"command": "git status"}, "clean")
            )
            # Inject filler tool calls to spread occurrences apart.
            for j in range(15):
                evs.extend(
                    tool_use_pair(
                        f"f{i}_{j}", "Read", {"file_path": f"/x{i}{j}.py"}, "ok"
                    )
                )
        self.assert_signal(evs, "A18")

    def test_A18_burst_does_not_fire(self):
        # 3× back-to-back is a retry burst (A2), not a permission re-approval (A18).
        evs = []
        for i in range(3):
            evs.extend(
                tool_use_pair(f"u{i}", "Bash", {"command": "git status"}, "clean")
            )
        self.assert_not_signal(evs, "A18")

    def test_A18_repeated_read_does_not_fire(self):
        # A18 is restricted to Bash; Read is permission-scoped by tool name
        # and repeated invocations would be noise.
        evs = []
        for i in range(6):
            evs.extend(tool_use_pair(f"u{i}", "Read", {"file_path": f"/x{i}.py"}, "ok"))
            for j in range(15):
                evs.extend(
                    tool_use_pair(
                        f"f{i}_{j}", "Bash", {"command": f"echo {i}{j}"}, "ok"
                    )
                )
        self.assert_not_signal(evs, "A18")

    def test_A11_sed_with_pipes_in_program(self):
        # Quoted sed body containing | must tokenize correctly with shlex.
        evs = tool_use_pair(
            "u1", "Bash", {"command": "sed -i 's|foo|bar|g' config.yaml"}, ""
        )
        self.assert_signal(evs, "A11")

    def test_A11_grep_with_alternation_pattern(self):
        # `grep -E 'a|b' file.yaml` — alternation in the regex, structured file arg.
        evs = tool_use_pair(
            "u1", "Bash", {"command": "grep -E 'a|b' config.yaml"}, "ok"
        )
        self.assert_signal(evs, "A11")

    def test_A11_cat_piped_does_not_fire(self):
        # `cat file | wc -l` uses cat as a pipeline source; Read can't replace it.
        evs = tool_use_pair("u1", "Bash", {"command": "cat file.log | wc -l"}, "42")
        self.assert_not_signal(evs, "A11")

    def test_A4_multi_block_user_message_counts_as_one(self):
        # User event with two text blocks must not count as two messages.
        # 21 tool calls / 1 user event = 21.0 (fires); / 2 text blocks = 10.5 (also fires) —
        # so check the reported user_messages value rather than just the signal presence.
        events = [
            {
                "type": "user",
                "message": {
                    "content": [
                        {"type": "text", "text": "first part"},
                        {"type": "text", "text": "second part"},
                    ]
                },
            }
        ]
        for k in range(21):
            events.extend(
                tool_use_pair(f"u{k}", "Bash", {"command": f"echo {k}"}, "ok")
            )
        path = write_jsonl(events)
        try:
            loaded = detect.load_jsonl(path)
            tool_uses = detect.extract_tool_uses(loaded)
            user_texts = detect.extract_user_texts(loaded)
            findings = detect.signal_tool_count_vs_task(tool_uses, user_texts)
            self.assertEqual(len(findings), 1)
            self.assertEqual(findings[0]["user_messages"], 1)
        finally:
            path.unlink(missing_ok=True)

    def test_A14_git_words_in_data_are_not_a_git_operation(self):
        """`git push … main` written into a file is not a push to main."""
        evs = tool_use_pair(
            "u1",
            "Bash",
            {"command": "python3 -c \"s = 'git push origin main'\""},
            "ok",
        )
        self.assert_not_signal(evs, "A14")

    def test_A14_flags_before_dash_b_still_create_a_branch(self):
        """`git checkout -q -b feat` creates a branch just as `-b feat` does."""
        evs = tool_use_pair(
            "c",
            "Bash",
            {"command": "git checkout -q main && git checkout -q -b feat/x"},
            "Switched to a new branch 'feat/x'",
        )
        evs += tool_use_pair(
            "u1", "Bash", {"command": "git commit -m wip"}, "1 file changed"
        )
        self.assert_not_signal(evs, "A14")

    def test_A14_wrapped_git_still_counts(self):
        """`sudo git push origin main` is a push to main."""
        for cmd in ("sudo git push origin main", "env git push origin main"):
            evs = tool_use_pair("u1", "Bash", {"command": cmd}, "ok")
            self.assert_signal(evs, "A14")

    def test_A14_wrapper_flag_values_do_not_hide_git(self):
        """`sudo -u root git push origin main` is still a push to main."""
        for cmd in (
            "sudo -u root git push origin main",
            "env -u GIT_DIR git push origin main",
            "timeout -s KILL 60 git push origin main",
            "nice -n 10 git push origin main",
        ):
            evs = tool_use_pair("u1", "Bash", {"command": cmd}, "ok")
            self.assert_signal(evs, "A14")

    def test_A14_status_header_sets_the_branch(self):
        """`On branch main` is the commonest way the branch appears in output."""
        evs = tool_use_pair("s", "Bash", {"command": "git status"}, "On branch main")
        evs += tool_use_pair(
            "u1", "Bash", {"command": "git commit -m wip"}, "1 file changed"
        )
        self.assert_signal(evs, "A14")


class TestHelpers(unittest.TestCase):
    def test_extract_user_texts_handles_string_content(self):
        events = [{"type": "user", "message": {"content": "hello"}}]
        result = detect.extract_user_texts(events)
        self.assertEqual(result, [(0, "hello")])

    def test_extract_user_texts_skips_compact_summary_flag(self):
        # A compaction-continuation turn carries isCompactSummary: true and a
        # banner full of exclamation-heavy quoted session content. Counting it
        # as user input floods A6/A7: one real session produced 3 false A6 and
        # 1 false A7 from three compaction banners alone.
        events = [
            {
                "type": "user",
                "isCompactSummary": True,
                "message": {
                    "content": "This session is being continued from a previous "
                    "conversation that ran out of context. The summary: "
                    'user said "NEVER do X!!" and "ALLES erledigt?"'
                },
            },
            user_msg("real question"),
        ]
        result = detect.extract_user_texts(events)
        self.assertEqual(result, [(1, "real question")])

    def test_extract_user_texts_skips_compact_banner_without_flag(self):
        # Older transcripts predate the flag; the banner text is the fallback
        # discriminator, mirroring the isMeta / marker split above it.
        events = [
            user_msg(
                "This session is being continued from a previous conversation "
                "that ran out of context. The summary below covers ..."
            ),
            user_msg("real question"),
        ]
        result = detect.extract_user_texts(events)
        self.assertEqual(result, [(1, "real question")])

    def test_extract_tool_uses_returns_5tuple_with_is_error(self):
        events = tool_use_pair("u1", "Read", {"file_path": "/x"}, "ok", is_error=False)
        result = detect.extract_tool_uses(events)
        self.assertEqual(len(result), 1)
        self.assertEqual(len(result[0]), 5)
        _i, name, _inp, _res, is_error = result[0]
        self.assertEqual(name, "Read")
        self.assertFalse(is_error)

    def test_extract_tool_uses_keeps_cursor_calls_without_ids(self):
        events = [
            {
                "role": "assistant",
                "message": {
                    "content": [
                        {
                            "type": "tool_use",
                            "name": "Read",
                            "input": {"path": "/tmp/a.rb"},
                        },
                        {
                            "type": "tool_use",
                            "name": "Read",
                            "input": {"path": "/tmp/b.rb"},
                        },
                    ]
                },
            }
        ]
        result = detect.extract_tool_uses(events)
        self.assertEqual([use[1] for use in result], ["Read", "Read"])
        self.assertEqual([use[2]["path"] for use in result], ["/tmp/a.rb", "/tmp/b.rb"])
        self.assertTrue(all(use[3] == "" and use[4] is False for use in result))

    def test_extract_tool_uses_orders_id_less_calls_and_drops_unfinished_ones(self):
        # An id-less call sits where it was issued, between paired ones, so
        # order-sensitive signals (A5, the repetition ones) read it in place.
        # A call WITH an id that never got a result is unfinished, not a
        # success: the opencode adapter withholds such results on purpose.
        def use(use_id, path):
            block = {"type": "tool_use", "name": "Read", "input": {"path": path}}
            if use_id:
                block["id"] = use_id
            return block

        def result(use_id):
            return {"type": "tool_result", "tool_use_id": use_id, "content": "ok"}

        events = [
            {"message": {"content": [use("a", "/a")]}},
            {"message": {"content": [result("a")]}},
            {"message": {"content": [use(None, "/cursor")]}},
            {"message": {"content": [use("running", "/running")]}},
            {"message": {"content": [use("c", "/c")]}},
            {"message": {"content": [result("c")]}},
        ]
        result_uses = detect.extract_tool_uses(events)
        self.assertEqual([u[2]["path"] for u in result_uses], ["/a", "/cursor", "/c"])

    @staticmethod
    def _cursor_events(*calls):
        """One Cursor assistant event per call, in the measured input shapes."""
        return [
            {
                "role": "assistant",
                "message": {
                    "content": [{"type": "tool_use", "name": name, "input": inp}]
                },
            }
            for name, inp in calls
        ]

    def test_A2_window_counts_cursor_messages(self):
        # Cursor writes one assistant event per message and no result events,
        # so an event is a message, not half of one.
        def run(spacing):
            calls = []
            for n in range(3):
                calls.append(("Shell", {"command": "gh pr view 7"}))
                if n < 2:
                    calls += [("Read", {"path": f"/f{n}{k}"}) for k in range(spacing)]
            uses = detect.extract_tool_uses(self._cursor_events(*calls))
            return detect.signal_retry_clusters(uses)

        self.assertEqual(len(run(1)), 1)
        self.assertEqual(run(3), [])

    def test_cursor_calls_are_renamed_to_the_signal_vocabulary(self):
        events = self._cursor_events(
            ("Shell", {"command": "git status", "description": "x"}),
            ("StrReplace", {"path": "/a", "old_string": "o", "new_string": "n"}),
            ("Read", {"path": "/a", "limit": 20}),
            ("Glob", {"glob_pattern": "*.py", "target_directory": "/"}),
        )
        uses = detect.extract_tool_uses(events)
        self.assertEqual([u[1] for u in uses], ["Bash", "Edit", "Read", "Glob"])
        self.assertEqual(uses[1][2]["file_path"], "/a")
        self.assertEqual(uses[2][2]["file_path"], "/a")
        self.assertNotIn("file_path", uses[3][2])

    def test_a_cursor_patch_between_two_reads_is_no_reread(self):
        # ApplyPatch takes the bare patch text, not an object.
        patch = "*** Begin Patch\n*** Update File: /a\n@@\n-o\n+n\n*** End Patch"
        uses = detect.extract_tool_uses(
            self._cursor_events(
                ("Read", {"path": "/a"}),
                ("ApplyPatch", patch),
                ("Read", {"path": "/a"}),
            )
        )
        self.assertEqual(uses[1][1], "Patch")
        self.assertEqual(uses[1][2], {"file_paths": ["/a"]})
        self.assertEqual(detect.signal_reread_same_file(uses), [])

    def test_cursor_reads_of_distinct_files_are_no_reread(self):
        uses = detect.extract_tool_uses(
            self._cursor_events(("Read", {"path": "/a"}), ("Read", {"path": "/b"}))
        )
        self.assertEqual(detect.signal_reread_same_file(uses), [])

    def test_a_cursor_edit_between_two_reads_is_no_reread(self):
        uses = detect.extract_tool_uses(
            self._cursor_events(
                ("Read", {"path": "/a"}),
                ("StrReplace", {"path": "/a", "old_string": "o", "new_string": "n"}),
                ("Read", {"path": "/a"}),
            )
        )
        self.assertEqual(detect.signal_reread_same_file(uses), [])

    def test_cursor_shell_calls_split_by_command_shape(self):
        uses = detect.extract_tool_uses(
            self._cursor_events(
                ("Shell", {"command": "git status"}),
                ("Shell", {"command": "ls -la"}),
            )
        )
        hist = detect.shape_histogram(uses)
        self.assertNotIn("Shell", hist)
        self.assertEqual(len(hist), 2)

    def test_a_claude_call_named_like_a_cursor_tool_keeps_its_name(self):
        # Only id-less calls are Cursor's; a paired call is left as written.
        events = [
            {
                "message": {
                    "content": [
                        {"type": "tool_use", "id": "s", "name": "Shell", "input": {}}
                    ]
                }
            },
            {"message": {"content": [{"type": "tool_result", "tool_use_id": "s"}]}},
        ]
        self.assertEqual([u[1] for u in detect.extract_tool_uses(events)], ["Shell"])


if __name__ == "__main__":
    unittest.main()


class TestMechanizableWaste(unittest.TestCase):
    """A19/A20/C6 — the signals that route to a tool rather than a paragraph."""

    def _findings(self, events, sig, rules_text=""):
        path = write_jsonl(events)
        try:
            loaded = detect.load_jsonl(path)
            tool_uses = detect.extract_tool_uses(loaded)
            if sig == "A19":
                return detect.signal_repeated_probe(tool_uses)
            if sig == "A20":
                return detect.signal_wait_loop_inefficiency(tool_uses)
            base = detect.signal_wrong_tool_choice(tool_uses)
            return detect.signal_rule_exists_but_violated(
                base, rules_text, detect.extract_hook_denials(tool_uses)
            )
        finally:
            path.unlink(missing_ok=True)

    def test_A19_repeated_remote_probe_fires(self):
        evs = []
        for i in range(9):
            evs.extend(
                tool_use_pair(f"u{i}", "Bash", {"command": f"gh pr view {i}"}, "{}")
            )
        out = self._findings(evs, "A19")
        shapes = {f["shape"]: f for f in out}
        self.assertIn("gh pr view", shapes)
        self.assertEqual(shapes["gh pr view"]["count"], 9)
        self.assertTrue(shapes["gh pr view"]["remote"])

    def test_A19_ignores_text_plumbing(self):
        evs = []
        for i in range(12):
            evs.extend(tool_use_pair(f"u{i}", "Bash", {"command": f"head -{i} f"}, ""))
        self.assertEqual(self._findings(evs, "A19"), [])

    def test_A19_ignores_heredoc_bodies(self):
        # Document lines inside a heredoc are not commands; counting them
        # produced shapes like "EOF".
        body = "cat > f <<'EOF'\ngh pr view 1\ngh pr view 2\nEOF"
        evs = []
        for i in range(9):
            evs.extend(tool_use_pair(f"u{i}", "Bash", {"command": body}, ""))
        shapes = {f["shape"] for f in self._findings(evs, "A19")}
        self.assertNotIn("EOF", shapes)
        self.assertNotIn("gh pr view", shapes)

    def test_A20_terminal_wait_is_flagged(self):
        cmd = (
            'until [ "$(gh pr checks 1 --json bucket '
            '--jq \'[.[]|select(.bucket=="pending")]|length\')" = "0" ]; '
            "do sleep 30; done"
        )
        out = self._findings(tool_use_pair("u", "Bash", {"command": cmd}, ""), "A20")
        self.assertEqual(len(out), 1)
        self.assertTrue(out[0]["waits_for_everything"])

    def test_A20_plain_command_does_not_fire(self):
        evs = tool_use_pair("u", "Bash", {"command": "gh pr checks 1"}, "")
        self.assertEqual(self._findings(evs, "A20"), [])

    def test_A20_search_text_is_not_a_loop(self):
        # The actual false positive from the nr-vault workflow investigation.
        cmd = (
            "rg -n 'poll|sleep|while|timeout|setInterval|MAX_WAIT|15' "
            "work/shared-auto-merge-deps.yml work/shared-release-gate.yml"
        )
        self.assertEqual(
            self._findings(tool_use_pair("u", "Bash", {"command": cmd}, ""), "A20"),
            [],
        )

    def test_A20_shell_data_does_not_fire(self):
        commands = (
            "printf '%s\\n' 'while true; do sleep 30; done'",
            "cat <<'EOF'\nwhile true; do sleep 30; done\nEOF",
            "cat <<EOF\nwhile true; do sleep 30; done\nEOF",
            "python -c 'while True: sleep(30)'",
            "# while true; do sleep 30; done\ngh pr checks 1",
            "while true; do printf '%s' sleep; break; done",
            "while true; do gh pr checks 1; break; done; sleep 30",
            "while true; do sleeping 30; done",
            "while true; do sleep 30",
            'while true; do "$TOOLS/sleep" 30; done',
            'while true; do "$(printf sleep)" 30; done',
        )
        for cmd in commands:
            with self.subTest(command=cmd):
                self.assertEqual(
                    self._findings(
                        tool_use_pair("u", "Bash", {"command": cmd}, ""), "A20"
                    ),
                    [],
                )

    def test_A20_while_until_and_executed_substitution_fire(self):
        commands = (
            "while true; do gh pr checks 1; sleep 30; done",
            "until gh pr checks 1; do sleep 30; done",
            "while sleep 30; do gh pr checks 1; done",
            "while true; do /bin/sleep 30; done",
            "while true; do 'sleep' 30; done",
            'while true; do "sleep" 30; done',
            'echo "$(while true; do sleep 30; done)"',
            "cat <<EOF\n$(while true; do sleep 30; done)\nEOF",
        )
        for cmd in commands:
            with self.subTest(command=cmd):
                findings = self._findings(
                    tool_use_pair("u", "Bash", {"command": cmd}, ""), "A20"
                )
                self.assertEqual(len(findings), 1)

    def test_A20_terminal_condition_is_scoped_to_the_polling_loop(self):
        cmd = (
            'pending=0; [ "$pending" = 0 ]; '
            "while true; do gh pr checks 1; sleep 30; done"
        )
        findings = self._findings(
            tool_use_pair("u", "Bash", {"command": cmd}, ""), "A20"
        )
        self.assertEqual(len(findings), 1)
        self.assertFalse(findings[0]["waits_for_everything"])

    def test_C6_fires_only_when_a_matching_rule_exists(self):
        evs = []
        for i in range(4):
            evs.extend(
                tool_use_pair(
                    f"u{i}", "Bash", {"command": f"grep foo conf{i}.yaml"}, ""
                )
            )
        with_rule = self._findings(evs, "C6", "never grep on a structured file")
        self.assertTrue(any(f["violated_signal"] == "A11" for f in with_rule))
        self.assertEqual(self._findings(evs, "C6", "unrelated prose"), [])

    # The verbatim denial the PreToolUse gate emitted in the session that
    # produced this fix — not a paraphrase, because the keyword match that
    # decides "a gate exists" runs against exactly this text.
    A11_GATE_DENIAL = (
        "PreToolUse:Bash hook error: Field extraction from a structured file "
        "with a text tool. use jq (JSON/JSONL) / yq (YAML·TOML·XML) / dasel "
        "(any) / qsv·mlr (CSV·TSV) — see the `data-tools` skill. If you are "
        "grepping for a COMMENT (which no structured parser can see), use "
        "grep -c/-q/-n/-l and this check will let it through."
    )

    def _c6_events(self, denial: str | None):
        evs = []
        for i in range(4):
            evs.extend(
                tool_use_pair(
                    f"u{i}", "Bash", {"command": f"grep foo conf{i}.yaml"}, ""
                )
            )
        if denial is not None:
            evs.extend(tool_use_pair("d", "Read", {"file_path": "x"}, denial, True))
        return evs

    def test_C6_does_not_demand_a_gate_that_already_fired(self):
        out = self._findings(
            self._c6_events(self.A11_GATE_DENIAL),
            "C6",
            "never grep on a structured file",
        )
        a11 = [f for f in out if f["violated_signal"] == "A11"]
        self.assertEqual(len(a11), 1)
        self.assertTrue(a11[0]["gate_observed"])
        self.assertNotIn("propose a mechanical gate", a11[0]["hint"])
        self.assertIn("do not propose", a11[0]["hint"].lower())

    def test_C6_without_an_observed_gate_still_escalates(self):
        # The other direction: with no denial in the transcript the escalation
        # stands — but it may not assert that no control exists.
        out = self._findings(
            self._c6_events(None), "C6", "never grep on a structured file"
        )
        a11 = [f for f in out if f["violated_signal"] == "A11"]
        self.assertEqual(len(a11), 1)
        self.assertFalse(a11[0]["gate_observed"])
        self.assertIn("propose a mechanical gate", a11[0]["hint"])
        self.assertIn("not proof that no gate is installed", a11[0]["hint"])

    def test_C6_unrelated_denial_does_not_count_as_this_rules_gate(self):
        # A hook fired for a different rule says nothing about this one.
        out = self._findings(
            self._c6_events(
                "PreToolUse:Bash hook error: a state-changing git command is "
                "piped into tail here."
            ),
            "C6",
            "never grep on a structured file",
        )
        a11 = [f for f in out if f["violated_signal"] == "A11"]
        self.assertEqual(len(a11), 1)
        self.assertFalse(a11[0]["gate_observed"])

    def test_C6_one_generic_keyword_is_not_this_rules_gate(self):
        # A denial that happens to contain a single keyword of the rule is not
        # evidence of a gate FOR that rule — the real case was a truncation
        # gate matching A13 on the word "verification" alone.
        out = self._findings(
            self._c6_events(
                "PreToolUse:Bash hook error: pipe this into jq before reading it."
            ),
            "C6",
            "never grep on a structured file",
        )
        a11 = [f for f in out if f["violated_signal"] == "A11"]
        self.assertEqual(len(a11), 1)
        self.assertFalse(a11[0]["gate_observed"])

    def test_A19_unwraps_wrapper_commands(self):
        # timeout/sudo/env/time must not become the shape — the wrapped
        # command is the probe. `timeout 300 gh api ...` counted as "timeout".
        import importlib

        del importlib  # keep linters quiet; module already loaded above
        for cmd, want in (
            ("timeout 300 gh api repos/x", "gh api"),
            ("sudo gh pr view 1", "gh pr view"),
            ("env FOO=1 gh pr view 2", "gh pr view"),
            ("nice -n 5 docker ps", "docker ps"),
        ):
            self.assertEqual(detect.command_shapes(cmd), [want], cmd)

    def test_remote_flag_scoped_to_network_git(self):
        self.assertTrue(detect.is_remote_shape("git push"))
        self.assertTrue(detect.is_remote_shape("git fetch"))
        self.assertFalse(detect.is_remote_shape("git status"))
        self.assertFalse(detect.is_remote_shape("git log"))
        self.assertTrue(detect.is_remote_shape("gh api"))

    def test_git_subcommand_depth_is_one(self):
        # `git push origin main` and `git push` are the same probe.
        self.assertEqual(detect.command_shapes("git push origin main"), ["git push"])
        self.assertEqual(detect.command_shapes("git push"), ["git push"])
        # gh nests two deep.
        self.assertEqual(detect.command_shapes("gh pr view 1"), ["gh pr view"])

    def test_quoted_separators_are_not_statement_boundaries(self):
        """A pipe inside a jq program is jq syntax, not a second command."""
        self.assertEqual(
            detect.command_shapes(
                "gh pr checks 329 --repo x/y --json bucket "
                """--jq '[.[]|select(.bucket=="pending")] | length'"""
            ),
            ["gh pr checks"],
        )
        self.assertEqual(
            detect.command_shapes(
                """gh api repos/x/y --jq '.s[] | select(.c|startswith("cov"))'"""
            ),
            ["gh api"],
        )

    def test_newlines_inside_an_inline_script_are_not_boundaries(self):
        """`python3 -c "..."` is one command, not one per line of the script."""
        self.assertEqual(
            detect.command_shapes('/usr/bin/python3 -c "\nimport yaml\nprint(1)\n"'),
            ["python3"],
        )

    def test_real_separators_still_split(self):
        self.assertEqual(
            detect.command_shapes("git status && git push"), ["git status", "git push"]
        )
        self.assertEqual(
            detect.command_shapes("gh run list | head -3"), ["gh run list", "head"]
        )
        self.assertEqual(
            detect.command_shapes("cat f.txt | jq -r '.a|.b'"), ["cat", "jq"]
        )

    def test_command_substitution_inside_double_quotes_still_counts(self):
        """`$(...)` and backticks do expand inside double quotes."""
        self.assertEqual(
            detect.command_shapes('echo "$(git rev-parse HEAD)"'), ["git rev-parse"]
        )
        self.assertEqual(detect.command_shapes('X="`git describe`"'), ["git describe"])

    def test_command_after_a_substitution_is_not_lost(self):
        """Closing `$( )` must return to the command that wrapped it."""
        self.assertEqual(
            detect.command_shapes('FOO="$(git rev-parse HEAD)" gh pr view 1'),
            ["git rev-parse", "gh pr view"],
        )
        self.assertEqual(
            detect.command_shapes("X=$(git describe) && gh pr create"),
            ["git describe", "gh pr create"],
        )
        self.assertEqual(
            detect.command_shapes('echo "$(git log -1)" | gh pr comment 1'),
            ["git log", "gh pr comment"],
        )
