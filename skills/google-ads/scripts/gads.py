#!/usr/bin/env python3
# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///
"""gads.py - Google Ads and Keyword Planner CLI.

Zero third-party dependencies (Python 3.11+ stdlib). Speaks directly to the Google
Ads REST API (`searchStream`, `mutate`, `KeywordPlanIdeaService` and
`ConversionUploadService`) with built-in rate-limit handling:

  1. Persistent token-bucket limiter (general GAQL/mutate vs Keyword Planner's
     ~1 request/second ceiling) shared across parallel agent invocations.
  2. Exponential backoff with full jitter plus `Retry-After` / `retryDelay` parsing,
     separating transient 429/503 retries from permanent quota and policy errors.
  3. `googleAds:searchStream` reads: one request for the whole result set. Each
     search or searchStream request counts as one operation against the daily
     quota; next-page requests with a valid page token do not count.
  4. Optional read-through TTL disk cache (`$XDG_CACHE_HOME/google-ads-skill`,
     default `~/.cache/google-ads-skill`, mode 0700).
  5. A `validateOnly: true` dry run before every live `--apply` mutation.
  6. Git-boundary credential guard: refuses to load a credential file located
     inside a Git work tree.

Access belongs to the Google Cloud project of the OAuth client. Developer tokens
were retired on 2026-09-09 and are neither required nor sent. Run `gads.py
onboarding` for the setup steps and `gads.py auth` to create the refresh token.

Credentials live only outside repositories, in `~/.google-ads.yaml` (mode 0600), or
in the GOOGLE_ADS_* environment variables, or in `gcloud auth application-default`.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import http.server
import json
import os
import random
import re
import secrets
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from collections import Counter, defaultdict
from datetime import date, timedelta
from pathlib import Path
from typing import Any

if sys.version_info < (3, 11):  # noqa: UP036
    sys.exit(f"google-ads-skill needs Python 3.11+ (found {sys.version_info[0]}.{sys.version_info[1]}).")

# Sibling import for secret boundary checks
SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))
import secret_guard  # noqa: E402

HOME = Path.home()
DEFAULT_CONFIG_PATH = Path(os.environ.get("GOOGLE_ADS_CONFIGURATION_FILE_PATH", str(HOME / ".google-ads.yaml")))
ADC_PATH = Path(
    os.environ.get(
        "GOOGLE_APPLICATION_CREDENTIALS", str(HOME / ".config" / "gcloud" / "application_default_credentials.json")
    )
)


def default_cache_dir() -> Path:
    """$XDG_CACHE_HOME/google-ads-skill, defaulting to ~/.cache/google-ads-skill."""
    cache_home = os.environ.get("XDG_CACHE_HOME", "").strip()
    base = Path(cache_home) if cache_home else Path.home() / ".cache"
    return base / "google-ads-skill"


CACHE_DIR = default_cache_dir()
TOKEN_CACHE = CACHE_DIR / "oauth_token.json"
VERSION_CACHE = CACHE_DIR / "api_version.json"
RATE_STATE_FILE = CACHE_DIR / "rate_buckets.json"
QUERY_CACHE_DIR = CACHE_DIR / "queries"

ADWORDS_SCOPE = "https://www.googleapis.com/auth/adwords"
GSC_SCOPE = "https://www.googleapis.com/auth/webmasters.readonly"
GA4_SCOPE = "https://www.googleapis.com/auth/analytics.readonly"
AUTH_URI = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URI = "https://oauth2.googleapis.com/token"
API_HOST = "https://googleads.googleapis.com"
# Google releases a new API version roughly quarterly; v26 is current. Probe newest first.
CANDIDATE_VERSIONS = [f"v{n}" for n in range(27, 17, -1)]
OVERVIEW_URL = "https://console.cloud.google.com/google/ads-apis/overview"
EXAMPLE_CONFIG = SCRIPT_DIR.parent / "assets" / "google-ads.yaml.example"

# Conservative token-bucket ceilings so agents never trip 429 RESOURCE_EXHAUSTED
RATE_BUCKETS = {
    "general": {"capacity": 15.0, "refill_per_sec": 3.0},  # Smooths bursts across parallel subagents
    "keyword_planner": {"capacity": 2.0, "refill_per_sec": 0.75},  # Google enforces ~1 QPS on KeywordPlanIdeaService
    "mutate": {"capacity": 5.0, "refill_per_sec": 1.0},  # Encourages batched atomic mutates
}

MAX_MUTATE_OPERATIONS = 5000  # self-imposed; Google allows up to 10,000 operations per mutate request
RETRYABLE_HTTP_CODES = {408, 429, 500, 502, 503, 504}
NON_RETRYABLE_ADS_CODES = {
    "CLOUD_PROJECT_NOT_APPROVED_FOR_PRODUCTION",  # v25+: the Cloud project has no production access level
    "CUSTOMER_NOT_ALLOWLISTED_FOR_THIS_FEATURE",  # e.g. UploadClickConversions since 2026-06-15
    "DEVELOPER_TOKEN_NOT_APPROVED",  # older API versions
    "DEVELOPER_TOKEN_INVALID",  # older API versions
    "USER_PERMISSION_DENIED",
    "CUSTOMER_NOT_ENABLED",
    "QUERY_ERROR",
    "UNRECOGNIZED_FIELD",
    "POLICY_FINDING",
    "IMMUTABLE_FIELD",
    "FIELD_MASK_ERROR",
}

# Plain fix-it text appended to the error summary when one of these codes comes back
FIX_IT_MESSAGES = {
    "CLOUD_PROJECT_NOT_APPROVED_FOR_PRODUCTION": (
        "FIX: the Google Cloud project behind your OAuth client has no production access level for the Google Ads API "
        "(Test access only works on test accounts). Apply for Basic access on the Google Ads API Overview page: "
        + OVERVIEW_URL
    ),
    "CUSTOMER_NOT_ALLOWLISTED_FOR_THIS_FEATURE": (
        "FIX: since 2026-06-15 UploadClickConversions only works for Cloud projects (or legacy tokens) that had "
        "offline click "
        "upload activity between 2025-12-17 and 2026-06-15. New integrations should use the Data Manager API. "
        "This is not retryable."
    ),
}
KEYWORD_PLANNER_ACCESS_NOTE = "Keyword Planner needs Basic or Standard access; Explorer cannot use it."

WASTE_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    (
        "diy_how_to",
        re.compile(
            r"\b(how to|diy|homemade|home remedy|make your own|free template|tutorial"
            r"|vinegar|baking soda|essential oil)\b",
            re.I,
        ),
    ),
    (
        "academic_student",
        re.compile(
            r"\b(textbook|pdf|course|class|certification|internship|student|students|salary|jobs|hiring|careers|reddit|wikipedia)\b",
            re.I,
        ),
    ),
    (
        "free_seeker",
        re.compile(r"\b(free|cheap|cheapest|generator|maker|canva|wix|squarespace|wordpress plugin)\b", re.I),
    ),
    ("login_support", re.compile(r"\b(login|sign in|customer service phone|cancel subscription|portal)\b", re.I)),
]


class ConfigError(RuntimeError):
    pass


class ApiError(RuntimeError):
    def __init__(self, status: int, message: str, retryable: bool = False, retry_after: float | None = None):
        super().__init__(f"HTTP {status}: {message}")
        self.status = status
        self.message = message
        self.retryable = retryable
        self.retry_after = retry_after


# ---------------------------------------------------------------- filesystem & security


def _ensure_private_dir(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    if os.name != "nt":
        try:
            os.chmod(path, 0o700)
        except OSError:
            pass


def _write_private_json(path: Path, data: Any) -> None:
    _ensure_private_dir(path.parent)
    tmp = path.with_suffix(f".tmp.{os.getpid()}")
    tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    if os.name != "nt":
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
    tmp.replace(path)


def digits(value: str | int | None) -> str:
    return "".join(ch for ch in str(value or "") if ch.isdigit())


def pretty_cid(cid: str) -> str:
    d = digits(cid)
    return f"{d[:3]}-{d[3:6]}-{d[6:]}" if len(d) == 10 else d


def parse_simple_yaml(text: str) -> dict[str, str]:
    """Parse the flat key: value YAML used by ~/.google-ads.yaml without PyYAML."""
    cfg: dict[str, str] = {}
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line or ":" not in line:
            continue
        key, _, val = line.partition(":")
        cfg[key.strip().replace("-", "_")] = val.strip().strip("\"'")
    return cfg


def load_config(config_path: Path = DEFAULT_CONFIG_PATH) -> dict[str, str]:
    ok, msg = secret_guard.ensure_outside_git(config_path)
    if not ok and msg.startswith("SECURITY BLOCK"):
        raise ConfigError(msg)
    if not ok:
        print(msg, file=sys.stderr)

    if not config_path.exists():
        # Allow pure environment-variable configuration in CI/serverless containers
        env_client = os.environ.get("GOOGLE_ADS_CLIENT_ID", "").strip()
        env_refresh = os.environ.get("GOOGLE_ADS_REFRESH_TOKEN", "").strip()
        if env_client and env_refresh:
            return {
                "login_customer_id": digits(os.environ.get("GOOGLE_ADS_LOGIN_CUSTOMER_ID", "")),
                "client_id": env_client,
                "client_secret": os.environ.get("GOOGLE_ADS_CLIENT_SECRET", "").strip(),
                "refresh_token": env_refresh,
            }
        raise ConfigError(
            f"No credential file found at {config_path}.\n"
            "Run `python3 gads.py onboarding` for the setup steps, then `python3 gads.py auth` to create the file."
        )

    # `developer_token` is no longer needed (retired 2026-09-09); a leftover key is ignored.
    return parse_simple_yaml(config_path.read_text(encoding="utf-8"))


# ---------------------------------------------------------------- rate limiter & backoff


def acquire_rate_slot(bucket_name: str = "general", cost: float = 1.0) -> float:
    """Token-bucket rate limiter persisted across CLI invocations. Returns sleep seconds."""
    spec = RATE_BUCKETS.get(bucket_name, RATE_BUCKETS["general"])
    capacity = spec["capacity"]
    refill = spec["refill_per_sec"]
    _ensure_private_dir(CACHE_DIR)

    now = time.time()
    state: dict[str, dict[str, float]] = {}
    if RATE_STATE_FILE.exists():
        try:
            state = json.loads(RATE_STATE_FILE.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            state = {}

    b = state.get(bucket_name, {"tokens": capacity, "updated_at": now})
    elapsed = max(0.0, now - float(b.get("updated_at", now)))
    tokens = min(capacity, float(b.get("tokens", capacity)) + elapsed * refill)

    wait_sec = 0.0
    if tokens < cost:
        wait_sec = (cost - tokens) / refill
        time.sleep(wait_sec)
        now = time.time()
        tokens = 0.0
    else:
        tokens -= cost

    state[bucket_name] = {"tokens": tokens, "updated_at": now}
    _write_private_json(RATE_STATE_FILE, state)
    return wait_sec


def _parse_google_ads_error(status: int, raw_body: str, headers: Any) -> ApiError:
    retry_after: float | None = None
    if headers:
        ra_hdr = headers.get("Retry-After")
        if ra_hdr and str(ra_hdr).isdigit():
            retry_after = float(ra_hdr)

    retryable = status in RETRYABLE_HTTP_CODES
    summary_lines: list[str] = []

    try:
        parsed = json.loads(raw_body)
        items = parsed if isinstance(parsed, list) else [parsed]
        for item in items:
            err = item.get("error", {})
            if err.get("message"):
                summary_lines.append(err["message"])
            for detail in err.get("details", []):
                # Extract Google RetryInfo delay if present (e.g. "30s")
                if "retryDelay" in detail:
                    m = re.match(r"^(\d+(?:\.\d+)?)s$", str(detail["retryDelay"]))
                    if m:
                        retry_after = max(retry_after or 0.0, float(m.group(1)))
                for gerr in detail.get("errors", []):
                    code_map = gerr.get("errorCode", {})
                    code_vals = [str(v) for v in code_map.values()]
                    msg = gerr.get("message", "")
                    loc = ".".join(
                        f"{fp.get('fieldName')}[{fp['index']}]" if "index" in fp else str(fp.get("fieldName"))
                        for fp in gerr.get("location", {}).get("fieldPathElements", [])
                    )
                    tag = ",".join(f"{k}={v}" for k, v in code_map.items())
                    summary_lines.append(f"  - {msg} [{tag}]" + (f" @ {loc}" if loc else ""))
                    if any(c in NON_RETRYABLE_ADS_CODES for c in code_vals):
                        retryable = False
                    for c in code_vals:
                        fix = FIX_IT_MESSAGES.get(c)
                        if fix and fix not in summary_lines:
                            summary_lines.append(fix)
                    # Daily Explorer/Basic operation cap (e.g. retryDelay >= 3600s) should fail fast, not hang
                    if "RESOURCE_EXHAUSTED" in code_vals or "RATE_EXCEEDED" in code_vals:
                        if retry_after and retry_after > 120:
                            retryable = False
                            summary_lines.append(
                                f"  - QUOTA CEILING HIT (retryDelay={retry_after:.0f}s). Stop polling; the daily "
                                f"operation limit "
                                "for your access level is used up (Explorer 2,880, Basic 15,000 per day)."
                            )
                        else:
                            retryable = True
    except json.JSONDecodeError:
        summary_lines.append(raw_body[:500].strip())

    text = "\n".join(summary_lines) if summary_lines else raw_body[:500]
    return ApiError(status=status, message=text, retryable=retryable, retry_after=retry_after)


def is_permission_error(exc: ApiError) -> bool:
    text = exc.message.upper()
    return exc.status in (401, 403) or any(
        marker in text
        for marker in ("PERMISSION_DENIED", "USER_PERMISSION_DENIED", "AUTHORIZATION_ERROR", "NOT_APPROVED")
    )


# ---------------------------------------------------------------- OAuth & HTTP


def oauth_credentials(cfg: dict[str, str]) -> tuple[dict[str, str], str]:
    """Prefer the Desktop OAuth client and refresh token in ~/.google-ads.yaml; fall back to gcloud ADC."""
    if all(cfg.get(k) for k in ("client_id", "client_secret", "refresh_token")):
        return cfg, "dedicated_oauth_client"
    if not ADC_PATH.exists():
        raise ConfigError(
            f"No OAuth client and refresh token in ~/.google-ads.yaml and no ADC file at {ADC_PATH}.\n"
            "Create them with: python3 gads.py auth --client-secret-file <downloaded client_secret JSON>"
        )
    adc = json.loads(ADC_PATH.read_text(encoding="utf-8"))
    if not adc.get("refresh_token"):
        raise ConfigError("ADC file has no refresh_token (use user OAuth or configure service-account impersonation).")
    return adc, "gcloud_adc"


def mint_access_token(cfg: dict[str, str], force: bool = False) -> str:
    if not force and TOKEN_CACHE.exists():
        try:
            cached = json.loads(TOKEN_CACHE.read_text(encoding="utf-8"))
            if cached.get("expires_at", 0) > time.time() + 90 and cached.get("access_token"):
                return str(cached["access_token"])
        except (OSError, json.JSONDecodeError):
            pass

    creds, _ = oauth_credentials(cfg)
    payload = urllib.parse.urlencode(
        {
            "client_id": creds["client_id"],
            "client_secret": creds["client_secret"],
            "refresh_token": creds["refresh_token"],
            "grant_type": "refresh_token",
        }
    ).encode("utf-8")
    req = urllib.request.Request(
        "https://oauth2.googleapis.com/token",
        data=payload,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            tok = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        raise ConfigError(f"OAuth token refresh failed (HTTP {exc.code}): {body[:300]}") from None

    _write_private_json(
        TOKEN_CACHE,
        {
            "access_token": tok["access_token"],
            "expires_at": time.time() + int(tok.get("expires_in", 3600)),
        },
    )
    return str(tok["access_token"])


def api_call(
    cfg: dict[str, str],
    version: str,
    endpoint_path: str,
    body: dict[str, Any] | None = None,
    *,
    method: str = "POST",
    login_customer_id: str | None = None,
    bucket: str = "general",
    max_attempts: int = 4,
) -> Any:
    """Execute a rate-limited, retry-shielded Google Ads REST request."""
    url = f"{API_HOST}/{version}/{endpoint_path.lstrip('/')}"
    login_cid = digits(login_customer_id if login_customer_id is not None else cfg.get("login_customer_id", ""))

    for attempt in range(1, max_attempts + 1):
        acquire_rate_slot(bucket)
        token = mint_access_token(cfg)
        headers = {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        }
        if login_cid:
            headers["login-customer-id"] = login_cid
        if cfg.get("linked_customer_id"):
            headers["linked-customer-id"] = digits(cfg["linked_customer_id"])

        data = json.dumps(body).encode("utf-8") if body is not None else None
        req = urllib.request.Request(url, data=data, headers=headers, method=method)

        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                raw = resp.read().decode("utf-8")
                return json.loads(raw) if raw.strip() else {}
        except urllib.error.HTTPError as exc:
            raw_err = exc.read().decode("utf-8", errors="replace")
            if exc.code == 401 and attempt == 1:
                mint_access_token(cfg, force=True)
                continue
            parsed_err = _parse_google_ads_error(exc.code, raw_err, exc.headers)
            if not parsed_err.retryable or attempt == max_attempts:
                raise parsed_err from None
            base_delay = parsed_err.retry_after if parsed_err.retry_after else min(32.0, 1.5 * (2 ** (attempt - 1)))
            jittered = random.uniform(base_delay * 0.5, base_delay * 1.25)
            print(
                f"[gads rate-shield] Transient HTTP {exc.code} on {endpoint_path}; "
                f"backing off {jittered:.1f}s (attempt {attempt}/{max_attempts})...",
                file=sys.stderr,
            )
            time.sleep(jittered)
        except urllib.error.URLError as exc:
            if attempt == max_attempts:
                raise ConfigError(f"Network error contacting Google Ads API: {exc.reason}") from None
            time.sleep(random.uniform(1.0, 3.0) * attempt)

    raise ConfigError("Exhausted retry attempts.")


def detect_version(cfg: dict[str, str], force: bool = False) -> str:
    if cfg.get("api_version"):
        return cfg["api_version"]
    if not force and VERSION_CACHE.exists():
        try:
            cached = json.loads(VERSION_CACHE.read_text(encoding="utf-8"))
            if cached.get("expires_at", 0) > time.time() and cached.get("version"):
                return str(cached["version"])
        except (OSError, json.JSONDecodeError):
            pass

    for candidate in CANDIDATE_VERSIONS:
        try:
            api_call(
                cfg,
                candidate,
                "customers:listAccessibleCustomers",
                body=None,
                method="GET",
                login_customer_id="",
                max_attempts=2,
            )
            _write_private_json(VERSION_CACHE, {"version": candidate, "expires_at": time.time() + 86400 * 7})
            return candidate
        except ApiError as exc:
            if exc.status == 404:
                continue
            # A non-404 (e.g. 400/403) proves the version endpoint itself exists!
            _write_private_json(VERSION_CACHE, {"version": candidate, "expires_at": time.time() + 86400})
            return candidate
    raise ConfigError(
        "Could not detect an active Google Ads API version (probed v27..v18). Set `api_version` in the config."
    )


# ---------------------------------------------------------------- searchStream & caching


def date_clause(days: int) -> str:
    end = date.today()
    start = end - timedelta(days=max(1, days - 1))
    return f"segments.date >= '{start.isoformat()}' AND segments.date <= '{end.isoformat()}'"


def search_stream(
    cfg: dict[str, str],
    version: str,
    customer_id: str,
    query: str,
    *,
    login_customer_id: str | None = None,
    cache_ttl: int = 0,
) -> list[dict[str, Any]]:
    """Run GAQL via `googleAds:searchStream`: one request (one operation) regardless of row count."""
    cid = digits(customer_id)
    if not cid:
        raise ConfigError("A 10-digit customer_id is required.")

    normalized_q = " ".join(query.split())
    cache_file: Path | None = None
    if cache_ttl > 0:
        digest = hashlib.sha256(f"{version}:{cid}:{normalized_q}".encode()).hexdigest()[:24]
        cache_file = QUERY_CACHE_DIR / f"{cid}_{digest}.json"
        if cache_file.exists():
            try:
                cached = json.loads(cache_file.read_text(encoding="utf-8"))
                if cached.get("expires_at", 0) > time.time():
                    return list(cached.get("rows", []))
            except (OSError, json.JSONDecodeError):
                pass

    batches = api_call(
        cfg,
        version,
        f"customers/{cid}/googleAds:searchStream",
        {"query": query},
        login_customer_id=login_customer_id,
        bucket="general",
    )
    rows: list[dict[str, Any]] = []
    if isinstance(batches, list):
        for chunk in batches:
            rows.extend(chunk.get("results", []))
    elif isinstance(batches, dict):
        rows.extend(batches.get("results", []))

    if cache_file and cache_ttl > 0:
        _write_private_json(cache_file, {"expires_at": time.time() + cache_ttl, "rows": rows})
    return rows


# ---------------------------------------------------------------- atomic mutate


def atomic_mutate(
    cfg: dict[str, str],
    version: str,
    customer_id: str,
    mutate_operations: list[dict[str, Any]],
    *,
    apply: bool = False,
    partial_failure: bool = False,
) -> dict[str, Any]:
    """Always run validateOnly=True first; apply live only when --apply is set."""
    cid = digits(customer_id)
    if len(mutate_operations) > MAX_MUTATE_OPERATIONS:
        raise ConfigError(
            f"Batch contains {len(mutate_operations)} operations. This tool splits at {MAX_MUTATE_OPERATIONS:,}; "
            "Google allows 10,000 per mutate request. Split the file into smaller batches."
        )

    val_body = {
        "mutateOperations": mutate_operations,
        "validateOnly": True,
        "partialFailure": partial_failure,
    }
    val_res = api_call(cfg, version, f"customers/{cid}/googleAds:mutate", val_body, bucket="mutate")
    if val_res.get("partialFailureError"):
        raise ApiError(400, f"validateOnly partialFailureError: {json.dumps(val_res['partialFailureError'])}")

    if not apply:
        return {
            "mode": "VALIDATE_ONLY_DRY_RUN",
            "validated_operations": len(mutate_operations),
            "message": "Validation passed cleanly. Re-run with --apply to commit live.",
        }

    live_body = {
        "mutateOperations": mutate_operations,
        "validateOnly": False,
        "partialFailure": partial_failure,
    }
    live_res = api_call(cfg, version, f"customers/{cid}/googleAds:mutate", live_body, bucket="mutate")
    return {
        "mode": "APPLIED_LIVE",
        "applied_operations": len(mutate_operations),
        "response": live_res,
    }


# ---------------------------------------------------------------- Keyword Planner


def _keyword_planner_call(cfg: dict[str, str], version: str, path: str, body: dict[str, Any]) -> Any:
    """Call a Keyword Planner endpoint; on a permission error say which access level is needed."""
    try:
        return api_call(cfg, version, path, body, bucket="keyword_planner")
    except ApiError as exc:
        if is_permission_error(exc) and KEYWORD_PLANNER_ACCESS_NOTE not in exc.message:
            raise ApiError(
                exc.status,
                f"{exc.message}\n{KEYWORD_PLANNER_ACCESS_NOTE}",
                retryable=False,
                retry_after=exc.retry_after,
            ) from None
        raise


def keyword_planner_metrics(
    cfg: dict[str, str],
    version: str,
    customer_id: str,
    keywords: list[str],
    geo_ids: list[str],
    language_id: str = "1000",
) -> list[dict[str, Any]]:
    """Fetch historical search volume, competition and top-of-page CPC bounds (needs Basic or Standard access)."""
    cid = digits(customer_id)
    body: dict[str, Any] = {
        "keywords": keywords,
        "language": f"languageConstants/{digits(language_id) or '1000'}",
        "keywordPlanNetwork": "GOOGLE_SEARCH",
    }
    if geo_ids:
        body["geoTargetConstants"] = [f"geoTargetConstants/{digits(g)}" for g in geo_ids if digits(g)]

    res = _keyword_planner_call(cfg, version, f"customers/{cid}:generateKeywordHistoricalMetrics", body)
    out: list[dict[str, Any]] = []
    for item in res.get("results", []):
        m = item.get("keywordMetrics", {})
        low_cpc = int(m.get("lowTopOfPageBidMicros", 0)) / 1_000_000
        high_cpc = int(m.get("highTopOfPageBidMicros", 0)) / 1_000_000
        vol = int(m.get("avgMonthlySearches", 0) or 0)
        out.append(
            {
                "keyword": item.get("text"),
                "avg_monthly_searches": vol,
                "competition": m.get("competition", "UNSPECIFIED"),
                "competition_index": int(m.get("competitionIndex", 0) or 0),
                "top_of_page_cpc_low_usd": round(low_cpc, 2),
                "top_of_page_cpc_high_usd": round(high_cpc, 2),
                "recommended_max_cpc_cap_usd": round(max(high_cpc * 1.15, low_cpc * 1.5), 2) if high_cpc else None,
            }
        )
    out.sort(key=lambda r: r["avg_monthly_searches"], reverse=True)
    return out


def keyword_planner_ideas(
    cfg: dict[str, str],
    version: str,
    customer_id: str,
    seed_keywords: list[str],
    page_url: str | None,
    geo_ids: list[str],
    language_id: str = "1000",
    limit: int = 50,
) -> list[dict[str, Any]]:
    """Generate new commercial keyword ideas from seed terms and/or a competitor URL."""
    cid = digits(customer_id)
    body: dict[str, Any] = {
        "language": f"languageConstants/{digits(language_id) or '1000'}",
        "keywordPlanNetwork": "GOOGLE_SEARCH",
        "pageSize": min(max(1, limit), 500),
    }
    if geo_ids:
        body["geoTargetConstants"] = [f"geoTargetConstants/{digits(g)}" for g in geo_ids if digits(g)]
    if seed_keywords and page_url:
        body["keywordAndUrlSeed"] = {"keywords": seed_keywords, "url": page_url}
    elif seed_keywords:
        body["keywordSeed"] = {"keywords": seed_keywords}
    elif page_url:
        body["urlSeed"] = {"url": page_url}
    else:
        raise ConfigError("Provide --keywords and/or --url for Keyword Planner idea generation.")

    res = _keyword_planner_call(cfg, version, f"customers/{cid}:generateKeywordIdeas", body)
    ideas: list[dict[str, Any]] = []
    for item in res.get("results", []):
        m = item.get("keywordIdeaMetrics", {})
        vol = int(m.get("avgMonthlySearches", 0) or 0)
        low_cpc = int(m.get("lowTopOfPageBidMicros", 0)) / 1_000_000
        high_cpc = int(m.get("highTopOfPageBidMicros", 0)) / 1_000_000
        ideas.append(
            {
                "keyword": item.get("text"),
                "avg_monthly_searches": vol,
                "competition": m.get("competition", "UNSPECIFIED"),
                "top_of_page_cpc_low_usd": round(low_cpc, 2),
                "top_of_page_cpc_high_usd": round(high_cpc, 2),
            }
        )
    ideas.sort(key=lambda r: r["avg_monthly_searches"], reverse=True)
    return ideas[:limit]


# ---------------------------------------------------------------- Account audit


def run_deep_audit(cfg: dict[str, str], version: str, customer_id: str, days: int = 30) -> dict[str, Any]:
    """Run the structural and conversion hygiene audit in six streaming queries."""
    cid = digits(customer_id)
    findings: list[dict[str, str]] = []

    # 1. Campaigns, budgets, geo targeting mode & bidding caps
    campaigns = search_stream(
        cfg,
        version,
        cid,
        """
        SELECT campaign.id, campaign.name, campaign.status,
               campaign.advertising_channel_type, campaign.bidding_strategy_type,
               campaign.target_spend.cpc_bid_ceiling_micros,
               campaign.geo_target_type_setting.positive_geo_target_type,
               campaign_budget.amount_micros
        FROM campaign
        WHERE campaign.status != 'REMOVED'
        """,
    )
    enabled_campaigns = [r for r in campaigns if r["campaign"].get("status") == "ENABLED"]

    for r in enabled_campaigns:
        c = r["campaign"]
        geo_mode = c.get("geoTargetTypeSetting", {}).get("positiveGeoTargetType", "")
        if geo_mode == "PRESENCE_OR_INTEREST":
            findings.append(
                {
                    "severity": "HIGH",
                    "check": "geo_presence_or_interest_leak",
                    "campaign": c["name"],
                    "detail": (
                        "Positive geo target is PRESENCE_OR_INTEREST — out-of-market searchers can click your ads. "
                        "Switch to PRESENCE."
                    ),
                }
            )
        cap_micros = int(c.get("targetSpend", {}).get("cpcBidCeilingMicros", 0) or 0)
        if c.get("biddingStrategyType") == "TARGET_SPEND" and cap_micros == 0:
            findings.append(
                {
                    "severity": "MEDIUM",
                    "check": "uncapped_maximize_clicks",
                    "campaign": c["name"],
                    "detail": (
                        "TARGET_SPEND (Maximize Clicks) has no CPC ceiling set; a single outlier auction can spike CPC."
                    ),
                }
            )

    # 2. Conversion hygiene & standard goal contamination
    conv_actions = search_stream(
        cfg,
        version,
        cid,
        """
        SELECT conversion_action.id, conversion_action.name, conversion_action.type,
               conversion_action.category, conversion_action.primary_for_goal,
               conversion_action.value_settings.default_value
        FROM conversion_action
        WHERE conversion_action.status = 'ENABLED'
        """,
    )
    soft_categories = {"PAGE_VIEW", "ENGAGEMENT", "OUTBOUND_CLICK"}
    for r in conv_actions:
        ca = r["conversionAction"]
        if ca.get("primaryForGoal") and (
            ca.get("category") in soft_categories
            or re.search(
                r"\b(scroll|report_gate|email_gate|free_tool|page_view|time_on_site)\b", ca.get("name", ""), re.I
            )
        ):
            findings.append(
                {
                    "severity": "CRITICAL",
                    "check": "soft_primary_conversion_pollution",
                    "campaign": "ACCOUNT_LEVEL",
                    "detail": (
                        f"Conversion '{ca.get('name')}' ({ca.get('id')}) is PRIMARY — soft events train bidding to "
                        f"chase non-buyers. Set primaryForGoal=false."
                    ),
                }
            )

    # 3. Cross-campaign standard vs custom conversion goal check
    std_goals = search_stream(
        cfg,
        version,
        cid,
        """
        SELECT campaign.id, campaign.name, campaign_conversion_goal.category,
               campaign_conversion_goal.origin, campaign_conversion_goal.biddable
        FROM campaign_conversion_goal
        WHERE campaign.status = 'ENABLED' AND campaign_conversion_goal.biddable = TRUE
        """,
    )
    custom_cfgs = search_stream(
        cfg,
        version,
        cid,
        """
        SELECT campaign.id, campaign.name,
               conversion_goal_campaign_config.goal_config_level,
               conversion_goal_campaign_config.custom_conversion_goal
        FROM conversion_goal_campaign_config
        WHERE campaign.status = 'ENABLED'
        """,
    )
    campaigns_with_custom = {
        r["campaign"]["id"]: r["conversionGoalCampaignConfig"].get("customConversionGoal")
        for r in custom_cfgs
        if r.get("conversionGoalCampaignConfig", {}).get("customConversionGoal")
    }
    std_by_camp = Counter(r["campaign"]["id"] for r in std_goals)
    for cid_k, custom_res in campaigns_with_custom.items():
        if std_by_camp[cid_k] > 0:
            cname = next((r["campaign"]["name"] for r in enabled_campaigns if r["campaign"]["id"] == cid_k), cid_k)
            findings.append(
                {
                    "severity": "CRITICAL",
                    "check": "overlapping_standard_and_custom_goals",
                    "campaign": cname,
                    "detail": (
                        f"Campaign uses Custom Goal '{custom_res}' BUT still has {std_by_camp[cid_k]} biddable "
                        f"standard campaign_conversion_goal rows contaminating bidding!"
                    ),
                }
            )

    # 4. Match-type distribution & CPC starvation check
    kws = search_stream(
        cfg,
        version,
        cid,
        """
        SELECT campaign.id, campaign.name, ad_group.name,
               ad_group_criterion.keyword.text, ad_group_criterion.keyword.match_type,
               ad_group_criterion.position_estimates.top_of_page_cpc_micros
        FROM keyword_view
        WHERE campaign.status = 'ENABLED'
          AND ad_group.status = 'ENABLED'
          AND ad_group_criterion.status = 'ENABLED'
          AND ad_group_criterion.negative = FALSE
        """,
    )
    match_counts: dict[str, Counter[str]] = defaultdict(Counter)
    cap_by_camp = {
        r["campaign"]["name"]: int(r["campaign"].get("targetSpend", {}).get("cpcBidCeilingMicros", 0) or 0)
        for r in enabled_campaigns
    }
    starved_by_camp: Counter[str] = Counter()
    active_kw_texts_by_camp: dict[str, set[str]] = defaultdict(set)

    for r in kws:
        cname = r["campaign"]["name"]
        crit = r["adGroupCriterion"]
        kw_obj = crit.get("keyword", {})
        mtype = kw_obj.get("matchType", "UNKNOWN")
        ktext = kw_obj.get("text", "").lower().strip()
        match_counts[cname][mtype] += 1
        active_kw_texts_by_camp[cname].add(ktext)
        top_cpc = int(crit.get("positionEstimates", {}).get("topOfPageCpcMicros", 0) or 0)
        cap = cap_by_camp.get(cname, 0)
        if cap > 0 and top_cpc > cap:
            starved_by_camp[cname] += 1

    for cname, cnt in match_counts.items():
        if cnt["BROAD"] > 0:
            findings.append(
                {
                    "severity": "HIGH",
                    "check": "broad_match_leak_risk",
                    "campaign": cname,
                    "detail": (
                        f"{cnt['BROAD']} BROAD match keyword(s) active — dangerous without high-volume offline value "
                        f"bidding (50+ closed conversions/mo)."
                    ),
                }
            )
        if starved_by_camp[cname] > 0:
            findings.append(
                {
                    "severity": "CRITICAL",
                    "check": "cpc_cap_starvation",
                    "campaign": cname,
                    "detail": (
                        f"{starved_by_camp[cname]} active keyword(s) have top-of-page CPC estimates HIGHER than the "
                        f"campaign's Max CPC cap — forcing Maximize Clicks into cheap junk auctions."
                    ),
                }
            )

    # 5. Negative-keyword self-blocking & -100% device bid modifiers
    camp_criteria = search_stream(
        cfg,
        version,
        cid,
        """
        SELECT campaign.name, campaign_criterion.type, campaign_criterion.negative,
               campaign_criterion.bid_modifier, campaign_criterion.device.type,
               campaign_criterion.keyword.text, campaign_criterion.keyword.match_type
        FROM campaign_criterion
        WHERE campaign.status = 'ENABLED'
        """,
    )
    for r in camp_criteria:
        cname = r["campaign"]["name"]
        cc = r["campaignCriterion"]
        if cc.get("type") == "DEVICE" and float(cc.get("bidModifier", 1.0)) == 0.0:
            dtype = cc.get("device", {}).get("type", "UNKNOWN")
            findings.append(
                {
                    "severity": "MEDIUM",
                    "check": "full_device_exclusion",
                    "campaign": cname,
                    "detail": (
                        f"Device '{dtype}' has a -100% bid modifier (bidModifier=0.0). Prefer -15% to -30% unless "
                        f"intentional."
                    ),
                }
            )
        if cc.get("negative") and cc.get("type") == "KEYWORD":
            neg_text = cc.get("keyword", {}).get("text", "").lower().strip()
            if neg_text in active_kw_texts_by_camp.get(cname, set()):
                findings.append(
                    {
                        "severity": "CRITICAL",
                        "check": "negative_blocks_active_keyword",
                        "campaign": cname,
                        "detail": (
                            f"Negative keyword '{neg_text}' directly blocks an active positive keyword in '{cname}'."
                        ),
                    }
                )

    # 6. RSA Ad Strength & Policy Disapprovals
    ads = search_stream(
        cfg,
        version,
        cid,
        """
        SELECT campaign.name, ad_group.name, ad_group_ad.ad.id,
               ad_group_ad.ad_strength, ad_group_ad.policy_summary.approval_status
        FROM ad_group_ad
        WHERE campaign.status = 'ENABLED'
          AND ad_group.status = 'ENABLED'
          AND ad_group_ad.status = 'ENABLED'
        """,
    )
    for r in ads:
        aga = r["adGroupAd"]
        approval = aga.get("policySummary", {}).get("approvalStatus", "")
        strength = aga.get("adStrength", "")
        ad_id = aga.get("ad", {}).get("id", "")
        if approval in {"DISAPPROVED", "AREA_OF_INTEREST_ONLY"}:
            findings.append(
                {
                    "severity": "CRITICAL",
                    "check": "rsa_policy_disapproval",
                    "campaign": r["campaign"]["name"],
                    "detail": f"RSA {ad_id} in '{r['adGroup']['name']}' has policy status {approval}.",
                }
            )
        if strength == "POOR":
            findings.append(
                {
                    "severity": "MEDIUM",
                    "check": "poor_rsa_ad_strength",
                    "campaign": r["campaign"]["name"],
                    "detail": (
                        f"RSA {ad_id} in '{r['adGroup']['name']}' has POOR Ad Strength (often caused by "
                        f"single-headline pinning or <10 headlines)."
                    ),
                }
            )

    return {
        "customer_id": pretty_cid(cid),
        "api_version": version,
        "enabled_campaigns": len(enabled_campaigns),
        "total_active_keywords": sum(sum(c.values()) for c in match_counts.values()),
        "match_type_breakdown": {k: dict(v) for k, v in match_counts.items()},
        "findings_count": len(findings),
        "findings": findings,
    }


# ---------------------------------------------------------------- Offline conversions (Enhanced Conversions for Leads)


def sha256_norm(val: str) -> str:
    return hashlib.sha256(val.encode("utf-8")).hexdigest()


def normalize_email_for_ec(email: str) -> str:
    e = email.strip().lower()
    if "@" not in e:
        return ""
    local, domain = e.rsplit("@", 1)
    if domain in {"gmail.com", "googlemail.com"}:
        local = local.split("+", 1)[0].replace(".", "")
    return f"{local}@{domain}"


def normalize_phone_e164(phone: str) -> str:
    raw = phone.strip()
    d = digits(raw)
    if raw.startswith("+") and len(d) >= 8:
        return f"+{d}"
    if len(d) == 10:
        return f"+1{d}"
    if len(d) == 11 and d.startswith("1"):
        return f"+{d}"
    return ""


def upload_offline_conversions(
    cfg: dict[str, str],
    version: str,
    customer_id: str,
    leads: list[dict[str, Any]],
    *,
    apply: bool = False,
) -> dict[str, Any]:
    """Upload GCLID/GBRAID/WBRAID + hashed Enhanced Conversion leads with orderId dedup.

    Since 2026-06-15 UploadClickConversions fails with
    NotAllowlistedError.CUSTOMER_NOT_ALLOWLISTED_FOR_THIS_FEATURE for Cloud projects
    (or legacy tokens) with no offline click upload activity between 2025-12-17 and
    2026-06-15. Google directs new integrations to the Data Manager API.
    """
    cid = digits(customer_id)
    conversions: list[dict[str, Any]] = []

    for row in leads:
        action_id = digits(row.get("conversion_action_id"))
        if not action_id:
            raise ConfigError("Each offline conversion record requires `conversion_action_id`.")
        conv: dict[str, Any] = {
            "conversionAction": f"customers/{cid}/conversionActions/{action_id}",
            "conversionDateTime": row["conversion_date_time"],  # Format: "YYYY-MM-DD HH:MM:SS-08:00"
            "conversionValue": float(row.get("value", 150.0)),
            "currencyCode": row.get("currency", "USD"),
        }
        if row.get("order_id"):
            conv["orderId"] = str(row["order_id"])
        for click_key in ("gclid", "gbraid", "wbraid"):
            if row.get(click_key):
                conv[click_key] = str(row[click_key]).strip()
                break

        identifiers: list[dict[str, str]] = []
        if row.get("email"):
            norm_e = normalize_email_for_ec(str(row["email"]))
            if norm_e:
                identifiers.append({"hashedEmail": sha256_norm(norm_e)})
        if row.get("phone"):
            norm_p = normalize_phone_e164(str(row["phone"]))
            if norm_p:
                identifiers.append({"hashedPhoneNumber": sha256_norm(norm_p)})
        if identifiers:
            conv["userIdentifiers"] = identifiers
        conversions.append(conv)

    body = {
        "conversions": conversions,
        "partialFailure": True,
        "validateOnly": not apply,
    }
    res = api_call(cfg, version, f"customers/{cid}:uploadClickConversions", body, bucket="mutate")
    return {"mode": "APPLIED_LIVE" if apply else "VALIDATE_ONLY_DRY_RUN", "count": len(conversions), "response": res}


# ---------------------------------------------------------------- Onboarding Guide


ONBOARDING_GUIDE = f"""
================================================================================
GOOGLE ADS API ACCESS SETUP
================================================================================

