#!/usr/bin/env python3
# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///
"""write_guard.py — shared safety helpers for commands that change an account or send conversions (stdlib only).

A successful dry run records a single-use approval; a live run claims it atomically, so a plan applies once and
only after it was reviewed. Also holds private-file helpers, the audit-outcome vocabulary, payload checksums,
a strict JSON loader, a money parser and strict customer-id and conversion-action-id parsers.
"""

from __future__ import annotations

import decimal
import hashlib
import json
import math
import os
import re
import secrets
import stat
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, TextIO

if sys.version_info < (3, 11):  # noqa: UP036
    sys.exit(f"google-ads-skill needs Python 3.11+ (found {sys.version_info[0]}.{sys.version_info[1]}).")

EXIT_OK = 0
EXIT_REFUSED = 2
EXIT_PARTIAL = 6
EXIT_UNKNOWN = 7

AUDIT_OUTCOMES: frozenset[str] = frozenset(
    {
        "validated",
        "send_started",
        "applied",
        "accepted",
        "partial_failure",
        "unknown",
        "error",
        "refused_no_confirm",
        "refused_checksum_mismatch",
        "refused_no_validation",
        "refused_stale_validation",
        "refused_replay",
        "refused_context_mismatch",
        "refused_enabled_campaign",
        "refused_invalid_operation",
        "refused_audit_unavailable",
    }
)

APPROVAL_MAX_AGE = 86400
APPROVAL_FUTURE_SKEW = 300
APPROVAL_PRUNE_AGE = 7 * 86400

EVENT_SOURCES = ("WEB", "APP", "IN_STORE", "PHONE", "MESSAGE", "OTHER")

M_NO_CONFIRM = (
    "Live write refused: --confirm is missing. Run the dry run again, review the plan, "
    "then pass the checksum it prints to --confirm."
)
M_MISMATCH = (
    "Live write refused: --confirm does not match this plan. The input, the options or the accounts changed "
    "since the dry run you reviewed. Run the dry run again, review the new plan, then confirm with the "
    "checksum it prints."
)
M_NO_VALIDATION = (
    "Live write refused: no successful dry run of this exact plan is recorded on this machine. Run the dry run, "
    "review the plan, then confirm with the checksum it prints."
)
M_REPLAY = (
    "Live write refused: the dry run for this plan was already used by an earlier live run, and each dry run "
    "allows one. Check the account before anything else; if the change is still needed, run the dry run again "
    "and review it."
)
M_STALE = (
    "Live write refused: the dry run for this plan is more than 24 hours old. "
    "Run the dry run again and review the plan."
)
M_CONTEXT = (
    "Live write refused: the dry run for this plan was recorded with a different credential, login or linked "
    "account, API version or destination. Run the dry run again with the settings you mean to use and review "
    "the plan."
)
M_BUSY = (
    "Live write refused: the dry run record for this plan is in use by another process. Check the account "
    "before anything else; if the change is still needed, run the dry run again."
)
M_UNSAFE_DIR = (
    "Live write refused: the approval directory {dir} is not private to this user (it must be owned by you and "
    "have no group or world access). Fix it with: chmod 700 {dir}, then run the dry run again."
)
M_AUDIT = (
    "Live write refused: the audit log could not be written ({error}). Nothing was sent. Fix the audit log "
    "location or its permissions, then run the dry run again."
)

_CHECKSUM_RE = re.compile(r"[0-9a-f]{64}\Z")
_CUSTOMER_ID_RE = re.compile(r"(?:[0-9]{10}|[0-9]{3}-[0-9]{3}-[0-9]{4})\Z")
_ACTION_ID_RE = re.compile(r"[1-9][0-9]*\Z")
_CURRENCY_RE = re.compile(r"[A-Za-z]{3}\Z")
_POSIX = os.name != "nt"


class PrivateFileError(OSError):
    pass


class ApprovalRefused(Exception):
    def __init__(self, outcome: str, message: str) -> None:
        super().__init__(message)
        self.outcome = outcome
        self.message = message


class StrictJsonError(ValueError):
    pass


class MoneyError(ValueError):
    def __init__(self, field: str, message: str) -> None:
        super().__init__(message)
        self.field = field
        self.message = message


def state_dir() -> Path:
    base = os.environ.get("XDG_STATE_HOME", "")
    if base.strip():
        return Path(base) / "google-ads-skill"
    return Path.home() / ".local" / "state" / "google-ads-skill"


