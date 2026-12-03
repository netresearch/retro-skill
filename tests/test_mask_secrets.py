# SPDX-License-Identifier: MIT
# SPDX-FileCopyrightText: Lufox Digital GmbH

"""Tests for skills/retro/scripts/mask-secrets.py and the fields it guards (#140).

Every credential-shaped sample is assembled at runtime from a prefix and filler,
so no string in this file looks like a live secret to a scanner.
"""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = REPO_ROOT / "skills" / "retro" / "scripts"


def _load(name: str, file: str):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / file)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


ms = _load("mask_secrets", "mask-secrets.py")
dm = _load("detect_mechanical", "detect-mechanical.py")
scs = _load("scan_cross_session", "scan-cross-session.py")
dss = _load("derive_session_scope", "derive-session-scope.py")

GH = "ghp_" + "Ab1" * 12
PEM_TYPE = "RSA " + "PRIVATE KEY"
PEM_BODY = "MIIE" + "q" * 60 + "\n" + "Zm9v" * 15

# One sample per alternative in ms.ALTERNATIVES; the secret part of each is
# SECRET_PART[name], which must be gone from the masked text.
SAMPLES = {
    "gitlab_pat": "token glpat-" + "x1Y2z3" * 4 + " end",
    "github_token": f"GH_TOKEN={GH} gh pr create",
    "github_fine_grained": "github_pat_" + "11AB" * 6 + "_" + "cd9" * 10,
    "sk_key": "key sk-ant-api03-" + "Q7w" * 12 + "-" + "Zz9" * 5 + "AA",
    "aws_access_key": "aws AKIA" + "IOSFODNN7EXAMPL" + "Q done",
    "slack_token": "slack xoxb-" + "1234-5678-" + "aBcD" * 4,
    "pem_private_key": f"-----BEGIN {PEM_TYPE}-----\n{PEM_BODY}\n-----END {PEM_TYPE}-----",
    "authorization_header": 'curl -H "Authorization: Bearer ' + "tk9" * 10 + '" x',
    "jwt": "jwt eyJ" + "hbGciOiJI" + ".eyJ" + "zdWIiOiIx" + "." + "SflKxwRJ" * 3,
    "url_credentials": "https://oauth2:" + "s3cr" * 5 + "@git.example.org/g/r.git",
    "private_token_header": "curl -H 'PRIVATE-" + "TOKEN: " + "tok3" * 6 + "' x",
    "vault_token": "VAULT_TOKEN=hvs." + "CAES" + "Qx7" * 8,
    "npm_token": "npm_" + "Zx8" * 12,
    "google_api_key": "key AIza" + "Sy" + "Kq9" * 11,
    "aws_secret_key": "AWS_SECRET_" + "ACCESS_KEY=" + "Ab1/" * 10,
    "gitlab_other_token": "deploy gl" + "dt-" + "Rk4" * 8 + " end",
    "huggingface_token": "hub hf" + "_" + "Hq7" * 11,
    "stripe_key": "stripe sk" + "_live_" + "St5" * 8,
    "api_key_header": "curl -H 'X-API-" + "Key: " + "ak2" * 8 + "' u",
    "cookie_header": "Cookie: session=" + "ck8" * 6 + "; theme=dark",
    "query_credential": "https://api.example.org/v1?access_"
    + "token="
    + "qt6" * 8
    + "&page=2",
}
SECRET_PART = {
    "gitlab_pat": "x1Y2z3x1Y2z3",
    "github_token": GH[4:],
    "github_fine_grained": "11AB11AB",
    "sk_key": "Q7wQ7wQ7w",
    "aws_access_key": "IOSFODNN7EXAMPL",
    "slack_token": "aBcDaBcD",
    "pem_private_key": "Zm9vZm9v",
    "authorization_header": "tk9tk9",
    "jwt": "SflKxwRJ",
    "url_credentials": "s3cr",
    "private_token_header": "tok3tok3",
    "vault_token": "Qx7Qx7",
    "npm_token": "Zx8Zx8",
    "google_api_key": "Kq9Kq9",
    "aws_secret_key": "Ab1/Ab1/",
    "gitlab_other_token": "Rk4Rk4",
    "huggingface_token": "Hq7Hq7",
    "stripe_key": "St5St5",
    "api_key_header": "ak2ak2",
    "cookie_header": "ck8ck8",
    "query_credential": "qt6qt6",
}