Access belongs to the Google Cloud project that owns your OAuth client. Developer
tokens were retired on 2026-09-09: nothing to request, nothing to store. A manager
account is not required either.

1. CREATE A GOOGLE CLOUD PROJECT
   https://console.cloud.google.com/ -> new project (or pick an existing one).

2. ENABLE THE GOOGLE ADS API
   APIs & Services -> Library -> "Google Ads API" -> Enable.
   Optional, for gsuite_telemetry.py: Search Console API, Google Analytics Admin
   API, Google Analytics Data API.
   Enabling the API gives Test access, which only works on test accounts.

3. SET THE OAUTH CONSENT SCREEN TO "IN PRODUCTION"
   APIs & Services -> OAuth consent screen -> Publishing status -> "In production".
   Refresh tokens issued while the app is in "Testing" expire after 7 days.

4. CREATE A DESKTOP OAUTH CLIENT
   APIs & Services -> Credentials -> Create credentials -> OAuth client ID ->
   Application type "Desktop app". Download the client_secret JSON.

5. AUTHORIZE
     python3 gads.py auth --client-secret-file ~/Downloads/client_secret_XXX.json
   Opens a browser, receives the code on 127.0.0.1, and writes refresh_token into
   ~/.google-ads.yaml (mode 0600; created if missing; refused inside a Git repo).
   One token also covers Search Console and GA4 reads unless you pass --ads-only.

