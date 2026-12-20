#!/usr/bin/env python3
# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///
"""conversions.py — offline conversion uploads through the Google Data Manager API (stdlib only).

Google directs new offline-conversion and enhanced-conversions-for-leads integrations to the Data Manager API
(https://developers.google.com/data-manager/api/devguides/events/google-ads/offline/send-events). Field names and
enums below come from the discovery document at https://datamanager.googleapis.com/$discovery/rest?version=v1.

Subcommands:
  lint    --input F   offline checks only
  build   --input F   print the request bodies, no network
  upload  --input F   dry run: every chunk is checked with validateOnly=true and the approval is recorded;
                      add --send --confirm <checksum> to send exactly that payload once, within 24 hours
  status  --request-id ID | --last   request status and diagnostics, mapped back to input rows

Raw identifiers are normalised and SHA-256 hashed (gads.py helpers) before they leave the machine.
Exit codes: 0 ok, 2 local validation or refusal, 3 API rejected, 4 quota, 5 auth, 6 partial failure, 7 outcome unknown.
"""

from __future__ import annotations

import argparse
import contextvars
import csv
import http.client
import io
import json
import os
import random
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

if sys.version_info < (3, 11):  # noqa: UP036
    sys.exit(f"google-ads-skill needs Python 3.11+ (found {sys.version_info[0]}.{sys.version_info[1]}).")

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))
import gads  # noqa: E402
import write_guard  # noqa: E402

DM_VERSION = "v1"
API_BASE = f"https://datamanager.googleapis.com/{DM_VERSION}"
INGEST_URL = f"{API_BASE}/events:ingest"
DM_SCOPE = "https://www.googleapis.com/auth/datamanager"
CHUNK_SIZE = 2000  # documented limit: https://developers.google.com/data-manager/api/limits
MAX_ATTEMPTS = 5
GCLID_WARN_DAYS = 85  # Google keeps GCLIDs about 90 days; verify at upload time
IDENTIFIER_ONLY_WARN_DAYS = 60  # Help Center states about 63 days for identifier-only (enhanced conversions for leads)
RESCOPE_MESSAGE = "Missing the Data Manager scope: rerun `gads.py auth` (it now requests the Data Manager scope)."
UPLOAD_KIND = "dm-upload"
AUDIT_COMMAND = "conversions-upload"
CONSENT_URL = "https://developers.google.com/data-manager/api/reference/rest/v1/Consent"
ADJUSTMENTS_URL = "https://developers.google.com/data-manager/api/devguides/events/google-ads/conversion-adjustments"

EXIT_OK, EXIT_VALIDATION, EXIT_API, EXIT_QUOTA, EXIT_AUTH = 0, 2, 3, 4, 5
EXIT_PARTIAL, EXIT_UNKNOWN = write_guard.EXIT_PARTIAL, write_guard.EXIT_UNKNOWN

LIVE_SEND_REFUSAL = "refused: a live send must go through the guarded upload path."
_LIVE_SEND = contextvars.ContextVar("conversions_live_send", default=False)

CLICK_ID_FIELDS = ("gclid", "wbraid", "gbraid")  # precedence: GCLID, then WBRAID, then GBRAID
CONSENT_VALUES = {"GRANTED": "CONSENT_GRANTED", "DENIED": "CONSENT_DENIED", "UNSPECIFIED": "CONSENT_STATUS_UNSPECIFIED"}
CONSENT_BUCKETS = {
    "CONSENT_GRANTED": "granted",
    "CONSENT_DENIED": "denied",
    "CONSENT_STATUS_UNSPECIFIED": "unspecified",
}