NEGATIVES = [
    "ordinary text about a failing test and a retry",
    "commit 4f2a9c0e8b7d6a5f4e3d2c1b0a9f8e7d6c5b4a39 on main",
    "uuid 123e4567-e89b-12d3-a456-426614174000",
    "task-runner and desk-top and sk-learn-compatible-transformer",
    "git@github.com:octo/repo.git",
    "ssh://git@host.example.org/x.git",
    "https://github.com/o/r/pull/1",
    "Authorization header missing",
    "AKIA is a prefix, AKIAshort is not a key",
    # One look-alike per alternative added for the review's A-F9.
    "PRIVATE-TOKEN header missing",
    'curl -H "PRIVATE-TOKEN: $GITLAB_TOKEN" and {"PRIVATE-TOKEN": token}',
    "curl -u sebastian https://x.example.org",
    "docker run -u 1000:1000 img and git push -u origin a:b",
    "hvs.short is no vault token",
    "npm_config_registry and npm_" + "a" * 20,
    "AIzaShort is no key",
    "AWS_SECRET_ACCESS_KEY=$SECRET",
    "https://example.org:8443/path@x",
    "https://example.org:$PORT/path@x and http://localhost:{port}/@vite/client",
    "http://h:<port>/@x and http://[::1]:5173/@vite/client",
    "http://h:8080?next=/a@b and [a](http://h:8080),[x](https://npmjs.com/@s/x)",
    # Longer than the bound that keeps the pattern linear.
    "redis://:" + "a/" * 101 + "@host",
    "the hf_ prefix and sk_live_ alone are no keys",
    "X-API-Key header missing, Cookie header missing",
    "curl -H 'X-API-Key: $KEY' -H 'Cookie: $C' https://example.org/?token=$T",
    "https://example.org/search?q=token&page=2",
    # Look-alikes of the API-key header and `key=` query forms.
    "Api-Key header missing; set the API key and the X-Auth-Token header",
    "an api key: ask the admin, the auth token: see Vault",
    "curl -H 'X-Redmine-API-Key: $KEY' -H 'X-Auth-Token: $T' https://x/?key=$K",
    "https://example.org/?keyword=a&monkey=b and the key=value pair",
]


class SecretAssignmentTest(unittest.TestCase):
    """A value assigned to a name ending in a secret word is masked."""

    def test_assignments_are_masked(self):
        for text, secret in (
            ("PASSWORD=" + "pw4" * 4 + " ./run", "pw4pw4"),
            ("export API_TOKEN=" + "at3" * 5, "at3at3"),
            ("DB_PASSWORD='" + "dp5" * 4 + "' make", "dp5dp5"),
            ("mysqldump --password=" + "mp1" * 4, "mp1mp1"),
            ("client_secret=" + "cs7" * 5, "cs7cs7"),
            ("STRIPE_API_KEY=" + "sk9" * 5, "sk9sk9"),
            ("export PGPASSWORD=" + "pg2" * 4, "pg2pg2"),
            ("VAULTTOKEN=" + "vt6" * 4, "vt6vt6"),
        ):
            with self.subTest(text):
                out = ms.mask(text)
                self.assertNotIn(secret, out)
                self.assertIn(ms.MARKER, out)
                self.assertNotIn(secret, ms.squeeze(text, 1000))

    def test_quoted_value_is_masked_to_its_closing_quote(self):
        self.assertEqual(
            ms.mask("DB_PASSWORD='correct horse battery' ./run"),
            "DB_PASSWORD='[REDACTED]' ./run",
        )
        self.assertEqual(ms.mask('X_TOKEN="p q r" y'), 'X_TOKEN="[REDACTED]" y')
        self.assertEqual(
            ms.mask('curl -d "token=" --data-urlencode "ref=main"'),
            'curl -d "token=" --data-urlencode "ref=main"',
        )

    def test_name_stays_readable(self):
        self.assertEqual(
            ms.mask("export API_TOKEN=abc123 && x"), "export API_TOKEN=[REDACTED] && x"
        )

    def test_variables_and_lookalikes_are_left_alone(self):
        for text in (
            "GITLAB_TOKEN=$GITLAB_TOKEN glab api user",
            'PASSWORD="${DB_PASSWORD}"',
            "PWD=/home/user/project",
            "max_tokens=4096 and tokens=12",
            "TOKEN_COUNT=3",
            "if token === expected and password == other",
        ):
            with self.subTest(text):
                self.assertEqual(ms.mask(text), text)

    def test_a_shape_match_is_not_masked_twice(self):
        self.assertEqual(
            ms.mask(SAMPLES["github_token"]), "GH_TOKEN=[REDACTED] gh pr create"
        )