def approvals_dir() -> Path:
    return state_dir() / "approvals"


def ensure_private_dir(path: Path) -> None:
    for component in (*reversed(path.parents), path):
        if component.exists():
            continue
        try:
            os.mkdir(component, 0o700)
        except FileExistsError:
            continue
        os.chmod(component, 0o700)


def write_private_bytes(path: Path, data: bytes) -> None:
    ensure_private_dir(path.parent)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        try:
            view = memoryview(data)
            while view:
                written = os.write(fd, view)
                view = view[written:]
            os.fsync(fd)
        finally:
            os.close(fd)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def write_private_json(path: Path, obj: Any) -> None:
    write_private_bytes(path, (json.dumps(obj, indent=2) + "\n").encode("utf-8"))


def open_private_append(path: Path) -> TextIO:
    ensure_private_dir(path.parent)
    flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags, 0o600)
    try:
        if _POSIX:
            st = os.fstat(fd)
            if st.st_uid != os.getuid():
                raise PrivateFileError(f"{path} is owned by another user; refusing to write to it.")
            if st.st_mode & 0o077:
                try:
                    os.fchmod(fd, 0o600)
                except OSError as exc:
                    raise PrivateFileError(
                        f"{path} is readable by other users and its mode could not be changed: {exc}"
                    ) from exc
                print(
                    f"[google-ads-skill] {path} was readable by other users; its mode is now 0600.",
                    file=sys.stderr,
                )
        return os.fdopen(fd, "a", encoding="utf-8")
    except BaseException:
        try:
            os.close(fd)
        except OSError:
            pass
        raise


def canonical_json(obj: Any) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")


def payload_checksum(kind: str, payload: Any) -> str:
    return hashlib.sha256(canonical_json({"schema": 1, "kind": kind, "payload": payload})).hexdigest()


def context_digest(context: dict[str, Any]) -> str:
    return hashlib.sha256(canonical_json({"schema": 1, "context": context})).hexdigest()


def _dir_unsafe(directory: Path) -> bool:
    if not _POSIX:
        return False
    try:
        st = os.lstat(directory)
    except FileNotFoundError:
        return False
    return not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid() or bool(st.st_mode & 0o077)


def _record_name(checksum: str, digest: str) -> str:
    return f"{checksum}.{digest[:16]}.json"


def _prune(directory: Path, now: float) -> None:
    try:
        entries = list(directory.iterdir())
    except OSError:
        return
    for entry in entries:
        try:
            st = os.lstat(entry)
            if stat.S_ISREG(st.st_mode) and now - st.st_mtime > APPROVAL_PRUNE_AGE:
                os.unlink(entry)
        except OSError:
            continue


def record_validation(
    checksum: str,
    kind: str,
    context: dict[str, Any],
    customer_id: str,
    *,
    now: float | None = None,
) -> Path:
    if not _CHECKSUM_RE.match(checksum):
        raise ValueError("checksum must be 64 lowercase hex characters")
    directory = approvals_dir()
    if _dir_unsafe(directory):
        raise PrivateFileError(M_UNSAFE_DIR.format(dir=directory))
    stamp = time.time() if now is None else now
    digest = context_digest(context)
    record = {
        "schema": 1,
        "kind": kind,
        "checksum": checksum,
        "context_digest": digest,
        "created_at": float(stamp),
        "customer_id": customer_id,
    }
    path = directory / _record_name(checksum, digest)
    write_private_json(path, record)
    _prune(directory, time.time())
    return path


def _any_match(directory: Path, pattern: str) -> bool:
    try:
        return any(directory.glob(pattern))
    except OSError:
        return False