6. APPLY FOR BASIC ACCESS (needed for real accounts)
   Open the Google Ads API Overview page in Cloud Console:
     {OVERVIEW_URL}
   Levels:
     Test      test accounts only (what you get when you enable the API)
     Explorer  2,880 operations/day on production accounts. Blocks Keyword Planner
               (KeywordPlanService, KeywordPlanIdeaService and the other KeywordPlan*
               services), AudienceInsightsService, ReachPlanService, account creation
               and linking, user management and billing.
     Basic     15,000 operations/day. Automated review within minutes after brand
               verification of the Cloud project.
     Standard  Unlimited operations. Manual audit, about 10 business days.
   Tools used only by your own team are exempt from Required Minimum Functionality
   (RMF); RMF applies to tools offered to third-party advertisers.

7. VERIFY
     python3 gads.py doctor

Notes
   - `login_customer_id` is only needed when you reach accounts through a manager
     account; the header is sent only when it is set.
   - Keep the config outside every repository:
       cp assets/google-ads.yaml.example ~/.google-ads.yaml && chmod 600 ~/.google-ads.yaml
     Environment variables also work: GOOGLE_ADS_CLIENT_ID, GOOGLE_ADS_CLIENT_SECRET,
     GOOGLE_ADS_REFRESH_TOKEN, GOOGLE_ADS_LOGIN_CUSTOMER_ID,
     GOOGLE_ADS_CONFIGURATION_FILE_PATH.
   - Keyword Planner calls are throttled by this tool to about 1 request/second.