class AlternativesTest(unittest.TestCase):
    def test_every_alternative_has_exactly_one_sample(self):
        # Adding an alternative without a sample, or dropping one, fails here.
        self.assertEqual(set(SAMPLES), set(ms.ALTERNATIVES))
        self.assertEqual(set(SECRET_PART), set(ms.ALTERNATIVES))

    def test_each_sample_matches_its_own_alternative(self):
        for name, sample in SAMPLES.items():
            with self.subTest(name):
                m = ms.SECRET.search(sample)
                self.assertIsNotNone(m)
                self.assertEqual(m.lastgroup, name)

    def test_each_sample_is_masked(self):
        for name, sample in SAMPLES.items():
            with self.subTest(name):
                self.assertIn(SECRET_PART[name], sample)
                out = ms.mask(sample)
                self.assertNotIn(SECRET_PART[name], out)
                self.assertIn(ms.MARKER, out)
                squeezed = ms.squeeze(sample, 1000)
                self.assertNotIn(SECRET_PART[name], squeezed)

    def test_negatives_are_left_alone(self):
        for text in NEGATIVES:
            with self.subTest(text):
                self.assertIsNone(ms.SECRET.search(text))
                self.assertEqual(ms.mask(text), text)

    def test_context_around_the_masked_value_stays_readable(self):
        self.assertEqual(
            ms.mask(SAMPLES["authorization_header"]),
            'curl -H "Authorization: Bearer [REDACTED]" x',
        )
        self.assertEqual(
            ms.mask(SAMPLES["url_credentials"]),
            "https://[REDACTED]@git.example.org/g/r.git",
        )

    def test_widened_alternatives_mask_the_reviews_forms(self):
        # A-F9: forms of two existing alternatives that shipped in clear.
        # The sample table holds one sample per alternative, so these stand here.
        password = "hunt" + "er2" * 4
        self.assertEqual(
            ms.mask('{"authorization":"Bearer ' + "abcd" * 4 + '1234"}'),
            '{"authorization":"Bearer [REDACTED]"}',
        )
        self.assertEqual(
            ms.mask(f"redis://:{password}@host:6379"), "redis://[REDACTED]@host:6379"
        )
        # An `@` in the password: nothing of it may follow the marker.
        self.assertEqual(
            ms.mask("https://user:p@" + "ss9x@host/"), "https://[REDACTED]@host/"
        )

    def test_a_raw_slash_in_a_url_password_is_masked(self):
        for text, expected in (
            ("postgres://app:S3" + "cr/tPw99@db/x", "postgres://[REDACTED]@db/x"),
            ("redis://:a/b@" + "c+d/e==@host:6379", "redis://[REDACTED]@host:6379"),
            # Without a user part, digits before the slash are no port.
            ("redis://:12/a" + "b@host:6379", "redis://[REDACTED]@host:6379"),
            # A token another pattern masked inside the password.
            (
                "postgres://app:ab/gh" + "p_" + "Ab1" * 12 + "/tail@db",
                "postgres://[REDACTED]@db",
            ),
            # A value another pattern masks is not cut at its `@`.
            (
                "http://[::1]:8080/?pass" + "word=p@ss9",
                "http://[::1]:8080/?password=[REDACTED]",
            ),
            (
                "redis://:a/b@h/?pass" + "word=p@ss9",
                "redis://[REDACTED]@h/?password=[REDACTED]",
            ),
            # The slash of a path is not searched when the userinfo ended before it.
            ("https://u:" + "pw77@host/a@b", "https://[REDACTED]@host/a@b"),
        ):
            with self.subTest(expected=expected):
                self.assertEqual(ms.mask(text), expected)

    def test_vendor_api_key_headers_and_key_query_are_masked(self):
        # Header names other than `X-API-Key`, and Redmine's `?key=`, shipped
        # in clear. The sample table holds one sample per alternative.
        value = "rk7" + "Q" * 21
        for text, expected in (
            (
                "curl -H 'X-Redmine-" + "API-Key: {v}' https://r",
                "curl -H 'X-Redmine-API-Key: [REDACTED]' https://r",
            ),
            ("x-api" + "key: {v}", "x-apikey: [REDACTED]"),
            ("Api-" + "Key: {v}", "Api-Key: [REDACTED]"),
            ("X-Auth-" + "Token: {v}", "X-Auth-Token: [REDACTED]"),
            ('{{"X-Auth-' + 'Token": "{v}"}}', '{"X-Auth-Token": "[REDACTED]"}'),
            (
                "https://r.example.org/issues.json?" + "key={v}&limit=5",
                "https://r.example.org/issues.json?key=[REDACTED]&limit=5",
            ),
            (
                "curl 'https://x/a?page=1&" + "KEY={v}'",
                "curl 'https://x/a?page=1&KEY=[REDACTED]'",
            ),
            # An HTML page in a tool result escapes the separator.
            (
                '<a href="/issues?page=1&amp;' + 'key={v}">',
                '<a href="/issues?page=1&amp;key=[REDACTED]">',
            ),
            (
                "/x?a=1&amp;" + "access_token={v}&amp;b=2",
                "/x?a=1&amp;access_token=[REDACTED]&amp;b=2",
            ),
        ):
            with self.subTest(text):
                self.assertEqual(ms.mask(text.format(v=value)), expected)
                self.assertNotIn(value, ms.squeeze(text.format(v=value), 1000))

    def test_curl_user_password_is_masked(self):
        """Not an alternative (see mask-secrets.py): its own pass, its own test."""
        password = "hunt3r" * 3
        self.assertEqual(
            ms.mask(f"curl -u sebastian:{password} https://x.example.org"),
            "curl -u sebastian:[REDACTED] https://x.example.org",
        )
        self.assertNotIn(password, ms.squeeze(f"curl -u sebastian:{password}", 1000))

    def test_other_secrets_in_a_curl_command_with_a_user_are_masked(self):
        """A curl match that kept `curl … -u` readable shipped every secret in
        that span in clear: bearer tokens, credentialed URLs, GitLab tokens."""
        password = "s3cret" + "Pw" * 4
        for secret, text in (
            ("tk9" * 10, 'curl -H "Authorization: Bearer {s}" -u alice:{p} x'),
            ("tok7" * 6, "curl https://u:{s}@host/x -u alice:{p}"),
            ("glpat-" + "a1" * 12, "curl -H 'PRIVATE-TOKEN: {s}' -u alice:{p} x"),
        ):
            with self.subTest(text):
                out = ms.mask(text.format(s=secret, p=password))
                self.assertNotIn(secret, out)
                self.assertNotIn(password, out)

    def test_every_curl_user_option_is_masked(self):
        """Every user option of one curl command is masked, the short and the
        `--user=` form; a user without a password stays as it is."""
        first, second = "pass1" + "x" * 8, "pass2" + "y" * 8
        self.assertEqual(
            ms.mask(f"curl -u alice:{first} --user=bob:{second} -u carol https://x"),
            "curl -u alice:[REDACTED] --user=bob:[REDACTED] -u carol https://x",
        )

    def test_attached_curl_user_is_masked(self):
        password = "att4ched" * 2
        self.assertEqual(
            ms.mask(f"curl -ualice:{password} https://x"),
            "curl -ualice:[REDACTED] https://x",
        )

    def test_long_equals_run_after_a_curl_user_option_stays_linear(self):
        """Sonar S8786: `[\\s=]*` and the user part both matched `=`, so a run
        of `=` without a `:` backtracked quadratically."""
        text = "curl -u" + "=" * 60000
        start = time.perf_counter()
        ms.mask(text)
        self.assertLess(time.perf_counter() - start, 1.0)

    def test_pem_body_without_footer_is_masked(self):
        cut = f"-----BEGIN {PEM_TYPE}-----\n{PEM_BODY}"
        self.assertNotIn("Zm9v", ms.squeeze(cut, 1000))