class ExitError(Exception):
    def __init__(self, code: int, message: str, detail: Any = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.detail = detail


class InputError(Exception):
    def __init__(self, errors: list[dict[str, Any]]):
        super().__init__(f"{len(errors)} structural error(s) in the input file")
        self.errors = errors


class DmHttpError(Exception):
    def __init__(self, status: int, payload: Any, retry_after: float | None = None):
        super().__init__(f"HTTP {status}")
        self.status = status
        self.payload = payload
        self.retry_after = retry_after


class DmNetworkError(Exception):
    """Timeout or connection failure: the server may or may not have processed the request."""


# ---------------------------------------------------------------- input


def _normalise_key(key: Any) -> str:
    return str(key).strip().lower()


def _load_csv(text: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    errors: list[dict[str, Any]] = []
    rows: list[dict[str, Any]] = []
    try:
        table = [cells for cells in csv.reader(io.StringIO(text, newline="")) if cells]
    except csv.Error as exc:
        return [], [{"row": None, "field": "", "message": f"the CSV could not be parsed: {exc}"}]
    if not table:
        return [], []
    headers = [cell.strip().lower() for cell in table[0]]
    seen: set[str] = set()
    for name in headers:
        if not name:
            errors.append({"row": 1, "field": "", "message": "empty column name"})
        elif name in seen:
            errors.append(
                {"row": 1, "field": name, "message": f"duplicate column {name!r} after trimming and lower-casing"}
            )
        seen.add(name)
    if errors:
        return [], errors
    for number, cells in enumerate(table[1:], 1):
        if len(cells) > len(headers):
            errors.append(
                {"row": number, "field": "", "message": f"row has {len(cells)} cells but the header has {len(headers)}"}
            )
            continue
        padded = [*cells, *([""] * (len(headers) - len(cells)))]
        rows.append({name: value.strip() for name, value in zip(headers, padded, strict=True)})
    return rows, errors


def _json_row(value: Any, number: int | None, errors: list[dict[str, Any]]) -> dict[str, Any] | None:
    if not isinstance(value, dict):
        errors.append({"row": number, "field": "", "message": "each row must be a JSON object"})
        return None
    row: dict[str, Any] = {}
    for key, item in value.items():
        name = _normalise_key(key)
        if name in row:
            errors.append(
                {"row": number, "field": name, "message": f"key {name!r} appears twice after trimming and lower-casing"}
            )
            return None
        row[name] = item
    return row


def _load_json_array(text: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    errors: list[dict[str, Any]] = []
    try:
        data = write_guard.loads_strict(text)
    except write_guard.StrictJsonError as exc:
        return [], [{"row": None, "field": "", "message": str(exc)}]
    if not isinstance(data, list):
        return [], [{"row": None, "field": "", "message": "JSON input must be an array of objects or JSON Lines."}]
    rows = []
    for number, item in enumerate(data, 1):
        row = _json_row(item, number, errors)
        if row is not None:
            rows.append(row)
    return rows, errors


def _load_json_lines(text: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    errors: list[dict[str, Any]] = []
    rows = []
    number = 0
    for line in text.splitlines():
        if not line.strip():
            continue
        number += 1
        try:
            item = write_guard.loads_strict(line)
        except write_guard.StrictJsonError as exc:
            errors.append({"row": number, "field": "", "message": str(exc)})
            continue
        row = _json_row(item, number, errors)
        if row is not None:
            rows.append(row)
    return rows, errors


def load_rows(path: Path) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    text = path.read_text(encoding="utf-8-sig")
    stripped = text.lstrip()
    if path.suffix.lower() == ".csv" or (stripped and not stripped.startswith(("{", "["))):
        return _load_csv(text)
    if stripped.startswith("["):
        return _load_json_array(text)
    return _load_json_lines(text)


def _text(row: dict[str, Any], key: str) -> str:
    value = row.get(key)
    return "" if value is None else str(value).strip()


def _user_text(row: dict[str, Any], key: str, *, allow_int: bool = False) -> tuple[str, str | None]:
    value = row.get(key)
    if value is None:
        return "", None
    if isinstance(value, str):
        return value.strip(), None
    if allow_int and isinstance(value, int) and not isinstance(value, bool):
        return str(value), None
    return "", type(value).__name__


def _identifier(row: dict[str, Any], key: str) -> tuple[str, str | None]:
    value = row.get(key)
    if value is None:
        return "", None
    if isinstance(value, str):
        return value.strip(), None
    if isinstance(value, int) and not isinstance(value, bool):
        return str(value), None
    return "", type(value).__name__


def parse_event_time(value: str) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(value.strip())
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed.astimezone(UTC)


def _consent(value: str) -> str | None:
    """Return GRANTED/DENIED/UNSPECIFIED, or None when the value is not recognised."""
    v = value.strip().upper().removeprefix("CONSENT_")
    if v == "STATUS_UNSPECIFIED":
        v = "UNSPECIFIED"
    return v if v in CONSENT_VALUES else None


# ---------------------------------------------------------------- lint and event building


def _phone_reason(phone: str, country_code: str | None) -> str:
    if phone.startswith("+"):
        if country_code:
            return f"it does not fit the rules for country code {country_code}"
        return "it is not a valid international number"
    if not country_code:
        return "no country code is set and it has no leading +"
    return f"it does not fit the rules for country code {country_code}"


def prepare_rows(
    rows: list[dict[str, Any]],
    now: datetime | None = None,
    default_consent: str | None = None,
    *,
    country_code: str | None = None,
    event_source: str = "WEB",
) -> dict[str, Any]:
    """Validate rows and build Data Manager events. Pure function, no network.

    Returns {"events": [(row_number, event)], "errors": [...], "warnings": [...], "dropped": [...], "consent": {...}}.
    Row numbers are 1-based positions of data rows in the input file.
    """
    now = now or datetime.now(UTC)
    errors: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    dropped: list[dict[str, Any]] = []
    events: list[tuple[int, dict[str, Any]]] = []
    seen_tx: dict[str, int] = {}
    unspecified_rows: list[int] = []
    consent_counts = {"granted": 0, "denied": 0, "unspecified": 0}

    def err(n: int, field: str, msg: str) -> None:
        errors.append({"row": n, "field": field, "message": msg})

    def warn(n: int, field: str, msg: str) -> None:
        warnings.append({"row": n, "field": field, "message": msg})

    def user_field(n: int, row: dict[str, Any], key: str, *, allow_int: bool = False) -> str:
        text, found = _user_text(row, key, allow_int=allow_int)
        if found:
            warn(n, key, f"{key} must be text; found {found}.")
        return text

    for n, row in enumerate(rows, 1):
        row_errors_before = len(errors)

        raw_time = _text(row, "event_time")
        event_time = parse_event_time(raw_time) if raw_time else None
        if not raw_time:
            err(n, "event_time", "event_time is required (RFC 3339, for example 2026-11-20T14:30:00-08:00).")
        elif event_time is None:
            err(n, "event_time", f"event_time {raw_time!r} is not RFC 3339 with a UTC offset.")
        elif event_time > now:
            err(n, "event_time", "event_time is in the future.")

        tx, tx_type = _identifier(row, "transaction_id")
        if tx_type:
            err(n, "transaction_id", f"transaction_id must be text; found {tx_type}.")
        elif not tx:
            err(n, "transaction_id", "transaction_id is required by this tool.")
        elif tx in seen_tx:
            err(n, "transaction_id", f"duplicate transaction_id {tx!r} (first seen on row {seen_tx[tx]}).")
        else:
            seen_tx[tx] = n

        click_ids: dict[str, str] = {}
        click_type_error = False
        for k in CLICK_ID_FIELDS:
            click_text, click_type = _identifier(row, k)
            if click_type:
                err(n, k, f"{k} must be text; found {click_type}.")
                click_type_error = True
            elif click_text:
                click_ids[k] = click_text
        chosen_click = next(({k: click_ids[k]} for k in CLICK_ID_FIELDS if k in click_ids), {})
        if len(click_ids) > 1:
            warn(
                n,
                "click_id",
                f"several click ids present; only {next(iter(chosen_click))} is sent (GCLID, WBRAID, GBRAID).",
            )

        identifiers: list[dict[str, Any]] = []
        email_raw = user_field(n, row, "email")
        if email_raw:
            norm = gads.normalize_email_for_ec(email_raw)
            if norm:
                identifiers.append({"emailAddress": gads.sha256_norm(norm)})
            else:
                warn(n, "email", "email could not be normalised and was skipped.")
        phone_raw = user_field(n, row, "phone", allow_int=True)
        if phone_raw:
            norm = gads.normalize_phone_e164(phone_raw, country_code)
            if norm:
                identifiers.append({"phoneNumber": gads.sha256_norm(norm)})
            else:
                warn(
                    n,
                    "phone",
                    f"phone was skipped: {_phone_reason(phone_raw, country_code)}. "
                    "Write it with + and the country code (for example +44 20 7946 0958), "
                    "or set --country-code or GOOGLE_ADS_PHONE_COUNTRY_CODE.",
                )
        first, last = user_field(n, row, "first_name"), user_field(n, row, "last_name")
        postal, country = user_field(n, row, "postal_code", allow_int=True), user_field(n, row, "country")
        if any((first, last, postal, country)):
            if all((first, last, postal, country)):
                identifiers.append(
                    {
                        "address": {
                            "givenName": gads.sha256_norm(first.lower()),
                            "familyName": gads.sha256_norm(last.lower()),
                            "regionCode": country.upper(),  # not hashed
                            "postalCode": postal,  # not hashed
                        }
                    }
                )
            else:
                warn(n, "address", "an address needs first_name, last_name, postal_code and country; skipped.")

        if not chosen_click and not identifiers and not click_type_error:
            err(
                n,
                "identifier",
                "no identifier: provide gclid, gbraid, wbraid, or a usable email, phone or full address.",
            )

        value: float | None = None
        currency: str | None = None
        try:
            value, currency = write_guard.parse_money(row.get("conversion_value"), row.get("currency"))
        except write_guard.MoneyError as exc:
            err(n, "conversion_value" if exc.field == "value" else exc.field, exc.message)

        chosen_source = event_source
        raw_source = _text(row, "event_source").upper()
        if raw_source:
            if raw_source in write_guard.EVENT_SOURCES:
                chosen_source = raw_source
            else:
                err(
                    n,
                    "event_source",
                    f"event_source {raw_source!r} is not one of {', '.join(write_guard.EVENT_SOURCES)}.",
                )

        consent: dict[str, str] = {}
        consent_invalid = False
        for column, api_key in (
            ("consent_ad_user_data", "adUserData"),
            ("consent_ad_personalization", "adPersonalization"),
        ):
            raw = _text(row, column)
            if not raw:
                continue
            parsed = _consent(raw)
            if parsed is None:
                err(n, column, f"{column} must be GRANTED, DENIED or UNSPECIFIED.")
                consent_invalid = True
            else:
                consent[api_key] = CONSENT_VALUES[parsed]
        if "adUserData" in consent:
            effective = consent["adUserData"]
        elif default_consent:
            effective = CONSENT_VALUES[default_consent]
        else:
            effective = CONSENT_VALUES["UNSPECIFIED"]
        if not consent_invalid:
            consent_counts[CONSENT_BUCKETS[effective]] += 1
            if effective == CONSENT_VALUES["UNSPECIFIED"]:
                unspecified_rows.append(n)

        if event_time is not None and event_time <= now:
            age = (now - event_time).days
            if chosen_click.get("gclid") and age > GCLID_WARN_DAYS:
                warn(
                    n,
                    "event_time",
                    f"GCLID row is {age} days old; GCLIDs are kept about 90 days, so this may not import.",
                )
            elif not chosen_click and age > IDENTIFIER_ONLY_WARN_DAYS:
                warn(n, "event_time", f"identifier-only row is {age} days old; these import for about 63 days.")

        if effective == CONSENT_VALUES["DENIED"]:
            dropped.append({"row": n, "reason": "ad_user_data consent is DENIED; not sent"})
            continue
        if len(errors) > row_errors_before or event_time is None:
            continue

        event: dict[str, Any] = {
            "destinationReferences": ["d1"],
            "eventTimestamp": event_time.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "transactionId": tx,
            "eventSource": chosen_source,
        }
        if value is not None:
            event["conversionValue"] = value
            event["currency"] = currency
        if chosen_click:
            event["adIdentifiers"] = chosen_click
        if identifiers:
            event["userData"] = {"userIdentifiers": identifiers}
        if consent:
            event["consent"] = consent
        events.append((n, event))

    if unspecified_rows:
        warnings.append(
            {
                "row": None,
                "field": "consent",
                "message": (
                    f"{len(unspecified_rows)} row(s) have no ad_user_data consent. Google may not use them for ads; "
                    f"see {CONSENT_URL}. Add consent_ad_user_data, or pass --default-consent."
                ),
                "rows": unspecified_rows[:50],
            }
        )
    return {
        "events": events,
        "errors": errors,
        "warnings": warnings,
        "dropped": dropped,
        "consent": {"ad_user_data": consent_counts, "dropped": len(dropped)},
    }


def build_requests(
    events: list[tuple[int, dict[str, Any]]],
    *,
    operating_account: str,
    login_account: str,
    conversion_action_id: str,
    validate_only: bool,
    default_consent: str | None = None,
) -> list[dict[str, Any]]:
    """Chunk events at 2,000 per request. Each request is paired with the input row numbers it carries."""
    destination = {
        "reference": "d1",
        "operatingAccount": {"accountType": "GOOGLE_ADS", "accountId": operating_account},
        "loginAccount": {"accountType": "GOOGLE_ADS", "accountId": login_account},
        "productDestinationId": conversion_action_id,
    }
    requests = []
    for start in range(0, len(events), CHUNK_SIZE):
        chunk = events[start : start + CHUNK_SIZE]
        body: dict[str, Any] = {
            "destinations": [destination],
            "encoding": "HEX",
            "validateOnly": validate_only,
            "events": [ev for _, ev in chunk],
        }
        if default_consent:
            body["consent"] = {
                "adUserData": CONSENT_VALUES[default_consent],
                "adPersonalization": CONSENT_VALUES[default_consent],
            }
        requests.append({"row_ids": [n for n, _ in chunk], "body": body})
    return requests


# ---------------------------------------------------------------- transport


def _extract_error(payload: Any) -> Any:
    if isinstance(payload, dict) and isinstance(payload.get("error"), dict):
        return payload["error"]
    return payload


def _send(method: str, url: str, token: str, body: dict[str, Any] | None, timeout: float = 60) -> dict[str, Any]:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8")
        decoded = json.loads(raw) if raw.strip() else {}
        if not isinstance(decoded, dict):
            raise DmNetworkError("the response body is not a JSON object")
        return decoded
    except urllib.error.HTTPError as exc:
        raw_err = exc.read().decode("utf-8", errors="replace")
        exc.close()
        try:
            payload = json.loads(raw_err)
        except json.JSONDecodeError:
            payload = {"error": {"message": raw_err[:500]}}
        retry_after = None
        try:
            retry_after = float(exc.headers.get("Retry-After", "")) if exc.headers else None
        except ValueError:
            retry_after = None
        raise DmHttpError(exc.code, payload, retry_after) from None
    except (json.JSONDecodeError, UnicodeDecodeError):
        raise DmNetworkError("the response body could not be decoded") from None
    except (OSError, ValueError, http.client.HTTPException) as exc:
        raise DmNetworkError(str(getattr(exc, "reason", exc))) from None


def _retry_delay(attempt: int, retry_after: float | None) -> float:
    if retry_after is not None and retry_after > 0:
        return retry_after + random.uniform(0.0, 1.0)
    base = min(32.0, 1.5 * (2 ** (attempt - 1)))
    return random.uniform(base * 0.5, base * 1.25)


def call_api(
    cfg: dict[str, str],
    method: str,
    url: str,
    body: dict[str, Any] | None,
    *,
    retry_server_errors: bool,
    retry_network: bool,
    send: bool = False,
) -> dict[str, Any]:
    """One logical call with token refresh and bounded retries. Never prints the token.

    A live send is attempted once: only a 429 (rejected before processing) and one token refresh repeat it.
    """
    if "%" in urllib.parse.urlparse(url).path:
        raise ExitError(EXIT_VALIDATION, LIVE_SEND_REFUSAL)
    if method != "GET" and not (isinstance(body, dict) and body.get("validateOnly") is True) and not _LIVE_SEND.get():
        raise ExitError(EXIT_VALIDATION, LIVE_SEND_REFUSAL)
    if send:
        retry_server_errors = retry_network = False
    refreshed = False
    token: str | None = None
    for attempt in range(1, MAX_ATTEMPTS + 1):
        try:
            if token is None:
                token = gads.mint_access_token(cfg)
        except gads.ConfigError as exc:
            raise ExitError(EXIT_AUTH, f"Authentication failed: {exc}") from None
        try:
            return _send(method, url, token, body)
        except DmHttpError as exc:
            if exc.status == 401 and not refreshed:
                refreshed = True
                try:
                    token = gads.mint_access_token(cfg, force=True)
                except gads.ConfigError as refresh_exc:
                    raise ExitError(EXIT_AUTH, f"Authentication failed: {refresh_exc}") from None
                continue
            retryable = exc.status == 429 or (retry_server_errors and exc.status >= 500)
            if retryable and attempt < MAX_ATTEMPTS:
                delay = _retry_delay(attempt, exc.retry_after)
                print(
                    f"[conversions] HTTP {exc.status}; retrying in {delay:.1f}s ({attempt}/{MAX_ATTEMPTS}).",
                    file=sys.stderr,
                )
                time.sleep(delay)
                continue
            raise
        except DmNetworkError:
            if retry_network and attempt < MAX_ATTEMPTS:
                time.sleep(random.uniform(1.0, 3.0) * attempt)
                continue
            raise
    raise ExitError(EXIT_API, "Exhausted retry attempts.")


def classify_http_error(exc: DmHttpError) -> ExitError:
    error = _extract_error(exc.payload)
    text = json.dumps(error)
    if exc.status in (401, 403):
        if "scope" in text.lower() or "SCOPE" in text:
            return ExitError(EXIT_AUTH, RESCOPE_MESSAGE, error)
        return ExitError(EXIT_AUTH, f"Authentication or permission failure (HTTP {exc.status}).", error)
    if exc.status == 429:
        return ExitError(
            EXIT_QUOTA, "Quota or rate limit hit (HTTP 429). For a daily quota, wait until midnight Pacific.", error
        )
    return ExitError(EXIT_API, f"Data Manager API returned HTTP {exc.status}.", error)


# ---------------------------------------------------------------- ledger


def default_ledger_path() -> Path:
    state = os.environ.get("XDG_STATE_HOME")
    base = Path(state) if state else Path.home() / ".local" / "state"
    return base / "google-ads-skill" / "conversions-ledger.jsonl"


def ledger_append(path: Path, record: dict[str, Any]) -> None:
    with write_guard.open_private_append(path) as fh:
        fh.write(json.dumps(record, sort_keys=True) + "\n")
        fh.flush()
        os.fsync(fh.fileno())


def ledger_read(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    return out


# ---------------------------------------------------------------- commands


def _emit(payload: dict[str, Any]) -> None:
    print(json.dumps(payload, indent=2))


def _account(flag: str, value: Any) -> str:
    try:
        return write_guard.normalize_customer_id(value)
    except ValueError as exc:
        raise ExitError(EXIT_VALIDATION, f"{flag}: {exc}") from None


def _require_accounts(args: argparse.Namespace) -> tuple[str, str, str]:
    operating = _account("--operating-account", args.operating_account)
    login = _account("--login-account", args.login_account) if str(args.login_account or "").strip() else operating
    try:
        action = write_guard.normalize_conversion_action_id(args.conversion_action_id)
    except ValueError as exc:
        raise ExitError(EXIT_VALIDATION, f"--conversion-action-id: {exc}") from None
    return operating, login, action


def _load_cfg(path: Path) -> dict[str, str]:
    try:
        return gads.load_config(path)
    except gads.ConfigError as exc:
        raise ExitError(EXIT_AUTH, str(exc)) from None


def _offline_config(args: argparse.Namespace) -> dict[str, str]:
    return _load_cfg(Path(args.config)) if args.config else {}


def _live_config(args: argparse.Namespace) -> dict[str, str]:
    return _load_cfg(Path(args.config) if args.config else gads.DEFAULT_CONFIG_PATH)


def _country_code(args: argparse.Namespace, cfg: dict[str, str]) -> str | None:
    try:
        code, _ = gads.resolve_locale("phone_country_code", args.country_code, cfg)
    except gads.ConfigError as exc:
        raise ExitError(EXIT_VALIDATION, str(exc)) from None
    return code


def _prepared(args: argparse.Namespace, country_code: str | None) -> tuple[dict[str, Any], int]:
    rows, structural = load_rows(Path(args.input))
    if structural:
        raise InputError(structural)
    result = prepare_rows(
        rows,
        default_consent=getattr(args, "default_consent", None),
        country_code=country_code,
        event_source=args.event_source,
    )
    return result, len(rows)


def _row_range(row_ids: list[int]) -> list[int]:
    return [row_ids[0], row_ids[-1]]


def _format_ranges(ranges: list[list[int]]) -> str:
    return ", ".join(str(a) if a == b else f"{a}-{b}" for a, b in ranges)


def cmd_lint(args: argparse.Namespace) -> int:
    country_code = _country_code(args, _offline_config(args))
    result, row_count = _prepared(args, country_code)
    ok = not result["errors"] and not result["dropped"]
    _emit(
        {
            "ok": ok,
            "rows_checked": row_count,
            "rows_ready": len(result["events"]),
            "errors": result["errors"],
            "warnings": result["warnings"],
            "dropped": result["dropped"],
            "consent": result["consent"],
        }
    )
    return EXIT_OK if ok else EXIT_VALIDATION


def cmd_build(args: argparse.Namespace) -> int:
    operating, login, action = _require_accounts(args)
    country_code = _country_code(args, _offline_config(args))
    result, _ = _prepared(args, country_code)
    if result["errors"]:
        _emit({"ok": False, "errors": result["errors"], "warnings": result["warnings"], "dropped": result["dropped"]})
        return EXIT_VALIDATION
    requests = build_requests(
        result["events"],
        operating_account=operating,
        login_account=login,
        conversion_action_id=action,
        validate_only=True,
        default_consent=args.default_consent,
    )
    _emit(
        {
            "ok": True,
            "note": "Bodies are shown with validateOnly true; a live send uses validateOnly false.",
            "warnings": result["warnings"],
            "dropped": result["dropped"],
            "consent": result["consent"],
            "requests": [r["body"] for r in requests],
        }
    )
    return EXIT_OK


@dataclass(frozen=True)
class _Plan:
    cfg: dict[str, str]
    operating: str
    action: str
    requests: list[dict[str, Any]]
    checksum: str
    context: dict[str, Any]
    ledger: Path
    report: dict[str, Any]
    basis: dict[str, Any]


def _plan_checksum(requests: list[dict[str, Any]], basis: dict[str, Any]) -> str:
    return write_guard.payload_checksum(
        UPLOAD_KIND,
        {"requests": [{**r["body"], "validateOnly": False} for r in requests], **basis},
    )


def make_plan(
    result: dict[str, Any],
    *,
    cfg: dict[str, str],
    operating: str,
    login: str,
    action: str,
    country_code: str | None,
    event_source: str,
    default_consent: str | None,
    ledger: Path,
) -> _Plan:
    report = {"dropped": result["dropped"], "warnings": result["warnings"], "consent": result["consent"]}
    requests = build_requests(
        result["events"],
        operating_account=operating,
        login_account=login,
        conversion_action_id=action,
        validate_only=True,
        default_consent=default_consent,
    )
    basis = {
        "dropped": result["dropped"],
        "operating_account": operating,
        "login_account": login,
        "conversion_action_id": action,
        "country_code": country_code,
        "event_source": event_source,
        "default_consent": default_consent,
    }
    checksum = _plan_checksum(requests, basis)
    try:
        credential = gads.credential_fingerprint(cfg)
    except gads.ConfigError as exc:
        raise ExitError(EXIT_AUTH, str(exc)) from None
    context = {
        "kind": UPLOAD_KIND,
        "customer_id": operating,
        "login_customer_id": login,
        "linked_customer_id": "",
        "api_version": DM_VERSION,
        "credential": credential,
        "operating_account": operating,
        "login_account": login,
        "conversion_action_id": action,
    }
    return _Plan(
        cfg=cfg,
        operating=operating,
        action=action,
        requests=requests,
        checksum=checksum,
        context=context,
        ledger=ledger,
        report=report,
        basis=basis,
    )


def _audit(
    plan: _Plan,
    outcome: str,
    *,
    validate_only: bool | None,
    sent: bool = False,
    request_id: str | None = None,
    error: str | None = None,
    result_counts: dict[str, int] | None = None,
    required: bool = False,
) -> bool:
    record = gads.build_audit_record(
        AUDIT_COMMAND,
        plan.operating,
        checksum=plan.checksum,
        validate_only=validate_only,
        request_id=request_id,
        outcome=outcome,
        error=error,
        sent=sent,
        result_counts=result_counts,
    )
    return gads.append_audit(record, required=required)


def _problem_of(exc: Exception) -> ExitError:
    if isinstance(exc, DmHttpError):
        return classify_http_error(exc)
    if isinstance(exc, ExitError):
        return exc
    return ExitError(EXIT_API, "Network error or timeout.", str(exc))


def _validate_all(plan: _Plan) -> tuple[list[dict[str, Any]], ExitError | None]:
    entries: list[dict[str, Any]] = []
    for index, req in enumerate(plan.requests):
        entry: dict[str, Any] = {"chunk": index, "rows": _row_range(req["row_ids"])}
        try:
            response = call_api(plan.cfg, "POST", INGEST_URL, req["body"], retry_server_errors=True, retry_network=True)
        except (DmHttpError, DmNetworkError, ExitError) as exc:
            problem = _problem_of(exc)
            entry.update({"outcome": "error", "message": problem.message})
            if isinstance(exc, DmHttpError):
                entry["http_status"] = exc.status
            if problem.detail is not None:
                entry["error"] = problem.detail
            entries.append(entry)
            return entries, problem
        entry["outcome"] = "validated"
        if response.get("requestId"):
            entry["request_id"] = response["requestId"]
        if response.get("fieldWarnings"):
            entry["field_warnings"] = response["fieldWarnings"]
        entries.append(entry)
    return entries, None


def _stopped(entries: list[dict[str, Any]]) -> None:
    last = entries[-1] if entries else {}
    print(f"[conversions] stopped at chunk {last.get('chunk')}: {last.get('outcome')}", file=sys.stderr)


def _dry_run(plan: _Plan, *, emit: Callable[[dict[str, Any]], None] = _emit) -> int:
    entries, problem = _validate_all(plan)
    if problem is not None:
        _audit(plan, "error", validate_only=True, error=problem.message)
        emit({"ok": False, "mode": "validate_only", "message": problem.message, "chunks": entries, **plan.report})
        _stopped(entries)
        return problem.code
    try:
        write_guard.record_validation(plan.checksum, UPLOAD_KIND, plan.context, plan.operating)
    except (OSError, ValueError) as exc:
        message = (
            f"The dry run passed, but its approval could not be saved ({exc}), so this upload cannot be sent. "
            f"Fix the state directory {write_guard.state_dir()} and run the dry run again."
        )
        _audit(plan, "error", validate_only=True, error=message)
        raise ExitError(EXIT_VALIDATION, message) from None
    _audit(plan, "validated", validate_only=True)
    emit(
        {
            "ok": True,
            "mode": "validate_only",
            "checksum": plan.checksum,
            "chunks": entries,
            "rows_ready": sum(len(r["row_ids"]) for r in plan.requests),
            "dropped": plan.report["dropped"],
            "warnings": plan.report["warnings"],
            "consent": plan.report["consent"],
            "next": (
                "Review the summary. To send it once, on this machine, within 24 hours: "
                f"add --send --confirm {plan.checksum}."
            ),
        }
    )
    return EXIT_OK


def _refuse(plan: _Plan, outcome: str, message: str, *, emit: Callable[[dict[str, Any]], None] = _emit) -> int:
    _audit(plan, outcome, validate_only=None, sent=False)
    emit({"ok": False, "error": message})
    return EXIT_VALIDATION


def _ledger_write(plan: _Plan, index: int, req: dict[str, Any], outcome: str, **known: Any) -> None:
    record = {
        "ts": datetime.now(UTC).isoformat(timespec="seconds"),
        "chunk": index,
        "row_ids": req["row_ids"],
        "operating_account": plan.operating,
        "conversion_action_id": plan.action,
        "mode": "send",
        "outcome": outcome,
        "checksum_prefix": plan.checksum[:12],
        **{key: value for key, value in known.items() if value is not None},
    }
    ledger_append(plan.ledger, record)


def _live_chunk(plan: _Plan, req: dict[str, Any]) -> tuple[str, int, dict[str, Any]]:
    body = {**req["body"], "validateOnly": False}
    live_token = _LIVE_SEND.set(True)
    try:
        response = call_api(
            plan.cfg, "POST", INGEST_URL, body, retry_server_errors=False, retry_network=False, send=True
        )
    except DmHttpError as exc:
        problem = classify_http_error(exc)
        extra: dict[str, Any] = {"http_status": exc.status, "message": problem.message, "error": problem.detail}
        if exc.status >= 500:
            return "unknown", EXIT_UNKNOWN, extra
        return "error", problem.code, extra
    except DmNetworkError as exc:
        return (
            "unknown",
            EXIT_UNKNOWN,
            {"message": "The request may have been processed: network error or timeout.", "error": str(exc)},
        )
    except ExitError as exc:
        extra = {"message": exc.message}
        if exc.detail is not None:
            extra["error"] = exc.detail
        return "error", exc.code, extra
    finally:
        _LIVE_SEND.reset(live_token)
    extra = {}
    request_id = response.get("requestId")
    if not isinstance(request_id, str) or not request_id:
        return (
            "unknown",
            EXIT_UNKNOWN,
            {"message": "The request was answered without a request id, so its outcome cannot be checked."},
        )
    extra["request_id"] = request_id
    field_warnings = response.get("fieldWarnings")
    if isinstance(field_warnings, list) and field_warnings:
        extra["field_warnings"] = field_warnings
    return "accepted", EXIT_OK, extra


def _counts(stats: list[tuple[int, str]]) -> dict[str, int]:
    failed = stats[-1][0] if stats and stats[-1][1] != "accepted" else 0
    return {
        "submitted": sum(rows for rows, _ in stats),
        "succeeded": sum(rows for rows, outcome in stats if outcome == "accepted"),
        "failed": failed,
    }


def _next_text(run: str, entries: list[dict[str, Any]]) -> str:
    if run == "accepted":
        return "Accepted means received, not yet processed. Run conversions.py status --last in a few minutes."
    accepted = [e["rows"] for e in entries if e["outcome"] == "accepted"]
    unknown = next((e for e in entries if e["outcome"] == "unknown"), None)
    if not accepted and unknown is None:
        return "Nothing was accepted. Fix the problem reported above, then run the dry run again and review it."
    text = ""
    if unknown is not None:
        text += f"The outcome of chunk {unknown['chunk']} is unknown: it may have been ingested. "
    if accepted:
        text += f"Rows {_format_ranges(accepted)} were accepted. "
    return text + (
        "Do not re-run the whole file: that would send the accepted rows again, and Google treats a repeated "
        f"transaction_id as an adjustment that can overwrite the recorded value ({ADJUSTMENTS_URL}). "
        "Run conversions.py status --last, check the conversion action in Google Ads, and send only the rows "
        "that were not accepted, as a new file with its own dry run."
    )


def _send_run(plan: _Plan, *, emit: Callable[[dict[str, Any]], None] = _emit) -> int:
    ranges = [_row_range(r["row_ids"]) for r in plan.requests]
    entries: list[dict[str, Any]] = []
    stats: list[tuple[int, str]] = []
    stop_code = EXIT_OK
    local_log_error: str | None = None
    request_id: str | None = None
    in_flight: int | None = None
    try:
        for index, req in enumerate(plan.requests):
            try:
                _ledger_write(plan, index, req, "send_started")
            except OSError as exc:
                local_log_error = str(exc)
                break
            in_flight = index
            try:
                outcome, code, extra = _live_chunk(plan, req)
                in_flight = None
                entries.append({"chunk": index, "rows": ranges[index], "outcome": outcome, **extra})
                stats.append((len(req["row_ids"]), outcome))
                if extra.get("request_id"):
                    request_id = extra["request_id"]
                if outcome != "accepted":
                    stop_code = code
                try:
                    _ledger_write(
                        plan,
                        index,
                        req,
                        outcome,
                        request_id=extra.get("request_id"),
                        http_status=extra.get("http_status"),
                    )
                except OSError as exc:
                    local_log_error = str(exc)
                    break
                if outcome != "accepted":
                    break
            except ExitError:
                raise
            except (Exception, KeyboardInterrupt) as exc:
                in_flight = None
                if entries and entries[-1]["chunk"] == index:
                    entries.pop()
                    stats.pop()
                entries.append(
                    {
                        "chunk": index,
                        "rows": ranges[index],
                        "outcome": "unknown",
                        "message": "The request may have been processed: unexpected error after the send started.",
                        "error": type(exc).__name__,
                    }
                )
                stats.append((len(req["row_ids"]), "unknown"))
                stop_code = EXIT_UNKNOWN
                try:
                    _ledger_write(plan, index, req, "unknown")
                except Exception as log_exc:
                    local_log_error = str(log_exc)
                break
    except BaseException:
        if in_flight is not None:
            try:
                _ledger_write(plan, in_flight, plan.requests[in_flight], "unknown")
            except OSError:
                pass
            interrupted = [*stats, (len(plan.requests[in_flight]["row_ids"]), "unknown")]
            _audit(
                plan,
                "unknown",
                validate_only=False,
                sent=True,
                request_id=request_id,
                result_counts=_counts(interrupted),
            )
        raise

    outcomes = [outcome for _, outcome in stats]
    accepted_any = "accepted" in outcomes
    if "unknown" in outcomes:
        run, exit_code = "unknown", EXIT_UNKNOWN
    elif "error" in outcomes:
        run, exit_code = ("partial_failure", EXIT_PARTIAL) if accepted_any else ("error", stop_code)
    elif len(entries) < len(plan.requests):
        run, exit_code = ("partial_failure", EXIT_PARTIAL) if accepted_any else ("error", EXIT_VALIDATION)
    else:
        run, exit_code = "accepted", EXIT_OK

    last_message = entries[-1].get("message") if entries else None
    _audit(
        plan,
        run,
        validate_only=False,
        sent=bool(stats),
        request_id=request_id,
        error=None if run == "accepted" else (local_log_error or last_message),
        result_counts=_counts(stats) if stats else None,
    )
    out: dict[str, Any] = {
        "ok": run == "accepted",
        "mode": "send",
        "outcome": run,
        "chunks": entries,
        "not_sent_rows": ranges[len(entries) :],
        "dropped": plan.report["dropped"],
        "warnings": plan.report["warnings"],
        "consent": plan.report["consent"],
        "ledger": str(plan.ledger),
        "next": _next_text(run, entries),
    }
    if local_log_error is not None:
        out["local_log_error"] = local_log_error
    emit(out)
    if exit_code != EXIT_OK:
        _stopped(entries)
    return exit_code


def _live_run(plan: _Plan, confirm: str | None, *, emit: Callable[[dict[str, Any]], None] = _emit) -> int:
    if _plan_checksum(plan.requests, plan.basis) != plan.checksum:
        return _refuse(plan, "refused_checksum_mismatch", write_guard.M_MISMATCH, emit=emit)
    refusal = write_guard.confirm_matches(confirm, plan.checksum)
    if refusal is not None:
        message = write_guard.M_NO_CONFIRM if refusal == "refused_no_confirm" else write_guard.M_MISMATCH
        return _refuse(plan, refusal, message, emit=emit)
    try:
        write_guard.claim_validation(plan.checksum, UPLOAD_KIND, plan.context)
    except write_guard.ApprovalRefused as exc:
        return _refuse(plan, exc.outcome, exc.message, emit=emit)
    entries, problem = _validate_all(plan)
    if problem is not None:
        _audit(plan, "error", validate_only=True, error=problem.message)
        emit(
            {
                "ok": False,
                "mode": "send",
                "outcome": "error",
                "message": problem.message,
                "chunks": entries,
                **plan.report,
                "next": "Nothing was sent. This dry run is used up: fix the problem above and run the dry run again.",
            }
        )
        _stopped(entries)
        return problem.code
    try:
        _audit(plan, "send_started", validate_only=False, required=True)
    except gads.AuditUnavailable as exc:
        return _refuse(plan, "refused_audit_unavailable", write_guard.M_AUDIT.format(error=exc), emit=emit)
    return _send_run(plan, emit=emit)


def dry_run(plan: _Plan) -> dict[str, Any]:
    payloads: list[dict[str, Any]] = []
    code = _dry_run(plan, emit=payloads.append)
    return {"exit_code": code, "payload": payloads[-1]}


def live_run(plan: _Plan, confirm: str | None) -> dict[str, Any]:
    payloads: list[dict[str, Any]] = []
    code = _live_run(plan, confirm, emit=payloads.append)
    return {"exit_code": code, "payload": payloads[-1]}


def cmd_upload(args: argparse.Namespace) -> int:
    operating, login, action = _require_accounts(args)
    cfg = _live_config(args)
    country_code = _country_code(args, cfg)
    result, _ = _prepared(args, country_code)
    report = {"dropped": result["dropped"], "warnings": result["warnings"], "consent": result["consent"]}
    if result["errors"]:
        _emit({"ok": False, "errors": result["errors"], **report})
        return EXIT_VALIDATION
    if not result["events"]:
        _emit({"ok": False, "message": "No sendable rows.", **report})
        return EXIT_VALIDATION
    plan = make_plan(
        result,
        cfg=cfg,
        operating=operating,
        login=login,
        action=action,
        country_code=country_code,
        event_source=args.event_source,
        default_consent=args.default_consent,
        ledger=Path(args.ledger) if args.ledger else default_ledger_path(),
    )
    if not args.send:
        return _dry_run(plan)
    return _live_run(plan, args.confirm)


def _status_exit(statuses: list[Any]) -> int:
    if "FAILED" in statuses:
        return EXIT_API
    if "PARTIAL_SUCCESS" in statuses:
        return EXIT_PARTIAL
    if not statuses or any(s in (None, "REQUEST_STATUS_UNKNOWN") for s in statuses):
        return EXIT_UNKNOWN
    return EXIT_OK


def fetch_request_status(cfg: dict[str, str], request_id: str) -> dict[str, Any]:
    url = f"{API_BASE}/requestStatus:retrieve?{urllib.parse.urlencode({'requestId': request_id})}"
    try:
        response = call_api(cfg, "GET", url, None, retry_server_errors=True, retry_network=True)
    except DmHttpError as exc:
        raise classify_http_error(exc) from None
    except DmNetworkError as exc:
        raise ExitError(EXIT_API, f"Network error: {exc}") from None
    return response


def cmd_status(args: argparse.Namespace) -> int:
    ledger = Path(args.ledger) if args.ledger else default_ledger_path()
    operating = _account("--operating-account", args.operating_account) if args.operating_account.strip() else ""
    if str(args.login_account or "").strip():
        _account("--login-account", args.login_account)
    records = ledger_read(ledger)
    request_id = args.request_id
    if args.last:
        scoped = [r for r in records if not operating or r.get("operating_account") == operating]
        if not scoped:
            raise ExitError(EXIT_VALIDATION, f"No upload attempt in the ledger at {ledger}. Pass --request-id.")
        newest = scoped[-1]
        outcome = newest.get("outcome")
        undecided = outcome in (None, "send_started", "unknown")
        if undecided or not newest.get("request_id"):
            row_ids = newest.get("row_ids") or []
            _emit(
                {
                    "ok": False,
                    "attempt": {
                        "ts": newest.get("ts"),
                        "chunk": newest.get("chunk"),
                        "rows": _row_range(row_ids) if row_ids else None,
                        "outcome": "unknown" if undecided else outcome,
                    },
                    "message": (
                        "The newest upload attempt has no request id, so Google cannot be asked about it. "
                        "Its outcome is unknown: check the conversion action in Google Ads before sending "
                        "anything again."
                    ),
                }
            )
            return EXIT_UNKNOWN
        request_id = newest["request_id"]
    matched = next((r for r in reversed(records) if r.get("request_id") == request_id), None)
    cfg = _live_config(args)
    response = fetch_request_status(cfg, request_id)

    row_ids = (matched or {}).get("row_ids", [])

    def map_rows(indices: list[int]) -> list[int | None]:
        return [row_ids[i] if 0 <= i < len(row_ids) else None for i in indices]

    destinations = []
    statuses: list[Any] = []
    for dest in response.get("requestStatusPerDestination", []):
        statuses.append(dest.get("requestStatus"))
        errors = []
        for item in (dest.get("errorInfo") or {}).get("errorCounts", []):
            indices = item.get("recordIndices", [])
            errors.append(
                {
                    "reason": item.get("reason"),
                    "record_count": item.get("recordCount"),
                    "record_indices": indices,
                    "input_rows": map_rows(indices) if matched else None,
                }
            )
        warns = []
        for item in (dest.get("warningInfo") or {}).get("warningCounts", []):
            indices = item.get("recordIndices", [])
            warns.append(
                {
                    "reason": item.get("reason"),
                    "record_count": item.get("recordCount"),
                    "record_indices": indices,
                    "input_rows": map_rows(indices) if matched else None,
                }
            )
        destinations.append(
            {
                "request_status": dest.get("requestStatus"),
                "records_submitted": (dest.get("eventsIngestionStatus") or {}).get("recordCount"),
                "errors": errors,
                "warnings": warns,
            }
        )
    notes = []
    if not matched:
        notes.append("Request not in the ledger, so failed indices cannot be mapped to input rows.")
    if "PROCESSING" in statuses:
        notes.append("PROCESSING: run status again later.")
    _emit(
        {
            "request_id": request_id,
            "ledger_match": bool(matched),
            "note": " ".join(notes) or None,
            "destinations": destinations,
        }
    )
    return _status_exit(statuses)


# ---------------------------------------------------------------- CLI


def build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
    common.add_argument(
        "--operating-account",
        default="",
        help="Google Ads account (ten digits, dashes allowed) that owns the conversion action.",
    )
    common.add_argument(
        "--login-account", default="", help="Account where the credential is a user (default: operating account)."
    )
    common.add_argument(
        "--conversion-action-id", default="", help="Numeric conversion action ID (not the resource name)."
    )
    common.add_argument(
        "--config",
        default=None,
        help="Credential file. upload and status default to the gads.py one; lint and build read none unless given.",
    )
    common.add_argument(
        "--ledger",
        default="",
        help="JSONL ledger path (default: $XDG_STATE_HOME/google-ads-skill/conversions-ledger.jsonl).",
    )

    def add_row_options(p: argparse.ArgumentParser) -> None:
        p.add_argument("--input", required=True, help="CSV or JSON Lines file, one conversion per row.")
        p.add_argument(
            "--default-consent", choices=["GRANTED", "DENIED"], help="Fills in each consent signal a row leaves empty."
        )
        p.add_argument(
            "--country-code",
            help="Calling code for phone numbers written without + (or GOOGLE_ADS_PHONE_COUNTRY_CODE).",
        )
        p.add_argument(
            "--event-source",
            choices=list(write_guard.EVENT_SOURCES),
            default="WEB",
            help="eventSource for rows without an event_source column (default WEB).",
        )

    parser = argparse.ArgumentParser(
        description="Upload offline conversions through the Data Manager API.", allow_abbrev=False
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("lint", parents=[common], help="Offline checks only.", allow_abbrev=False)
    add_row_options(p)
    p.set_defaults(func=cmd_lint)

    p = sub.add_parser("build", parents=[common], help="Print request bodies; no network.", allow_abbrev=False)
    add_row_options(p)
    p.set_defaults(func=cmd_build)

    p = sub.add_parser(
        "upload",
        parents=[common],
        help="Dry run with validateOnly true; --send --confirm <checksum> sends the reviewed payload once.",
        allow_abbrev=False,
    )
    add_row_options(p)
    p.add_argument("--send", action="store_true", help="Really ingest (validateOnly false); needs --confirm.")
    p.add_argument("--confirm", help="The checksum the dry run printed.")
    p.set_defaults(func=cmd_upload)

    p = sub.add_parser("status", parents=[common], help="Request status and diagnostics.", allow_abbrev=False)
    group = p.add_mutually_exclusive_group(required=True)
    group.add_argument("--request-id")
    group.add_argument("--last", action="store_true", help="Use the newest upload attempt in the ledger.")
    p.set_defaults(func=cmd_status)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return int(args.func(args))
    except InputError as exc:
        _emit({"ok": False, "errors": exc.errors})
        return EXIT_VALIDATION
    except ExitError as exc:
        _emit({"ok": False, "error": exc.message, **({"detail": exc.detail} if exc.detail is not None else {})})
        return exc.code
    except (OSError, ValueError) as exc:
        _emit({"ok": False, "error": f"{type(exc).__name__}: {exc}"})
        return EXIT_VALIDATION


if __name__ == "__main__":
    raise SystemExit(main())