================================================================================
""".strip()


# ---------------------------------------------------------------- OAuth (installed app, loopback + PKCE)


def pkce_pair() -> tuple[str, str]:
    """Return (code_verifier, S256 code_challenge)."""
    verifier = base64.urlsafe_b64encode(secrets.token_bytes(64)).decode("ascii").rstrip("=")
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest()).decode("ascii").rstrip("=")
    return verifier, challenge


def build_auth_url(client_id: str, redirect_uri: str, scopes: list[str], state: str, code_challenge: str) -> str:
    return (
        AUTH_URI
        + "?"
        + urllib.parse.urlencode(
            {
                "client_id": client_id,
                "redirect_uri": redirect_uri,
                "response_type": "code",
                "scope": " ".join(scopes),
                "access_type": "offline",
                "prompt": "consent",
                "state": state,
                "code_challenge": code_challenge,
                "code_challenge_method": "S256",
            }
        )
    )


def auth_scopes(ads_only: bool = False) -> list[str]:
    return [ADWORDS_SCOPE] if ads_only else [ADWORDS_SCOPE, GSC_SCOPE, GA4_SCOPE]


def load_client_secret_file(path: str | Path) -> tuple[str, str]:
    blob = json.loads(Path(path).expanduser().read_text(encoding="utf-8"))
    node = blob.get("installed") or blob.get("web")
    if not node or not node.get("client_id") or not node.get("client_secret"):
        raise ConfigError(
            "That JSON has no 'installed' or 'web' client block. Download a Desktop app OAuth client file."
        )
    return str(node["client_id"]), str(node["client_secret"])


def write_config_values(config_path: Path, values: dict[str, str]) -> None:
    """Set key: value lines in the config, creating it from the example (mode 0600) when absent.

    Refuses to write inside a Git work tree. Never prints values.
    """
    ok, msg = secret_guard.ensure_outside_git(config_path)
    if not ok and msg.startswith("SECURITY BLOCK"):
        raise ConfigError(msg)

    if config_path.exists():
        body = config_path.read_text(encoding="utf-8")
    elif EXAMPLE_CONFIG.exists():
        body = EXAMPLE_CONFIG.read_text(encoding="utf-8")
    else:
        body = ""

    for key, value in values.items():
        pattern = re.compile(rf"^{re.escape(key)}:.*$", re.MULTILINE)
        if pattern.search(body):
            body = pattern.sub(lambda _m, k=key, v=value: f"{k}: {v}", body)
        else:
            body = body.rstrip("\n") + f"\n{key}: {value}\n"

    config_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = config_path.with_name(f"{config_path.name}.tmp.{os.getpid()}")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(body)
    if os.name != "nt":
        os.chmod(tmp, 0o600)
    tmp.replace(config_path)


def write_refresh_token(
    config_path: Path, refresh_token: str, client_id: str | None = None, client_secret: str | None = None
) -> None:
    values = {"refresh_token": refresh_token}
    if client_id:
        values["client_id"] = client_id
    if client_secret:
        values["client_secret"] = client_secret
    write_config_values(config_path, values)


_DONE_PAGE = (
    b"<!doctype html><meta charset=utf-8><title>Authorized</title>"
    b"<p style='font:16px system-ui;margin:3em auto;max-width:28em'>Authorization received. "
    b"You can close this tab and return to the terminal.</p>"
)


class _CodeCatcher(http.server.BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802 (http.server API)
        query = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
        if "code" in query or "error" in query:
            self.server.oauth_result = {k: v[0] for k, v in query.items()}  # type: ignore[attr-defined]
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        self.wfile.write(_DONE_PAGE)

    def log_message(self, *_args: Any) -> None:
        pass


def _wait_for_code(server: http.server.HTTPServer, timeout: float) -> dict[str, str]:
    server.oauth_result = {}  # type: ignore[attr-defined]
    deadline = time.time() + timeout
    server.timeout = 1.0
    while not server.oauth_result and time.time() < deadline:  # type: ignore[attr-defined]
        server.handle_request()
    return dict(server.oauth_result)  # type: ignore[attr-defined]


def exchange_code(client_id: str, client_secret: str, code: str, verifier: str, redirect_uri: str) -> dict[str, Any]:
    payload = urllib.parse.urlencode(
        {
            "client_id": client_id,
            "client_secret": client_secret,
            "code": code,
            "code_verifier": verifier,
            "grant_type": "authorization_code",
            "redirect_uri": redirect_uri,
        }
    ).encode("utf-8")
    req = urllib.request.Request(
        TOKEN_URI, data=payload, headers={"Content-Type": "application/x-www-form-urlencoded"}, method="POST"
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        raise ConfigError(f"Token exchange failed (HTTP {exc.code}): {body[:300]}") from None


# ---------------------------------------------------------------- CLI


def cmd_doctor(args: argparse.Namespace) -> int:
    cfg = load_config(Path(args.config))
    ok, perm_msg = secret_guard.ensure_outside_git(args.config)
    _, auth_source = oauth_credentials(cfg)
    ver = detect_version(cfg, force=args.refresh_version)
    accessible = api_call(cfg, ver, "customers:listAccessibleCustomers", None, method="GET", login_customer_id="")
    report: dict[str, Any] = {
        "status": "HEALTHY" if ok else "PERMISSION_WARNING",
        "credential_isolation": perm_msg,
        "oauth_source": auth_source,
        "api_version": ver,
        "login_customer_id": pretty_cid(cfg.get("login_customer_id", ""))
        or "not set (only needed through a manager account)",
        "accessible_customers_count": len(accessible.get("resourceNames", [])),
        "accessible_customers": accessible.get("resourceNames", []),
    }
    if "developer_token" in cfg:
        report["notes"] = [
            "`developer_token` in your config is ignored (developer tokens were retired on 2026-09-09). You can "
            "delete it."
        ]
    print(json.dumps(report, indent=2))
    return 0


def cmd_auth(args: argparse.Namespace) -> int:
    config_path = Path(args.config).expanduser()
    ok, msg = secret_guard.ensure_outside_git(config_path)
    if not ok and msg.startswith("SECURITY BLOCK"):
        raise ConfigError(msg)

    cfg: dict[str, str] = {}
    if config_path.exists():
        cfg = parse_simple_yaml(config_path.read_text(encoding="utf-8"))
    from_flags = False
    if args.client_secret_file:
        client_id, client_secret = load_client_secret_file(args.client_secret_file)
        from_flags = True
    elif args.client_id and args.client_secret:
        client_id, client_secret = args.client_id, args.client_secret
        from_flags = True
    else:
        client_id, client_secret = cfg.get("client_id", ""), cfg.get("client_secret", "")
    if not client_id or not client_secret or "YOUR_" in client_id.upper():
        raise ConfigError(
            "No OAuth client found. Pass --client-secret-file <downloaded JSON> or --client-id with --client-secret, "
            "or put client_id and client_secret in the config. See `gads.py onboarding`."
        )

    verifier, challenge = pkce_pair()
    state = secrets.token_urlsafe(24)
    server = http.server.HTTPServer(("127.0.0.1", 0), _CodeCatcher)  # port 0: the OS picks a free port
    port = server.server_address[1]
    redirect_uri = f"http://127.0.0.1:{port}/"
    url = build_auth_url(client_id, redirect_uri, auth_scopes(args.ads_only), state, challenge)

    print("Authorize in your browser. If it does not open, paste this URL into one:\n", flush=True)
    print(f"  {url}\n", flush=True)
    print("If the app is unverified: Advanced -> Go to the app (unsafe).", flush=True)
    try:
        webbrowser.open(url)
    except webbrowser.Error:
        pass

    try:
        result = _wait_for_code(server, args.timeout)
    finally:
        server.server_close()
    if result.get("error"):
        raise ConfigError(f"Authorization was not granted: {result['error']}")
    if not result:
        raise ConfigError(f"No authorization received within {args.timeout:.0f} seconds.")
    if result.get("state") != state:
        raise ConfigError("State mismatch; aborting.")

    tokens = exchange_code(client_id, client_secret, result["code"], verifier, redirect_uri)
    refresh = tokens.get("refresh_token")
    if not refresh:
        raise ConfigError("Google returned no refresh_token. Run auth again and grant consent when asked.")

    if from_flags:
        write_refresh_token(config_path, str(refresh), client_id, client_secret)
    else:
        write_refresh_token(config_path, str(refresh))
    TOKEN_CACHE.unlink(missing_ok=True)

    print(f"Refresh token saved to {config_path} (mode 0600).")
    print(f"Granted scopes: {tokens.get('scope', 'unknown')}")
    print("Next: apply for Basic access if you have not (python3 gads.py onboarding), then python3 gads.py doctor")
    return 0


def cmd_accounts(args: argparse.Namespace) -> int:
    cfg = load_config(Path(args.config))
    ver = detect_version(cfg)
    mcc = digits(args.mcc or cfg.get("login_customer_id", ""))
    if not mcc:
        raise ConfigError(
            "Provide --mcc or set `login_customer_id` in ~/.google-ads.yaml (only needed through a manager account)."
        )
    rows = search_stream(
        cfg,
        ver,
        mcc,
        """
        SELECT customer_client.id, customer_client.descriptive_name,
               customer_client.manager, customer_client.status, customer_client.currency_code
        FROM customer_client
        ORDER BY customer_client.manager DESC, customer_client.descriptive_name
        """,
    )
    print(json.dumps(rows, indent=2))
    return 0


def cmd_query(args: argparse.Namespace) -> int:
    cfg = load_config(Path(args.config))
    ver = detect_version(cfg)
    rows = search_stream(
        cfg,
        ver,
        args.customer_id,
        args.gaql,
        login_customer_id=args.login_customer,
        cache_ttl=args.cache_ttl,
    )
    print(json.dumps(rows, indent=2))
    return 0


def cmd_search_terms(args: argparse.Namespace) -> int:
    cfg = load_config(Path(args.config))
    ver = detect_version(cfg)
    rows = search_stream(
        cfg,
        ver,
        args.customer_id,
        f"""
        SELECT search_term_view.search_term, campaign.name, ad_group.name,
               segments.search_term_match_type,
               metrics.impressions, metrics.clicks, metrics.cost_micros, metrics.conversions
        FROM search_term_view
        WHERE {date_clause(args.days)}
          AND metrics.impressions > 0
        ORDER BY metrics.cost_micros DESC
        LIMIT {int(args.limit)}
        """,
    )
    enriched: list[dict[str, Any]] = []
    for r in rows:
        term = r.get("searchTermView", {}).get("searchTerm", "")
        m = r.get("metrics", {})
        flags = [name for name, pat in WASTE_PATTERNS if pat.search(term)]
        enriched.append(
            {
                "search_term": term,
                "campaign": r.get("campaign", {}).get("name"),
                "ad_group": r.get("adGroup", {}).get("name"),
                "match_type": r.get("segments", {}).get("searchTermMatchType"),
                "impressions": int(m.get("impressions", 0)),
                "clicks": int(m.get("clicks", 0)),
                "cost_usd": round(int(m.get("costMicros", 0)) / 1_000_000, 2),
                "conversions": float(m.get("conversions", 0.0)),
                "waste_flags": flags,
            }
        )
    print(json.dumps(enriched, indent=2))
    return 0


def cmd_audit(args: argparse.Namespace) -> int:
    cfg = load_config(Path(args.config))
    ver = detect_version(cfg)
    report = run_deep_audit(cfg, ver, args.customer_id, days=args.days)
    print(json.dumps(report, indent=2))
    return 0


def cmd_keyword_planner(args: argparse.Namespace) -> int:
    cfg = load_config(Path(args.config))
    ver = detect_version(cfg)
    geos = [g.strip() for g in (args.geo or "2840").split(",") if g.strip()]
    seeds = [k.strip() for k in (args.keywords or "").split(",") if k.strip()]

    if args.mode == "metrics":
        if not seeds:
            raise ConfigError("--keywords is required when --mode=metrics")
        out = keyword_planner_metrics(cfg, ver, args.customer_id, seeds, geos, args.language)
    else:
        out = keyword_planner_ideas(cfg, ver, args.customer_id, seeds, args.url, geos, args.language, args.limit)
    print(json.dumps(out, indent=2))
    return 0


def cmd_mutate(args: argparse.Namespace) -> int:
    cfg = load_config(Path(args.config))
    ver = detect_version(cfg)
    raw = Path(args.ops_file).read_text(encoding="utf-8") if args.ops_file != "-" else sys.stdin.read()
    ops = json.loads(raw)
    if not isinstance(ops, list):
        raise ConfigError("Operations payload must be a JSON array of MutateOperation objects.")
    res = atomic_mutate(cfg, ver, args.customer_id, ops, apply=args.apply, partial_failure=args.partial_failure)
    print(json.dumps(res, indent=2))
    return 0


def cmd_offline_upload(args: argparse.Namespace) -> int:
    cfg = load_config(Path(args.config))
    ver = detect_version(cfg)
    leads = json.loads(Path(args.leads_file).read_text(encoding="utf-8"))
    res = upload_offline_conversions(cfg, ver, args.customer_id, leads, apply=args.apply)
    print(json.dumps(res, indent=2))
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="google-ads-skill: Google Ads and Keyword Planner CLI with rate-limit handling."
    )
    p.add_argument(
        "--config",
        default=str(DEFAULT_CONFIG_PATH),
        help="Path to the credential file (default: $GOOGLE_ADS_CONFIGURATION_FILE_PATH or ~/.google-ads.yaml)",
    )
    sub = p.add_subparsers(dest="command", required=True)

    sp_onb = sub.add_parser("onboarding", help="Print the Google Ads API access and OAuth setup steps")
    sp_onb.set_defaults(func=lambda _a: (print(ONBOARDING_GUIDE), 0)[1])

    sp_auth = sub.add_parser(
        "auth",
        help="Authorize in a browser and save the refresh token (loopback redirect + PKCE)",
        description=(
            "Installed-app OAuth on 127.0.0.1 with PKCE. Requests the adwords scope plus Search Console and GA4 read "
            "scopes unless --ads-only. Writes refresh_token to the config file (mode 0600), never prints it, and "
            "refuses "
            "a config path inside a Git work tree."
        ),
    )
    sp_auth.add_argument("--client-id")
    sp_auth.add_argument("--client-secret")
    sp_auth.add_argument("--client-secret-file", help="Downloaded OAuth client JSON (Desktop app)")
    sp_auth.add_argument("--ads-only", action="store_true", help="Request the Google Ads scope only")
    sp_auth.add_argument("--timeout", type=float, default=300.0, help="Seconds to wait for the browser (default: 300)")
    sp_auth.set_defaults(func=cmd_auth)

    sp_doc = sub.add_parser("doctor", help="Check credentials, file permissions, git isolation and API version")
    sp_doc.add_argument("--refresh-version", action="store_true")
    sp_doc.set_defaults(func=cmd_doctor)

    sp_acc = sub.add_parser("accounts", help="List client accounts under a manager account (needs a manager account)")
    sp_acc.add_argument("--mcc", help="10-digit manager customer ID (defaults to login_customer_id)")
    sp_acc.set_defaults(func=cmd_accounts)

    sp_q = sub.add_parser("query", help="Run a GAQL query with searchStream (one request, one operation)")
    sp_q.add_argument("customer_id", help="10-digit Google Ads Customer ID")
    sp_q.add_argument("gaql", help="GAQL SELECT statement")
    sp_q.add_argument(
        "--login-customer",
        default=None,
        help="Send this login-customer-id header (only for access through a manager account)",
    )
    sp_q.add_argument("--cache-ttl", type=int, default=0, help="Cache response on disk for N seconds (default: 0)")
    sp_q.set_defaults(func=cmd_query)

    sp_st = sub.add_parser("search-terms", help="Pull search terms with DIY, student and free-seeker waste flags")
    sp_st.add_argument("customer_id")
    sp_st.add_argument("--days", type=int, default=30)
    sp_st.add_argument("--limit", type=int, default=200)
    sp_st.set_defaults(func=cmd_search_terms)

    sp_aud = sub.add_parser("audit", help="Run the conversion hygiene, CPC cap and match-type audit")
    sp_aud.add_argument("customer_id")
    sp_aud.add_argument("--days", type=int, default=30)
    sp_aud.set_defaults(func=cmd_audit)

    sp_kp = sub.add_parser(
        "keyword-planner",
        help="Keyword Planner ideas or historical volume and CPC bounds (needs Basic or Standard access)",
    )
    sp_kp.add_argument("customer_id")
    sp_kp.add_argument("--mode", choices=["ideas", "metrics"], default="metrics")
    sp_kp.add_argument("--keywords", help="Comma-separated seed or target keywords")
    sp_kp.add_argument("--url", help="Optional competitor or landing page URL for idea generation")
    sp_kp.add_argument("--geo", default="2840", help="Comma-separated geoTargetConstant IDs (default: 2840 = US)")
    sp_kp.add_argument("--language", default="1000", help="languageConstant ID (default: 1000 = English)")
    sp_kp.add_argument("--limit", type=int, default=50)
    sp_kp.set_defaults(func=cmd_keyword_planner)

    sp_mut = sub.add_parser(
        "mutate",
        help="Validate (dry run) or apply atomic MutateOperations",
        description=(
            f"Always runs validateOnly first. This tool splits at {MAX_MUTATE_OPERATIONS:,} operations per request; "
            f"Google allows 10,000."
        ),
    )
    sp_mut.add_argument("customer_id")
    sp_mut.add_argument(
        "--ops-file", required=True, help="Path to JSON array of MutateOperation objects (or '-' for stdin)"
    )
    sp_mut.add_argument("--apply", action="store_true", help="Commit live after validateOnly succeeds")
    sp_mut.add_argument("--partial-failure", action="store_true")
    sp_mut.set_defaults(func=cmd_mutate)

    sp_off = sub.add_parser(
        "offline-upload",
        help="Upload GCLID and Enhanced Conversion offline leads (allowlisted projects only)",
        description=(
            "Since 2026-06-15, UploadClickConversions fails with "
            "NotAllowlistedError.CUSTOMER_NOT_ALLOWLISTED_FOR_THIS_FEATURE "
            "for Cloud projects (or legacy tokens) with no offline click upload activity between 2025-12-17 and "
            "2026-06-15. "
            "Google directs new integrations to the Data Manager API. This command still works for allowlisted "
            "projects."
        ),
    )
    sp_off.add_argument("customer_id")
    sp_off.add_argument("--leads-file", required=True, help="JSON array of offline conversion records")
    sp_off.add_argument("--apply", action="store_true", help="Upload live (default is validateOnly dry-run)")
    sp_off.set_defaults(func=cmd_offline_upload)

    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except (ConfigError, ApiError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
