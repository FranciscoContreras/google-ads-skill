#!/usr/bin/env python3
# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///
"""secret_guard.py — Pre-flight and pre-publish credential & PII scanner.

Blocks accidental exposure of OAuth client secrets, refresh tokens, legacy
developer tokens, GCP keys, service-account PEM blocks, live 10-digit customer IDs,
and non-placeholder email addresses across repositories, prompts, and logs.
Paths that cannot be read or listed are reported separately, never as clean.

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
from dataclasses import asdict, dataclass, field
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
CUSTOMER_RESOURCE_RE = re.compile(r"\bcustomers/(\d{10})\b")
PLACEHOLDER_RESOURCE_IDS = {"0000000000", "1234567890"}

_RULE_PATTERNS = {name: pattern for name, pattern, _ in SECRET_RULES}
_PEM_BLOCK_RE = re.compile(
    r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----.*?(?:-----END (?:RSA |EC |OPENSSH )?PRIVATE KEY-----|\Z)",
    re.DOTALL,
)
_DEVELOPER_TOKEN_SCRUB_RE = re.compile(
    r"(?i)^(\s*developer_token\s*[:=]\s*)['\"]?[A-Za-z0-9_-]{22}['\"]?(\s*(?:#.*)?)$"
)
_BOM = "\ufeff"


@dataclass(frozen=True)
class Finding:
    path: str
    line: int
    rule: str
    description: str


@dataclass(frozen=True)
class Unreadable:
    path: str
    reason: str


@dataclass(frozen=True)
class Skipped:
    path: str
    reason: str


@dataclass(frozen=True)
class ScanReport:
    findings: list[Finding]
    unreadable: list[Unreadable]
    skipped: list[Skipped] = field(default_factory=list)


def _is_placeholder_line(line: str) -> bool:
    upper = line.upper()
    return any(marker.upper() in upper for marker in PLACEHOLDER_MARKERS)


def _split_lines(text: str) -> list[tuple[str, str]]:
    lines: list[tuple[str, str]] = []
    for piece in text.splitlines(keepends=True):
        body = piece.splitlines()[0]
        lines.append((body, piece[len(body) :]))
    return lines


def scan_text(text: str, source_label: str = "<memory>", strict_cids: bool = True) -> list[Finding]:
    """Scan text and return findings WITHOUT echoing secret values."""
    findings: list[Finding] = []
    text = text.removeprefix(_BOM)
    for lineno, (raw_line, _) in enumerate(_split_lines(text), start=1):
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

            for resource_match in CUSTOMER_RESOURCE_RE.finditer(raw_line):
                if resource_match.group(1) not in PLACEHOLDER_RESOURCE_IDS:
                    findings.append(
                        Finding(
                            source_label,
                            lineno,
                            "live_customer_resource_name",
                            "customers/<10 digits> resource name resembles a real Google Ads account "
                            "(use customers/1234567890 in docs)",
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


def _walk(root: Path, skipped: list[Skipped], unreadable: list[Unreadable]) -> Iterable[Path]:
    if not root.exists():
        unreadable.append(Unreadable(str(root), "missing"))
        return
    if root.is_file():
        yield root
        return

    def on_error(error: OSError) -> None:
        unreadable.append(Unreadable(str(error.filename or root), "unlistable_dir"))

    for dirpath, dirnames, filenames in os.walk(root, onerror=on_error):
        kept: list[str] = []
        for dname in sorted(dirnames):
            full = Path(dirpath) / dname
            if dname in SKIP_DIRS:
                if dname != ".git":
                    skipped.append(Skipped(str(full), "skipped_dir"))
            elif full.is_symlink():
                skipped.append(Skipped(str(full), "symlink"))
            else:
                kept.append(dname)
        dirnames[:] = kept
        for fname in sorted(filenames):
            path = Path(dirpath) / fname
            if path.is_symlink():
                skipped.append(Skipped(str(path), "symlink"))
                continue
            yield path


def iter_files(root: Path) -> Iterable[Path]:
    return _walk(root, [], [])


def _decode(data: bytes) -> str:
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        try:
            return data.decode("utf-16")
        except UnicodeDecodeError:
            return data.decode("utf-8", errors="replace")
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("utf-8", errors="replace")


def _scan_bytes(data: bytes, label: str, strict_cids: bool) -> list[Finding]:
    texts = [_decode(data)]
    if b"\x00" in data:
        texts += [data.decode(enc, errors="replace") for enc in ("utf-16-le", "utf-16-be", "utf-32-le", "utf-32-be")]
    findings: list[Finding] = []
    for text in texts:
        for finding in scan_text(text, label, strict_cids=strict_cids):
            if finding not in findings:
                findings.append(finding)
    return findings


def scan_paths(paths: Iterable[Path], strict_cids: bool = True) -> list[Finding]:
    return scan_paths_report(paths, strict_cids=strict_cids).findings


def scan_paths_report(paths: Iterable[Path], strict_cids: bool = True) -> ScanReport:
    all_findings: list[Finding] = []
    unreadable: list[Unreadable] = []
    skipped: list[Skipped] = []
    self_path = Path(__file__).resolve()
    for target in paths:
        for file_path in _walk(target, skipped, unreadable):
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
                data = file_path.read_bytes()
            except OSError:
                unreadable.append(Unreadable(str(file_path), "os_error"))
                continue
            if file_path.resolve() == self_path:
                continue
            all_findings.extend(_scan_bytes(data, str(file_path), strict_cids))
    return ScanReport(all_findings, unreadable, skipped)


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
    bom = _BOM if text.startswith(_BOM) else ""
    body = _PEM_BLOCK_RE.sub("[REDACTED PRIVATE KEY]", text.removeprefix(_BOM))
    return bom + "".join(_scrub_line(line) + sep for line, sep in _split_lines(body))


def _scrub_line(line: str) -> str:
    out = _RULE_PATTERNS["google_oauth_client_secret"].sub("GOCSPX-REDACTED", line)
    out = _RULE_PATTERNS["google_oauth_refresh_token"].sub("1//REDACTED", out)
    out = _RULE_PATTERNS["google_oauth_access_token"].sub("ya29.REDACTED", out)
    out = _RULE_PATTERNS["google_oauth_client_id"].sub("REDACTED.apps.googleusercontent.com", out)
    out = _RULE_PATTERNS["gcp_api_key"].sub("AIza-REDACTED", out)
    out = _RULE_PATTERNS["generic_vendor_secret"].sub("REDACTED-SECRET", out)
    out = _DEVELOPER_TOKEN_SCRUB_RE.sub(r"\1REDACTED\2", out)
    out = _RULE_PATTERNS["ssh_root_host"].sub("root@example.com", out)
    out = DASHED_CID_RE.sub("000-000-0000", out)
    out = re.sub(r"\bcustomers/\d{10}\b", "customers/0000000000", out)
    out = EMAIL_RE.sub(lambda m: m.group(0) if m.group(0) == "root@example.com" else "redacted@example.com", out)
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
    report = scan_paths_report(targets, strict_cids=not args.allow_cids)
    findings = report.findings
    unreadable = report.unreadable
    skipped = report.skipped

    if args.json:
        print(
            json.dumps(
                {
                    "clean": not findings and not unreadable,
                    "count": len(findings),
                    "findings": [asdict(f) for f in findings],
                    "unreadable": [asdict(u) for u in unreadable],
                    "unreadable_count": len(unreadable),
                    "skipped": [asdict(s) for s in skipped],
                    "skipped_count": len(skipped),
                },
                indent=2,
            )
        )
        return 0 if not findings and not unreadable else 5

    if findings:
        print(
            f"secret_guard: BLOCKED — {len(findings)} potential leak(s) detected (values suppressed):",
            file=sys.stderr,
        )
        for f in findings:
            print(f"  [{f.rule}] {f.path}:{f.line} — {f.description}", file=sys.stderr)
        if unreadable:
            print(f"secret_guard: {len(unreadable)} path(s) could not be read and were not scanned:", file=sys.stderr)
            for u in unreadable:
                print(f"  {u.path} ({u.reason})", file=sys.stderr)
    elif unreadable:
        print(
            f"secret_guard: INCOMPLETE — {len(unreadable)} path(s) could not be read, "
            "so the scan cannot vouch for them:",
            file=sys.stderr,
        )
        for u in unreadable:
            print(f"  {u.path} ({u.reason})", file=sys.stderr)
    else:
        print(f"secret_guard: CLEAN ({len(targets)} target(s) scanned, 0 credential or PII leaks).")
    if skipped:
        print(f"secret_guard: {len(skipped)} path(s) skipped:", file=sys.stderr)
        for s in skipped:
            print(f"  {s.path} ({s.reason})", file=sys.stderr)
    return 0 if not findings and not unreadable else 5


if __name__ == "__main__":
    raise SystemExit(main())