class SqueezeOrderTest(unittest.TestCase):
    def test_token_straddling_the_limit_ships_no_head(self):
        text = "x" * 190 + " " + GH + " tail"
        head = GH[:12]
        # Truncating first leaves a head too short for the pattern to see:
        self.assertIn(head[:9], ms.mask(text[:200]))
        # squeeze masks first, so nothing of the token reaches the output.
        out = ms.squeeze(text, 200)
        self.assertEqual(len(out), 200)
        self.assertNotIn("ghp_", out)
        self.assertNotIn(GH[4:9], out)

    def test_whitespace_is_collapsed(self):
        self.assertEqual(ms.squeeze("  a\n\n b\t c  ", 100), "a b c")


class DetectMechanicalFieldsTest(unittest.TestCase):
    def _transcript(self, events: list[dict]) -> Path:
        tmp = tempfile.NamedTemporaryFile(  # noqa: SIM115 -- unlinked in cleanup
            mode="w", suffix=".jsonl", delete=False
        )
        for ev in events:
            tmp.write(json.dumps(ev) + "\n")
        tmp.close()
        path = Path(tmp.name)
        self.addCleanup(path.unlink)
        return path

    @staticmethod
    def _bash(tool_id: str, cmd: str, result: str, is_error: bool) -> list[dict]:
        use = {"type": "tool_use", "id": tool_id, "name": "Bash"}
        use["input"] = {"command": cmd}
        res = {"type": "tool_result", "tool_use_id": tool_id, "content": result}
        res["is_error"] = is_error
        return [
            {"type": "assistant", "message": {"content": [use]}},
            {"type": "user", "message": {"content": [res]}},
        ]

    def test_reread_path_is_masked(self):
        path_with_secret = "/srv/backup/DB_PASSWORD=" + "Rr8" * 4 + "/dump.sql"
        events = []
        for tool_id in ("r1", "r2"):
            use = {"type": "tool_use", "id": tool_id, "name": "Read"}
            use["input"] = {"file_path": path_with_secret}
            res = {"type": "tool_result", "tool_use_id": tool_id, "content": "x"}
            events += [
                {"type": "assistant", "message": {"content": [use]}},
                {"type": "user", "message": {"content": [res]}},
            ]
        out = subprocess.run(
            [
                sys.executable,
                str(SCRIPTS / "detect-mechanical.py"),
                "--transcript-file",
                str(self._transcript(events)),
                "--signals",
                "A12",
            ],
            capture_output=True,
            text=True,
            check=True,
        ).stdout
        finding = json.loads(out)["findings"][0]
        self.assertEqual(finding["signal"], "A12")
        self.assertNotIn("Rr8Rr8", out)
        self.assertEqual(finding["path"], "/srv/backup/DB_PASSWORD=[REDACTED]")

    def test_issue_140_failed_pr_create_prints_no_token(self):
        # The issue's reproduction: the token sits in the command and again in
        # the remote URL the error output echoes.
        cmd = f"GH_TOKEN={GH} gh pr create --title x --body y"
        err = (
            "Exit code 1\nfatal: unable to access "
            f"'https://x-access-token:{GH}@github.com/o/r.git/': 403"
        )
        path = self._transcript(self._bash("t1", cmd, err, True))
        out = subprocess.run(
            [
                sys.executable,
                str(SCRIPTS / "detect-mechanical.py"),
                "--transcript-file",
                str(path),
                "--signals",
                "A17",
            ],
            capture_output=True,
            text=True,
            check=True,
        ).stdout
        finding = json.loads(out)["findings"][0]
        self.assertEqual(finding["signal"], "A17")
        self.assertNotIn(GH[4:12], out)
        self.assertNotIn(GH[-8:], out)
        self.assertIn("GH_TOKEN=[REDACTED] gh pr create", finding["command"])
        self.assertIn("https://[REDACTED]@github.com", finding["stderr"])

    def test_every_snippet_signal_masks(self):
        aws = "AKIA" + "IOSFODNN7EXAMPL" + "Q"
        tool_uses = [
            (0, "Bash", {"command": f"GH_TOKEN={GH} git push origin main"}, "", True),
            (1, "Bash", {"command": f"cat x.json | grep {GH} a.json"}, "", False),
            (2, "Bash", {"command": f"cat {GH}.py"}, "", False),
            (
                3,
                "Bash",
                {"command": f"git commit -m 'Generated with Claude {GH}'"},
                "",
                0,
            ),
            (4, "Bash", {"command": "x"}, f"warning: deprecated {GH}", False),
            (
                5,
                "Bash",
                {"command": f"until [ $pending == 0 ]; do sleep 1 {GH}; done"},
                "",
                0,
            ),
        ]
        findings = (
            dm.signal_tool_errors(tool_uses)
            + dm.signal_main_branch_work(tool_uses)
            + dm.signal_wrong_tool_choice(tool_uses)
            + dm.signal_bot_attribution(tool_uses)
            + dm.signal_outdated_tool(tool_uses)
            + dm.signal_upstream_failure(tool_uses)
            + dm.signal_wait_loop_inefficiency(tool_uses)
            + dm.signal_skipped_verification([(9, f"All tests pass {aws}")], [])
            + dm.signal_user_corrections([(8, f"No, wrong key {aws}")])
        )
        signals = {f["signal"] for f in findings}
        expected = {"A1", "A6", "A11", "A13", "A14", "A15", "A16", "A17", "A20"}
        self.assertEqual(signals, expected)
        self.assertEqual(
            {f["name"] for f in findings if f["signal"] == "A11"},
            {"structured_file_misuse", "cat_instead_of_read"},
        )
        dumped = json.dumps(findings)
        self.assertNotIn(GH[4:12], dumped)
        self.assertNotIn("IOSFODNN", dumped)

    def test_prompt_keys_are_masked_before_lowercasing(self):
        aws = "AKIA" + "IOSFODNN7EXAMPL" + "Q"
        texts = [(i, f"please use key {aws} for step {i % 2}") for i in range(4)]
        findings = dm.signal_prompt_repetition(texts)
        findings += dm.signal_prompt_sequence_repetition(texts, n=2)
        self.assertEqual({f["signal"] for f in findings}, {"A7", "A8"})
        dumped = json.dumps(findings)
        self.assertNotIn("iosfodnn", dumped)
        self.assertIn("[redacted]", dumped)

    def test_retry_call_is_masked_from_the_raw_command(self):
        # In JSON text the quote before the value is escaped, and the mask
        # then kept the secret: `API_TOKEN=[REDACTED]"s3cr3t…`.
        cmd = 'export API_TOKEN="s3cr3tvalue1234567"; gh pr view 7'
        tool_uses = [(i * 2, "Bash", {"command": cmd}, "", False) for i in range(3)]
        findings = dm.signal_retry_clusters(tool_uses)
        self.assertEqual(len(findings), 1, findings)
        self.assertNotIn("s3cr3tvalue", json.dumps(findings))
        self.assertIn("[REDACTED]", findings[0]["call"])

    def test_retry_call_is_masked_in_a_nested_argument(self):
        # repr() escapes a single quote in a string holding both kinds, and the
        # mask then kept the secret: `API_TOKEN=[REDACTED]'s3cr3t…\'`.
        inp = {"args": ["API_TOKEN='s3cr3tvalue1234567' \"q\""]}
        tool_uses = [(i * 2, "mcp__x__run", inp, "", False) for i in range(3)]
        findings = dm.signal_retry_clusters(tool_uses)
        self.assertEqual(len(findings), 1, findings)
        self.assertNotIn("s3cr3tvalue", json.dumps(findings))

    def test_retry_call_masks_an_authorization_argument(self):
        # The header mask needs a colon; `k=v` hid the header from it.
        bearer = {"Authorization": "Bearer abcdefghijklmnopqrstuvwxyz0123"}
        for inp in (bearer, {"headers": bearer}, {"auth": {"password": "pw-1234567"}}):
            with self.subTest(inp=inp):
                uses = [(i * 2, "mcp__x__y", inp, "", False) for i in range(3)]
                findings = dm.signal_retry_clusters(uses)
                self.assertEqual(len(findings), 1, findings)
                dumped = json.dumps(findings)
                self.assertNotIn("abcdefghij", dumped)
                self.assertNotIn("pw-1234567", dumped)

    def test_retry_call_hides_a_whole_masked_value(self):
        # The mask stops at a space and covers one credential per hit; the
        # finding hides the whole value instead.
        cases = (
            {"password": "horse battery staple"},
            {"auth": {"password": "horse battery staple"}},
            {"args": ["password=horse battery staple"]},
            {"password": ["horse", "battery", "staple"]},
            {"Cookie": "api_token=tok-abcdef123456; session=horse battery staple"},
        )
        bash = {
            "command": "curl --data 'password=horse battery staple' https://x.invalid"
        }
        for name, inp in [("mcp__x__y", c) for c in cases] + [("Bash", bash)]:
            with self.subTest(inp=inp):
                uses = [(i * 2, name, inp, "", False) for i in range(3)]
                findings = dm.signal_retry_clusters(uses)
                self.assertEqual(len(findings), 1, findings)
                dumped = json.dumps(findings)
                self.assertNotIn("battery", dumped)
                self.assertNotIn("tok-abcdef", dumped)

    def test_permission_prefix_is_masked(self):
        tool_uses = [
            (i * 20, "Bash", {"command": f"GH_TOKEN={GH} gh pr view"}, "", False)
            for i in range(3)
        ]
        findings = dm.signal_permission_reapproval(tool_uses)
        self.assertEqual([f["prefix"] for f in findings], ["GH_TOKEN=[REDACTED] gh"])


