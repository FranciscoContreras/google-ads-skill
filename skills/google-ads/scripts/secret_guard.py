#!/usr/bin/env python3
# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///
"""secret_guard.py — Pre-flight and pre-publish credential & PII scanner.

Blocks accidental exposure of OAuth client secrets, refresh tokens, legacy
developer tokens, GCP keys, service-account PEM blocks, live 10-digit customer IDs,
and non-placeholder email addresses across repositories, prompts, and logs.

Zero third-party dependencies (Python 3.11+ stdlib).
"""

from __future__ import annotations

import argparse
import json
import os
import re
import stat
import sys
from collections.abc import Iterable
from dataclasses import asdict, dataclass
from pathlib import Path

if sys.version_info < (3, 11):  # noqa: UP036
    sys.exit(f"google-ads-skill needs Python 3.11+ (found {sys.version_info[0]}.{sys.version_info[1]}).")

PLACEHOLDER_MARKERS = (
    "YOUR_",
    "REPLACE_WITH",
    "EXAMPLE",
    "REDACTED",
    "PLACEHOLDER",
    "000-000-0000",
    "0000000000",
    "123-456-7890",
    "1234567890",
    "XXXXXXXXXX",
    "<CID>",
    "<CUSTOMER_ID>",
    "<DEVELOPER_TOKEN>",
)

ALLOWED_EMAIL_DOMAINS = {
    "example.com",
    "example.org",
    "example.net",
    "yourdomain.com",
    "company.com",
    "acme.example",
}

SKIP_DIRS = {
    ".git",
    "__pycache__",
    "node_modules",
    ".venv",
    "venv",
    ".pytest_cache",
    ".ruff_cache",
    ".cache",
}

SECRET_RULES: list[tuple[str, re.Pattern[str], str]] = [
    (
        "google_oauth_client_secret",
        re.compile(r"\bGOCSPX-[A-Za-z0-9_-]{20,}\b"),
        "Google OAuth client secret prefix (GOCSPX-)",
    ),
    (
        "google_oauth_refresh_token",
        re.compile(r"(?<![A-Za-z0-9])1//[0-9A-Za-z_-]{35,}"),
        "Google OAuth refresh token (1//...)",
    ),
    (
        "google_oauth_access_token",
        re.compile(r"\bya29\.[0-9A-Za-z_-]{30,}\b"),
        "Google OAuth bearer access token (ya29....)",
    ),
    (
        "google_oauth_client_id",
        re.compile(r"\b\d{10,}-[a-z0-9]{20,}\.apps\.googleusercontent\.com\b"),
        "Live Google OAuth Client ID (*.apps.googleusercontent.com)",
    ),
    (
        "gcp_api_key",
        re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b"),
        "Google Cloud API key (AIza...)",
    ),
    (
        "private_key_pem",
        re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----"),
        "PEM private key block",
    ),
    (
        "generic_vendor_secret",
        re.compile(
            r"\b(?:sk-[A-Za-z0-9_-]{24,}|sk-ant-[A-Za-z0-9_-]{24,}|ghp_[A-Za-z0-9]{30,}|"
            r"github_pat_[A-Za-z0-9_]{30,}|xox[baprs]-[A-Za-z0-9-]{20,}|re_[A-Za-z0-9_]{20,}|"
            r"rk_live_[A-Za-z0-9]{20,}|sk_live_[A-Za-z0-9]{20,})\b"
        ),
        "Live API key prefix (OpenAI/Anthropic/GitHub/Slack/Resend/Stripe)",
    ),
    (
        "yaml_developer_token",
        re.compile(r"(?i)^\s*developer_token\s*[:=]\s*['\"]?([A-Za-z0-9_-]{22})['\"]?\s*(?:#.*)?$"),
        "22-character Google Ads developer_token assignment (legacy; developer tokens are no longer needed)",
    ),
    (
        "ssh_root_host",
        re.compile(r"\broot@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"),
        "SSH root@host target",
    ),
]

DASHED_CID_RE = re.compile(r"\b(\d{3}-\d{3}-\d{4})\b")
EMAIL_RE = re.compile(r"\b([A-Za-z0-9._%+-]+)@([A-Za-z0-9.-]+\.[A-Za-z]{2,})\b")


@dataclass(frozen=True)
class Finding:
    path: str
    line: int
    rule: str
    description: str


def _is_placeholder_line(line: str) -> bool:
    upper = line.upper()
    return any(marker.upper() in upper for marker in PLACEHOLDER_MARKERS)


def scan_text(text: str, source_label: str = "<memory>", strict_cids: bool = True) -> list[Finding]:
    """Scan text and return findings WITHOUT echoing secret values."""
    findings: list[Finding] = []
    for lineno, raw_line in enumerate(text.splitlines(), start=1):
        # Never waive unambiguous live token prefixes even if a placeholder word appears nearby
        for rule_name, pattern, desc in SECRET_RULES:
            if rule_name == "yaml_developer_token" and _is_placeholder_line(raw_line):
                continue
            if rule_name == "ssh_root_host" and "example." in raw_line.lower():
                continue
            if pattern.search(raw_line):
                findings.append(Finding(source_label, lineno, rule_name, desc))

        if strict_cids:
            for match in DASHED_CID_RE.finditer(raw_line):
                cid = match.group(1)
                if cid not in {"000-000-0000", "123-456-7890", "111-222-3333", "999-999-9999"}:
                    # Ignore standard US phone numbers preceded by (XXX) or +1 or tel:
                    prefix = raw_line[max(0, match.start() - 8) : match.start()]
                    if "tel:" in prefix.lower() or "+1" in prefix:
                        continue
                    findings.append(
                        Finding(
                            source_label,
                            lineno,
                            "live_customer_id_pattern",
                            "Dashed 10-digit ID resembles a real Google Ads Customer ID (use 123-456-7890 in docs)",
                        )
                    )

        for email_match in EMAIL_RE.finditer(raw_line):
            domain = email_match.group(2).lower()
            # Skip package scopes or decorator-like strings if any
            if domain not in ALLOWED_EMAIL_DOMAINS and not domain.endswith(".example"):
                findings.append(
                    Finding(
                        source_label,
                        lineno,
                        "non_placeholder_email",
                        f"Email domain '{domain}' is not an RFC placeholder domain (use example.com)",
                    )
                )
    return findings