def claim_validation(
    checksum: str,
    kind: str,
    context: dict[str, Any],
    *,
    now: float | None = None,
) -> dict[str, Any]:
    if not _CHECKSUM_RE.match(checksum):
        raise ApprovalRefused("refused_no_validation", M_NO_VALIDATION)
    directory = approvals_dir()
    unsafe = ApprovalRefused("refused_no_validation", M_UNSAFE_DIR.format(dir=directory))
    if _dir_unsafe(directory):
        raise unsafe
    digest = context_digest(context)
    src = directory / _record_name(checksum, digest)
    dst = directory / f"{checksum}.{digest[:16]}.{secrets.token_hex(8)}.consumed"
    try:
        os.rename(src, dst)
    except FileNotFoundError:
        if _any_match(directory, f"{checksum}.*.json"):
            raise ApprovalRefused("refused_context_mismatch", M_CONTEXT) from None
        if _any_match(directory, f"{checksum}.*.consumed"):
            raise ApprovalRefused("refused_replay", M_REPLAY) from None
        raise ApprovalRefused("refused_no_validation", M_NO_VALIDATION) from None
    except OSError:
        raise ApprovalRefused("refused_replay", M_BUSY) from None
    try:
        st = os.lstat(dst)
    except OSError:
        raise unsafe from None
    if not stat.S_ISREG(st.st_mode) or (_POSIX and (st.st_uid != os.getuid() or st.st_mode & 0o077)):
        raise unsafe
    mismatch = ApprovalRefused("refused_context_mismatch", M_CONTEXT)
    try:
        record = json.loads(dst.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise mismatch from None
    if (
        not isinstance(record, dict)
        or record.get("schema") != 1
        or record.get("checksum") != checksum
        or record.get("kind") != kind
        or record.get("context_digest") != digest
    ):
        raise mismatch
    stale = ApprovalRefused("refused_stale_validation", M_STALE)
    created = record.get("created_at")
    if isinstance(created, bool) or not isinstance(created, (int, float)) or not math.isfinite(created):
        raise stale
    age = (time.time() if now is None else now) - created
    if age > APPROVAL_MAX_AGE or age < -APPROVAL_FUTURE_SKEW:
        raise stale
    return record


def confirm_matches(confirm: str | None, checksum: str) -> str | None:
    if confirm is None or not isinstance(confirm, str) or not confirm.strip():
        return "refused_no_confirm"
    given = confirm.strip().lower().encode("utf-8")
    if secrets.compare_digest(given, checksum.encode("utf-8")):
        return None
    return "refused_checksum_mismatch"


def loads_strict(text: str) -> Any:
    def reject_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in pairs:
            if key in result:
                raise StrictJsonError(f"duplicate key {key!r}")
            result[key] = value
        return result

    def reject_constant(token: str) -> Any:
        raise StrictJsonError(f"{token} is not allowed")

    try:
        return json.loads(text, object_pairs_hook=reject_duplicates, parse_constant=reject_constant)
    except json.JSONDecodeError as exc:
        raise StrictJsonError(f"invalid JSON at line {exc.lineno}, column {exc.colno}: {exc.msg}") from exc


def _absent(value: Any) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


def parse_money(value: Any, currency: Any) -> tuple[float | None, str | None]:
    no_value = _absent(value)
    no_currency = _absent(currency)
    if no_value and no_currency:
        return None, None
    if no_currency:
        raise MoneyError(
            "currency",
            "currency is required when a conversion value is given (three-letter ISO 4217 code such as EUR).",
        )
    if no_value:
        raise MoneyError("value", "a conversion value is required when a currency is given; give both or neither.")
    not_number = MoneyError("value", f"conversion value {value!r} is not a number.")
    if isinstance(value, bool):
        raise MoneyError("value", "conversion value must be a number, not true or false.")
    if isinstance(value, (int, float)):
        number = value
    elif isinstance(value, str):
        text = value.strip()
        if not text.isascii() or "_" in text:
            raise not_number
        try:
            number = decimal.Decimal(text)
        except (decimal.InvalidOperation, ValueError):
            raise not_number from None
    else:
        raise not_number
    try:
        amount = float(number)
    except OverflowError:
        amount = math.inf
    if not math.isfinite(amount):
        raise MoneyError("value", "conversion value must be a finite number.")
    if amount < 0:
        raise MoneyError("value", "conversion value cannot be negative.")
    if not isinstance(currency, str) or not _CURRENCY_RE.match(currency.strip()):
        raise MoneyError(
            "currency",
            f"currency {currency!r} is not a three-letter code. "
            "This is a syntax check only; Google validates the code itself.",
        )
    return amount + 0.0, currency.strip().upper()


def normalize_customer_id(value: Any) -> str:
    if isinstance(value, str):
        text = value.strip()
        if _CUSTOMER_ID_RE.match(text):
            return text.replace("-", "")
    raise ValueError("not a Google Ads customer id: use ten digits, with or without dashes as 123-456-7890.")


def normalize_conversion_action_id(value: Any) -> str:
    if isinstance(value, str):
        text = value.strip()
        if _ACTION_ID_RE.match(text):
            return text
    raise ValueError("not a conversion action id: use the numeric id, not the resource name.")
