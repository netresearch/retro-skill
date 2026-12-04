#!/usr/bin/env -S uv run --script
# SPDX-License-Identifier: MIT
# SPDX-FileCopyrightText: Lufox Digital GmbH
#
# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///

"""check-upstream-sources.py — mechanical upstream-drift pre-pass for
`/retro audit --scope skill`.

Scans a skill repository for claims that delegate authority to an external
canonical source and checks the *mechanically checkable* half of the drift
question:

- markdown links on lines carrying an ``[upstream]`` provenance label in
  ``references/*.md`` (and the skill's ``SKILL.md``) — is the URL still
  alive?
- ``source:`` URLs in ``checkpoints.yaml`` entries — alive? — and their
  ``verified:`` dates — older than ``--max-age-days``?

Whether the live page still *says* what the local summary claims is the LLM
half of the audit and is deliberately out of scope here; this script only
tells the auditor which sources are dead, redirected away, or overdue for a
re-read.

A redirect is followed. When it ends on a different host, path or query (a
login wall, a moved page), ``upstream_source_redirected`` names the final URL;
a change of scheme alone or of a trailing slash is not reported.

Only https URLs on public hosts are requested. A URL comes from the files of
the skill under audit, so before each connection, including every redirect,
the host is resolved and refused when any of its addresses is not globally
routable (loopback, private, link-local, carrier-grade NAT, reserved);
the connection then goes to the address that was checked. An http URL, a
redirect to one, or a refused host is reported as ``upstream_probe_failed``.
Proxy environment variables are not used.

Probe discipline: a failed request is a transport fact before it is a
finding. Only 404/410 count as ``upstream_source_dead``; timeouts, TLS
errors, 403s and 5xx are emitted as ``upstream_probe_failed`` (unknown →
re-check), never as "the page is gone".

Output mirrors detect-mechanical.py: a JSON envelope with ``findings``
carrying ``signal: B14`` (doc drift) candidates for the classifier. Exit
code is 0 unless ``--strict`` is given and at least one dead, stale or
invalid-date finding exists.

checkpoints.yaml is read line-based for three scalar keys (``provenance:``,
``source:``, ``verified:``) so the script stays stdlib-only; the keys are
flat scalars by schema, so this is safe.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import datetime as _dt
import http.client
import ipaddress
import json
import re
import socket
import ssl
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

# One level of balanced parentheses inside the URL, as in Wikipedia's
# `Foo_(bar)`; `[^)\s]+` stopped at the first `)` and probed a truncated URL.
MD_LINK = re.compile(r"\[[^\]]*\]\((https?://(?:[^()\s]|\([^()\s]*\))+)\)")
# Same one level of balanced parentheses for a bare URL in a checkpoint source.
BARE_URL = re.compile(r"(?<!\()(https?://(?:[^\s()\"'`>]|\([^\s()\"'`>]*\))+)")
UPSTREAM_MARK = re.compile(r"\[upstream\]", re.IGNORECASE)
VERIFIED_RE = re.compile(r"^\s*verified:\s*[\"']?(\d{4}-\d{2}-\d{2})")
SOURCE_RE = re.compile(r"^\s*source:\s*(.*)$")
ID_RE = re.compile(r"^\s*-\s+id:\s*[\"']?([A-Za-z0-9_-]+)")

USER_AGENT = (
    "retro-skill-upstream-check/1.0 (+https://github.com/lufox-digital/retro-skill)"
)
# One line of context on each side: the label and its link are frequently
# split across a wrapped line ("[Foo](url)\n`[upstream]`").
LABEL_WINDOW = 1


def _clean_url(url: str) -> str:
    return url.rstrip(".,;:")


def collect_markdown(root: Path) -> list[dict]:
    """URLs on (or one line around) an [upstream]-labelled line."""
    out: list[dict] = []
    files = sorted(root.glob("references/*.md")) + [
        p for p in [root / "SKILL.md"] if p.is_file()
    ]
    for path in files:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        marked = {i for i, line in enumerate(lines) if UPSTREAM_MARK.search(line)}
        wanted: set[int] = set()
        for i in marked:
            for j in range(i - LABEL_WINDOW, i + LABEL_WINDOW + 1):
                if 0 <= j < len(lines):
                    wanted.add(j)
        for i in sorted(wanted):
            for match in MD_LINK.finditer(lines[i]):
                out.append(
                    {
                        "url": _clean_url(match.group(1)),
                        "file": str(path.relative_to(root)),
                        "line": i + 1,
                        "origin": "markdown [upstream] label",
                    }
                )
    return out


def _scan_checkpoint_line(
    line: str, lineno: int, rel: str, current_id: str, urls: list, verified: list
) -> str:
    """Handle one checkpoints.yaml line; returns the (possibly new) entry id."""
    m = ID_RE.match(line)
    if m:
        return m.group(1)
    m = SOURCE_RE.match(line)
    if m:
        value = m.group(1).strip().strip("\"'")
        for match in BARE_URL.finditer(value):
            urls.append(
                {
                    "url": _clean_url(match.group(0)),
                    "file": rel,
                    "line": lineno,
                    "origin": f"checkpoint {current_id} source",
                }
            )
        return current_id
    m = VERIFIED_RE.match(line)
    if m:
        verified.append(
            {
                "checkpoint": current_id,
                "date": m.group(1),
                "file": rel,
                "line": lineno,
            }
        )
    return current_id


def collect_checkpoints(root: Path) -> tuple[list[dict], list[dict]]:
    """(url occurrences, stale-candidates) from checkpoints.yaml source:/verified:."""
    urls: list[dict] = []
    verified: list[dict] = []
    path = root / "checkpoints.yaml"
    if not path.is_file():
        return urls, verified
    rel = str(path.relative_to(root))
    current_id = "?"
    for i, line in enumerate(path.read_text(encoding="utf-8").splitlines()):
        current_id = _scan_checkpoint_line(line, i + 1, rel, current_id, urls, verified)
    return urls, verified


def _moved(requested: str, final: str) -> bool:
    """True when a redirect changed the host, path or query, not only the
    scheme or a trailing slash."""
    a, b = urllib.parse.urlsplit(requested), urllib.parse.urlsplit(final)
    return (a.hostname, a.path.rstrip("/"), a.query) != (
        b.hostname,
        b.path.rstrip("/"),
        b.query,
    )


def _public_address(host: str, port: int) -> str:
    """The first address `host` resolves to; OSError when any is not public."""
    infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    if not infos:
        raise OSError(f"{host} does not resolve")
    for info in infos:
        address = ipaddress.ip_address(str(info[4][0]).split("%", 1)[0])
        mapped = getattr(address, "ipv4_mapped", None)
        if not address.is_global or (mapped is not None and not mapped.is_global):
            raise OSError(
                f"{host} resolves to {address}, which is not a public address"
            )
    return str(infos[0][4][0])


class _PublicHTTPSConnection(http.client.HTTPSConnection):
    """Connects only to the public address it has just checked."""

    def connect(self) -> None:
        address = _public_address(self.host, self.port)
        sock = socket.create_connection((address, self.port), self.timeout)
        self.sock = self._context.wrap_socket(sock, server_hostname=self.host)  # ty: ignore[missing-attribute]  # CPython sets _context, typeshed omits it


class _PublicHTTPSHandler(urllib.request.HTTPSHandler):
    def https_open(self, req):
        return self.do_open(_PublicHTTPSConnection, req, context=self._context)  # ty: ignore[missing-attribute]  # CPython sets _context, typeshed omits it


class _HTTPSOnlyRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if urllib.parse.urlsplit(newurl).scheme != "https":
            raise urllib.error.URLError(
                f"redirect to a non-https URL refused: {newurl}"
            )
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def public_https_opener() -> urllib.request.OpenerDirector:
    """An opener that speaks https only, to public addresses, without proxies."""
    ctx = ssl.create_default_context()
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    opener = urllib.request.OpenerDirector()
    for handler in (
        urllib.request.UnknownHandler(),
        urllib.request.HTTPDefaultErrorHandler(),
        _HTTPSOnlyRedirects(),
        urllib.request.HTTPErrorProcessor(),
        _PublicHTTPSHandler(context=ctx),
    ):
        opener.add_handler(handler)
    return opener


def probe(
    url: str, timeout: float, opener: urllib.request.OpenerDirector | None = None
) -> tuple[str, int | None, str]:
    """→ (verdict, status, detail); verdict ∈ ok|redirected|dead|probe_failed.

    `opener` defaults to `public_https_opener()`; tests pass another one to
    exercise the redirect verdicts against a local server."""
    if opener is None:
        if urllib.parse.urlsplit(url).scheme != "https":
            return "probe_failed", None, "not requested: only https URLs are probed"
        opener = public_https_opener()
    last_status: int | None = None
    for method in ("HEAD", "GET"):
        req = urllib.request.Request(
            url, method=method, headers={"User-Agent": USER_AGENT}
        )
        try:
            with opener.open(req, timeout=timeout) as resp:
                final = resp.geturl()
                if _moved(url, final):
                    return "redirected", resp.status, f"redirected to {final}"
                return "ok", resp.status, ""
        except urllib.error.HTTPError as exc:
            last_status = exc.code
            if exc.code in (404, 410):
                return "dead", exc.code, f"HTTP {exc.code}"
            if exc.code == 405 and method == "HEAD":
                continue  # server rejects HEAD; retry as GET
            return "probe_failed", exc.code, f"HTTP {exc.code} (not proof of absence)"
        except (OSError, http.client.HTTPException, ValueError) as exc:
            # timeout, TLS, DNS, malformed URL — transport, not absence
            return "probe_failed", last_status, f"{type(exc).__name__}: {exc}"
    return "probe_failed", last_status, "HEAD and GET both rejected"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument(
        "--skill-dir",
        default=".",
        help="skill directory (containing SKILL.md/references/checkpoints.yaml); "
        "repo roots are searched under skills/*/",
    )
    ap.add_argument("--max-age-days", type=int, default=180)
    ap.add_argument("--timeout", type=float, default=10.0)
    ap.add_argument("--offline", action="store_true", help="skip network probes")
    ap.add_argument("--output-format", choices=["json", "text"], default="json")
    ap.add_argument(
        "--strict",
        action="store_true",
        help="exit 1 when dead links, stale verifications or invalid verified: "
        "dates were found",
    )
    args = ap.parse_args()

    base = Path(args.skill_dir)
    roots = [base]
    if not (base / "SKILL.md").is_file():
        roots = sorted(p.parent for p in base.glob("skills/*/SKILL.md"))
    if not roots:
        print(f"error: no SKILL.md under {base}", file=sys.stderr)
        return 2

    occurrences: list[dict] = []
    stale_candidates: list[dict] = []
    for root in roots:
        occurrences.extend(collect_markdown(root))
        urls, verified = collect_checkpoints(root)
        occurrences.extend(urls)
        stale_candidates.extend(verified)

    findings = stale_findings(stale_candidates, args.max_age_days)

    unique: dict[str, list[dict]] = {}
    for occ in occurrences:
        unique.setdefault(occ["url"], []).append(occ)

    probed = 0
    if not args.offline:
        findings.extend(probe_findings(unique, args.timeout))
        probed = len(unique)

    envelope = {
        "skill_dirs": [str(r) for r in roots],
        "urls_total": len(unique),
        "urls_probed": probed,
        "verified_dates_total": len(stale_candidates),
        "findings_total": len(findings),
        "findings": findings,
    }
    render(envelope, args.output_format)

    if args.strict and any(
        f["name"]
        in (
            "upstream_source_dead",
            "upstream_verification_stale",
            "upstream_verification_invalid",
        )
        for f in findings
    ):
        return 1
    return 0


def stale_findings(candidates: list[dict], max_age_days: int) -> list[dict]:
    out: list[dict] = []
    today = _dt.datetime.now(_dt.UTC).date()
    for entry in candidates:
        try:
            verified = _dt.date.fromisoformat(entry["date"])
        except ValueError:
            # Matches the date pattern but names no real day (2026-02-30).
            out.append(
                {
                    "signal": "B14",
                    "name": "upstream_verification_invalid",
                    "file": entry["file"],
                    "line": entry["line"],
                    "checkpoint": entry["checkpoint"],
                    "verified": entry["date"],
                    "detail": f"verified: {entry['date']} is not a calendar date",
                }
            )
            continue
        age = (today - verified).days
        if age > max_age_days:
            out.append(
                {
                    "signal": "B14",
                    "name": "upstream_verification_stale",
                    "file": entry["file"],
                    "line": entry["line"],
                    "checkpoint": entry["checkpoint"],
                    "verified": entry["date"],
                    "age_days": age,
                    "detail": f"verified {age} days ago (max {max_age_days}) — re-read the source",
                }
            )
    return out


def probe_findings(
    unique: dict[str, list[dict]],
    timeout: float,
    opener: urllib.request.OpenerDirector | None = None,
) -> list[dict]:
    out: list[dict] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        results = dict(
            zip(
                sorted(unique),
                pool.map(lambda u: probe(u, timeout, opener), sorted(unique)),
            )
        )
    for url, occs in sorted(unique.items()):
        verdict, status, detail = results[url]
        if verdict == "ok":
            continue
        name = {
            "dead": "upstream_source_dead",
            "redirected": "upstream_source_redirected",
        }.get(verdict, "upstream_probe_failed")
        for occ in occs:
            out.append(
                {
                    "signal": "B14",
                    "name": name,
                    "url": url,
                    "file": occ["file"],
                    "line": occ["line"],
                    "origin": occ["origin"],
                    "status": status,
                    "detail": detail,
                }
            )
    return out


def render(envelope: dict, output_format: str) -> None:
    if output_format == "json":
        print(json.dumps(envelope, indent=2))
        return
    print(
        f"URLs: {envelope['urls_total']} ({envelope['urls_probed']} probed) — "
        f"verified dates: {envelope['verified_dates_total']} — "
        f"findings: {envelope['findings_total']}"
    )
    for f in envelope["findings"]:
        loc = f"{f['file']}:{f['line']}"
        print(
            f"  [{f['name']}] {loc} {f.get('url', f.get('checkpoint', ''))} — {f['detail']}"
        )


if __name__ == "__main__":
    sys.exit(main())