class ScanCrossSessionFieldsTest(unittest.TestCase):
    def test_correction_key_masks_before_lowercasing(self):
        key = scs._correction_key("No, use AKIA" + "IOSFODNN7EXAMPL" + "Q instead")
        self.assertNotIn("iosfodnn", key)
        self.assertIn("[redacted]", key)

    def test_failure_key_and_example_are_masked(self):
        call = {
            "name": "Bash",
            "result": f"Exit code 128\nfatal: auth failed for https://u:{GH}@h.example.org/r",
            "is_error": True,
        }
        reason, key, line = scs._failure_key(call, False)
        self.assertIsNone(reason)
        self.assertNotIn(GH[4:9], json.dumps([key, line]))
        # Outside a URL the marker survives normalise(): no digits, no hex
        # run, no slash. (Inside one, PATH_RE folds it into `<path>`.)
        call["result"] = f"Exit code 1\nerror: bad credentials {GH} rejected"
        reason, key, line = scs._failure_key(call, False)
        self.assertIsNone(reason)
        self.assertEqual(key[2], "error: bad credentials [REDACTED] rejected")
        self.assertEqual(line, "error: bad credentials [REDACTED] rejected")


class DeriveSessionScopeFieldsTest(unittest.TestCase):
    def test_unresolved_forge_command_is_masked(self):
        events = DetectMechanicalFieldsTest._bash(
            "t0", f"GH_TOKEN={GH} gh pr edit --add-label x", "", False
        )
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "t.jsonl"
            path.write_text("\n".join(json.dumps(e) for e in events), encoding="utf-8")
            data = dss.collect_artefacts(path)
        self.assertEqual(
            data["unresolved_forge_commands"],
            ["GH_TOKEN=[REDACTED] gh pr edit --add-label x"],
        )

    def test_unresolved_path_is_masked(self):
        events = DetectMechanicalFieldsTest._bash(
            "t0", f"git -C /no/such/{GH} status", "", False
        )
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "t.jsonl"
            path.write_text("\n".join(json.dumps(e) for e in events), encoding="utf-8")
            data = dss.collect(path)
        self.assertEqual(data["unresolved_paths"], ["/no/such/[REDACTED]"])


if __name__ == "__main__":
    unittest.main()