def iter_files(root: Path) -> Iterable[Path]:
    if root.is_file():
        yield root
        return
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
        for fname in sorted(filenames):
            path = Path(dirpath) / fname
            if path.is_symlink():
                continue
            yield path


def scan_paths(paths: Iterable[Path], strict_cids: bool = True) -> list[Finding]:
    all_findings: list[Finding] = []
    for target in paths:
        for file_path in iter_files(target):
            # Flag forbidden credential filenames directly if present in a scanned tree
            lower_name = file_path.name.lower()
            if lower_name in {".google-ads.yaml", "google-ads.yaml", ".env", ".env.local", ".env.production"} or (
                "client_secret" in lower_name and not lower_name.endswith(".example")
            ):
                all_findings.append(
                    Finding(
                        str(file_path),
                        1,
                        "forbidden_credential_file",
                        f"Credential file '{file_path.name}' must never exist inside a project repository",
                    )
                )
                continue
            try:
                content = file_path.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                continue
            except OSError:
                continue
            # Do not flag regex definitions inside secret_guard.py itself
            if file_path.name == "secret_guard.py":
                continue
            all_findings.extend(scan_text(content, str(file_path), strict_cids=strict_cids))
    return all_findings


def ensure_outside_git(credential_path: str | Path) -> tuple[bool, str]:
    """Verify a credential file sits outside any Git work tree and has 0600 permissions."""
    resolved = Path(credential_path).expanduser().resolve()
    for parent in [resolved.parent, *resolved.parent.parents]:
        if (parent / ".git").exists():
            return (
                False,
                f"SECURITY BLOCK: Credential file '{resolved}' is inside Git repository '{parent}'. "
                "Move it to ~/.google-ads.yaml (chmod 600) outside all repositories.",
            )
    if resolved.exists() and os.name != "nt":
        mode = stat.S_IMODE(os.stat(resolved).st_mode)
        if mode & 0o077:
            return (
                False,
                f"SECURITY WARNING: '{resolved}' has permissions {oct(mode)} (world/group readable). "
                f"Fix immediately with: chmod 600 '{resolved}'",
            )
    return True, "OK"


def scrub_text(text: str) -> str:
    """Scrub tokens, emails, and 10-digit customer IDs before writing local lesson logs."""
    out = re.sub(r"\bGOCSPX-[A-Za-z0-9_-]{20,}\b", "GOCSPX-REDACTED", text)
    out = re.sub(r"(?<![A-Za-z0-9])1//[0-9A-Za-z_-]{35,}", "1//REDACTED", out)
    out = re.sub(r"\bya29\.[0-9A-Za-z_-]{30,}\b", "ya29.REDACTED", out)
    out = DASHED_CID_RE.sub("000-000-0000", out)
    out = re.sub(r"\bcustomers/\d{10}\b", "customers/0000000000", out)
    out = EMAIL_RE.sub("redacted@example.com", out)
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Scan files/directories for leaked credentials or live IDs.")
    parser.add_argument("paths", nargs="*", default=["."], help="Files or directories to scan (default: .)")
    parser.add_argument(
        "--allow-cids", action="store_true", help="Allow dashed 10-digit customer IDs (for local runtime scratchpads)"
    )
    parser.add_argument("--check-cred-file", help="Verify a credential file sits outside Git with 0600 permissions")
    parser.add_argument("--json", action="store_true", help="Emit findings as JSON")
    args = parser.parse_args(argv)

    if args.check_cred_file:
        ok, msg = ensure_outside_git(args.check_cred_file)
        if args.json:
            print(json.dumps({"ok": ok, "message": msg}))
        else:
            print(msg, file=sys.stdout if ok else sys.stderr)
        return 0 if ok else 5

    targets = [Path(p) for p in args.paths]
    findings = scan_paths(targets, strict_cids=not args.allow_cids)

    if args.json:
        print(
            json.dumps(
                {"clean": len(findings) == 0, "count": len(findings), "findings": [asdict(f) for f in findings]},
                indent=2,
            )
        )
    else:
        if not findings:
            print(f"secret_guard: CLEAN ({len(targets)} target(s) scanned, 0 credential or PII leaks).")
        else:
            print(
                f"secret_guard: BLOCKED — {len(findings)} potential leak(s) detected (values suppressed):",
                file=sys.stderr,
            )
            for f in findings:
                print(f"  [{f.rule}] {f.path}:{f.line} — {f.description}", file=sys.stderr)
    return 0 if not findings else 5


if __name__ == "__main__":
    raise SystemExit(main())
