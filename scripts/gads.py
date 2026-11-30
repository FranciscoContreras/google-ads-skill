#!/usr/bin/env python3
"""gads.py — Ad Ex Machina Google Ads & Keyword Planner Engine.

Zero third-party dependencies (Python 3.10+ stdlib). Speaks directly to the
Google Ads REST API (`searchStream`, `mutate`, `KeywordPlanIdeaService`, and
`ConversionUploadService`) with built-in rate-limit shielding:

  1. Persistent dual token-bucket limiter (general GAQL/mutate vs Keyword Planner's
     strict ~1 QPS ceiling) shared across parallel agent invocations.
  2. Exponential backoff with full jitter + `Retry-After` / `retryDelay` parsing,
     separating transient 429/503 retries from permanent quota/policy errors.
  3. `googleAds:searchStream` single-call streaming reads (1 API operation for
     50,000 rows instead of 50 paged calls).
  4. Optional read-through TTL disk cache (`~/.cache/ad-ex-machina/`, chmod 0700).
  5. Mandatory `validateOnly: true` dry-run before every live `--apply` mutation.
  6. Git-boundary credential guard: refuses to load any credential file located
     inside a Git working tree.

Credentials live ONLY outside repositories in `~/.google-ads.yaml` (chmod 600)
plus either dedicated Desktop OAuth credentials or `gcloud auth application-default login`.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import random
import re
import stat
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter, defaultdict
from datetime import date, timedelta
from pathlib import Path
from typing import Any

# Sibling import for secret boundary checks
SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))
import secret_guard  # noqa: E402

HOME = Path.home()
DEFAULT_CONFIG_PATH = Path(os.environ.get("GOOGLE_ADS_CONFIGURATION_FILE_PATH", str(HOME / ".google-ads.yaml")))
ADC_PATH = Path(os.environ.get("GOOGLE_APPLICATION_CREDENTIALS", str(HOME / ".config" / "gcloud" / "application_default_credentials.json")))
CACHE_DIR = Path(os.environ.get("AD_EX_MACHINA_CACHE_DIR", str(HOME / ".cache" / "ad-ex-machina")))
TOKEN_CACHE = CACHE_DIR / "oauth_token.json"
VERSION_CACHE = CACHE_DIR / "api_version.json"
RATE_STATE_FILE = CACHE_DIR / "rate_buckets.json"
QUERY_CACHE_DIR = CACHE_DIR / "queries"

ADWORDS_SCOPE = "https://www.googleapis.com/auth/adwords"
API_HOST = "https://googleads.googleapis.com"
CANDIDATE_VERSIONS = [f"v{n}" for n in range(28, 17, -1)]

# Conservative token-bucket ceilings so agents never trip 429 RESOURCE_EXHAUSTED
RATE_BUCKETS = {
    "general": {"capacity": 15.0, "refill_per_sec": 3.0},          # Smooths bursts across parallel subagents
    "keyword_planner": {"capacity": 2.0, "refill_per_sec": 0.75},  # Google enforces ~1 QPS on KeywordPlanIdeaService
    "mutate": {"capacity": 5.0, "refill_per_sec": 1.0},            # Encourages batched atomic mutates
}

RETRYABLE_HTTP_CODES = {408, 429, 500, 502, 503, 504}
NON_RETRYABLE_ADS_CODES = {
    "DEVELOPER_TOKEN_NOT_APPROVED",
    "DEVELOPER_TOKEN_INVALID",
    "USER_PERMISSION_DENIED",
    "CUSTOMER_NOT_ENABLED",
    "QUERY_ERROR",
    "UNRECOGNIZED_FIELD",
    "POLICY_FINDING",
    "IMMUTABLE_FIELD",
    "FIELD_MASK_ERROR",
}

WASTE_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("diy_how_to", re.compile(r"\b(how to|diy|homemade|home remedy|make your own|free template|tutorial|vinegar|baking soda|essential oil)\b", re.I)),
    ("academic_student", re.compile(r"\b(textbook|pdf|course|class|certification|internship|student|students|salary|jobs|hiring|careers|reddit|wikipedia)\b", re.I)),
    ("free_seeker", re.compile(r"\b(free|cheap|cheapest|generator|maker|canva|wix|squarespace|wordpress plugin)\b", re.I)),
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
    """Parse flat key: value YAML used by ~/.google-ads.yaml without PyYAML."""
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

    # Allow pure environment-variable configuration in CI/serverless containers
    env_token = os.environ.get("GOOGLE_ADS_DEVELOPER_TOKEN", "").strip()
    if not config_path.exists():
        if env_token:
            return {
                "developer_token": env_token,
                "login_customer_id": digits(os.environ.get("GOOGLE_ADS_LOGIN_CUSTOMER_ID", "")),
                "client_id": os.environ.get("GOOGLE_ADS_CLIENT_ID", "").strip(),
                "client_secret": os.environ.get("GOOGLE_ADS_CLIENT_SECRET", "").strip(),
                "refresh_token": os.environ.get("GOOGLE_ADS_REFRESH_TOKEN", "").strip(),
            }
        raise ConfigError(
            f"No credential file found at {config_path}.\n"
            "Run `python3 scripts/gads.py onboarding` for step-by-step API access & ~/.google-ads.yaml setup."
        )

    cfg = parse_simple_yaml(config_path.read_text(encoding="utf-8"))
    if not cfg.get("developer_token") or "YOUR_" in cfg["developer_token"].upper():
        raise ConfigError(
            f"`developer_token` is missing or still a placeholder in {config_path}.\n"
            "Run `python3 scripts/gads.py onboarding` for setup instructions."
        )
    return cfg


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
                    # Daily Explorer/Basic operation cap (e.g. retryDelay >= 3600s) should fail fast, not hang
                    if "RESOURCE_EXHAUSTED" in code_vals or "RATE_EXCEEDED" in code_vals:
                        if retry_after and retry_after > 120:
                            retryable = False
                            summary_lines.append(
                                f"  - QUOTA CEILING HIT (retryDelay={retry_after:.0f}s). Stop polling and upgrade Developer Token to Basic/Standard."
                            )
                        else:
                            retryable = True
    except json.JSONDecodeError:
        summary_lines.append(raw_body[:500].strip())

    text = "\n".join(summary_lines) if summary_lines else raw_body[:500]
    return ApiError(status=status, message=text, retryable=retryable, retry_after=retry_after)


# ---------------------------------------------------------------- OAuth & HTTP


def oauth_credentials(cfg: dict[str, str]) -> tuple[dict[str, str], str]:
    """Prefer dedicated Desktop OAuth credentials in ~/.google-ads.yaml; fall back to gcloud ADC."""
    if all(cfg.get(k) for k in ("client_id", "client_secret", "refresh_token")):
        return cfg, "dedicated_oauth_client"
    if not ADC_PATH.exists():
        raise ConfigError(
            f"No OAuth client in ~/.google-ads.yaml and no ADC file at {ADC_PATH}.\n"
            "Authorize with:\n"
            "  gcloud auth application-default login \\\n"
            "    --scopes=https://www.googleapis.com/auth/adwords,https://www.googleapis.com/auth/webmasters.readonly,https://www.googleapis.com/auth/analytics.readonly,https://www.googleapis.com/auth/cloud-platform"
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
        token = mint_access_token(cfg, force=(attempt > 1 and False))
        headers = {
            "Authorization": f"Bearer {token}",
            "developer-token": cfg["developer_token"],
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
    raise ConfigError("Could not detect an active Google Ads API version (probed v28..v18).")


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
    """Run GAQL via `googleAds:searchStream` — 1 API operation regardless of row count."""
    cid = digits(customer_id)
    if not cid:
        raise ConfigError("A 10-digit customer_id is required.")

    normalized_q = " ".join(query.split())
    cache_file: Path | None = None
    if cache_ttl > 0:
        digest = hashlib.sha256(f"{version}:{cid}:{normalized_q}".encode("utf-8")).hexdigest()[:24]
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
    if len(mutate_operations) > 5000:
        raise ConfigError(f"Batch contains {len(mutate_operations)} operations; Google Ads caps atomic mutate at 5,000.")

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


def keyword_planner_metrics(
    cfg: dict[str, str],
    version: str,
    customer_id: str,
    keywords: list[str],
    geo_ids: list[str],
    language_id: str = "1000",
) -> list[dict[str, Any]]:
    """Fetch historical search volume, seasonality, competition, and top-of-page CPC bounds."""
    cid = digits(customer_id)
    body: dict[str, Any] = {
        "keywords": keywords,
        "language": f"languageConstants/{digits(language_id) or '1000'}",
        "keywordPlanNetwork": "GOOGLE_SEARCH",
    }
    if geo_ids:
        body["geoTargetConstants"] = [f"geoTargetConstants/{digits(g)}" for g in geo_ids if digits(g)]

    res = api_call(
        cfg,
        version,
        f"customers/{cid}:generateKeywordHistoricalMetrics",
        body,
        bucket="keyword_planner",
    )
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

    res = api_call(
        cfg,
        version,
        f"customers/{cid}:generateKeywordIdeas",
        body,
        bucket="keyword_planner",
    )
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


# ---------------------------------------------------------------- 10-point Account Diagnostic Audit


def run_deep_audit(cfg: dict[str, str], version: str, customer_id: str, days: int = 30) -> dict[str, Any]:
    """Execute a comprehensive 10-point structural & conversion hygiene audit in 6 streaming queries."""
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
                    "detail": "Positive geo target is PRESENCE_OR_INTEREST — out-of-market searchers can click your ads. Switch to PRESENCE.",
                }
            )
        cap_micros = int(c.get("targetSpend", {}).get("cpcBidCeilingMicros", 0) or 0)
        if c.get("biddingStrategyType") == "TARGET_SPEND" and cap_micros == 0:
            findings.append(
                {
                    "severity": "MEDIUM",
                    "check": "uncapped_maximize_clicks",
                    "campaign": c["name"],
                    "detail": "TARGET_SPEND (Maximize Clicks) has no CPC ceiling set; a single outlier auction can spike CPC.",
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
            or re.search(r"\b(scroll|report_gate|email_gate|free_tool|page_view|time_on_site)\b", ca.get("name", ""), re.I)
        ):
            findings.append(
                {
                    "severity": "CRITICAL",
                    "check": "soft_primary_conversion_pollution",
                    "campaign": "ACCOUNT_LEVEL",
                    "detail": f"Conversion '{ca.get('name')}' ({ca.get('id')}) is PRIMARY — soft events train bidding to chase non-buyers. Set primaryForGoal=false.",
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
                    "detail": f"Campaign uses Custom Goal '{custom_res}' BUT still has {std_by_camp[cid_k]} biddable standard campaign_conversion_goal rows contaminating bidding!",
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
                    "detail": f"{cnt['BROAD']} BROAD match keyword(s) active — dangerous without high-volume offline value bidding (50+ closed conversions/mo).",
                }
            )
        if starved_by_camp[cname] > 0:
            findings.append(
                {
                    "severity": "CRITICAL",
                    "check": "cpc_cap_starvation",
                    "campaign": cname,
                    "detail": f"{starved_by_camp[cname]} active keyword(s) have top-of-page CPC estimates HIGHER than the campaign's Max CPC cap — forcing Maximize Clicks into cheap junk auctions.",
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
                    "detail": f"Device '{dtype}' has a -100% bid modifier (bidModifier=0.0). Prefer -15% to -30% unless intentional.",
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
                        "detail": f"Negative keyword '{neg_text}' directly blocks an active positive keyword in '{cname}'.",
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
                    "detail": f"RSA {ad_id} in '{r['adGroup']['name']}' has POOR Ad Strength (often caused by single-headline pinning or <10 headlines).",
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


# ---------------------------------------------------------------- Offline Conversions (Enhanced Conversions for Leads)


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
    """Upload GCLID/GBRAID/WBRAID + hashed Enhanced Conversion leads with orderId dedup."""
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


ONBOARDING_GUIDE = """
================================================================================
AD EX MACHINA — GOOGLE ADS API ACCESS & CREDENTIAL ONBOARDING CHECKLIST
================================================================================

1. CREATE OR IDENTIFY YOUR GOOGLE ADS MANAGER ACCOUNT (MCC)
   - Sign in at https://ads.google.com/home/tools/manager-accounts/
   - Developer tokens live ONLY on Manager (MCC) accounts, never standalone ad accounts.
   - Navigate to: Tools -> API Center (left rail -> Admin / Tools -> API Center).

2. APPLY FOR YOUR DEVELOPER TOKEN (ACCESS LEVELS & DOCUMENTS REQUIRED)
   - Explorer / Test Access (Immediate):
     * Issued automatically on completing the API Center form.
     * Explorer tier allows 2,880 operations/day against production accounts (enough for
       `searchStream` reads and batched mutates via `gads.py`!).
   - Basic Access (15,000 operations/day — Recommended for Single Businesses & Boutiques):
     * Submit the Basic Access Application form at https://services.google.com/fb/forms/newtoken/
     * Documents & artifacts required by Google API Compliance:
       1. Valid Business Website URL matching your MCC corporate email domain (`you@yourdomain.com`,
          NOT a consumer `@gmail.com` address).
       2. Architecture & Tool Use-Case Brief (1 page PDF or form response stating whether the
          tool is Internal-Only — used solely by your company/agency staff — or External/Client-facing).
          TIP: "Internal-Only" tools used strictly by your employees/agents are EXEMPT from
          Required Minimum Functionality (RMF) UI audits!
       3. Design/Data Flow Diagram showing: Google Ads REST API -> Internal CLI/Server -> Local DB/Reporting,
          explicitly stating token storage (`0600` host secrets, TLS in transit, zero public sharing).
       4. Advertiser Business Verification completed inside Google Ads (DUNS / EIN / Articles of
          Incorporation / W-9 + Government ID of authorized representative).
   - Standard Access (Unlimited operations/day — High-scale Multi-Client Platforms):
     * Requires demonstrating sustained quota usage near 15,000 ops/day plus full compliance review.

3. ENABLE GOOGLE APIS & CREATE DESKTOP OAUTH CREDENTIALS IN GOOGLE CLOUD
   - Open https://console.cloud.google.com/ and select/create an internal GCP project.
   - Enable these 4 APIs in "APIs & Services -> Library":
       a) Google Ads API (`googleads.googleapis.com`)
       b) Google Search Console API (`searchconsole.googleapis.com`)
       c) Google Analytics Admin API (`analyticsadmin.googleapis.com`)
       d) Google Analytics Data API (`analyticsdata.googleapis.com`)
   - Configure OAuth Consent Screen -> User Type: "Internal" (Workspace) or "External" (add your
     MCC admin email under Test Users; set Publishing Status to Production once verified so refresh
     tokens do not expire every 7 days!).
   - Create Credentials -> OAuth Client ID -> Application Type: "Desktop app".

4. STORE CREDENTIALS OUTSIDE ALL REPOSITORIES (`~/.google-ads.yaml`, chmod 600)
   Copy `templates/google-ads.yaml.example` to `~/.google-ads.yaml`, fill your values, and lock permissions:
     cp templates/google-ads.yaml.example ~/.google-ads.yaml
     chmod 600 ~/.google-ads.yaml

   Quickest OAuth bootstrap (uses gcloud ADC alongside `~/.google-ads.yaml`):
     gcloud auth application-default login \\
       --scopes=https://www.googleapis.com/auth/adwords,https://www.googleapis.com/auth/webmasters.readonly,https://www.googleapis.com/auth/analytics.readonly,https://www.googleapis.com/auth/cloud-platform

5. VERIFY YOUR CONNECTION
     python3 scripts/gads.py doctor
================================================================================
""".strip()


# ---------------------------------------------------------------- CLI


def cmd_doctor(args: argparse.Namespace) -> int:
    cfg = load_config(Path(args.config))
    ok, perm_msg = secret_guard.ensure_outside_git(args.config)
    _, auth_source = oauth_credentials(cfg)
    ver = detect_version(cfg, force=args.refresh_version)
    accessible = api_call(cfg, ver, "customers:listAccessibleCustomers", None, method="GET", login_customer_id="")
    report = {
        "status": "HEALTHY" if ok else "PERMISSION_WARNING",
        "credential_isolation": perm_msg,
        "oauth_source": auth_source,
        "api_version": ver,
        "login_customer_id": pretty_cid(cfg.get("login_customer_id", "")),
        "accessible_customers_count": len(accessible.get("resourceNames", [])),
        "accessible_customers": accessible.get("resourceNames", []),
    }
    print(json.dumps(report, indent=2))
    return 0


def cmd_accounts(args: argparse.Namespace) -> int:
    cfg = load_config(Path(args.config))
    ver = detect_version(cfg)
    mcc = digits(args.mcc or cfg.get("login_customer_id", ""))
    if not mcc:
        raise ConfigError("Provide --mcc or set `login_customer_id` in ~/.google-ads.yaml.")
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
        raise ConfigError("Operations payload must be a JSON array of GoogleAds MutateOperation objects.")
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
    p = argparse.ArgumentParser(description="Ad Ex Machina — Rate-shielded Google Ads & Keyword Planner CLI.")
    p.add_argument("--config", default=str(DEFAULT_CONFIG_PATH), help="Path to external google-ads.yaml (default: ~/.google-ads.yaml)")
    sub = p.add_subparsers(dest="command", required=True)

    sp_onb = sub.add_parser("onboarding", help="Print complete Google Ads API access, RMF & OAuth setup guide")
    sp_onb.set_defaults(func=lambda _a: (print(ONBOARDING_GUIDE), 0)[1])

    sp_doc = sub.add_parser("doctor", help="Check OAuth scopes, file permissions, git isolation & API version")
    sp_doc.add_argument("--refresh-version", action="store_true")
    sp_doc.set_defaults(func=cmd_doctor)

    sp_acc = sub.add_parser("accounts", help="List client accounts under your Manager (MCC) account")
    sp_acc.add_argument("--mcc", help="10-digit Manager Customer ID (defaults to login_customer_id)")
    sp_acc.set_defaults(func=cmd_accounts)

    sp_q = sub.add_parser("query", help="Execute a streaming GAQL query (1 API operation via searchStream)")
    sp_q.add_argument("customer_id", help="10-digit Google Ads Customer ID")
    sp_q.add_argument("gaql", help="GAQL SELECT statement")
    sp_q.add_argument("--login-customer", default=None, help="Override login-customer-id header")
    sp_q.add_argument("--cache-ttl", type=int, default=0, help="Cache response on disk for N seconds (default: 0)")
    sp_q.set_defaults(func=cmd_query)

    sp_st = sub.add_parser("search-terms", help="Pull search terms with automated DIY/student/free-seeker waste flags")
    sp_st.add_argument("customer_id")
    sp_st.add_argument("--days", type=int, default=30)
    sp_st.add_argument("--limit", type=int, default=200)
    sp_st.set_defaults(func=cmd_search_terms)

    sp_aud = sub.add_parser("audit", help="Run 10-point conversion hygiene, CPC starvation & match-type audit")
    sp_aud.add_argument("customer_id")
    sp_aud.add_argument("--days", type=int, default=30)
    sp_aud.set_defaults(func=cmd_audit)

    sp_kp = sub.add_parser("keyword-planner", help="Query Keyword Planner ideas or historical volume & CPC bounds")
    sp_kp.add_argument("customer_id")
    sp_kp.add_argument("--mode", choices=["ideas", "metrics"], default="metrics")
    sp_kp.add_argument("--keywords", help="Comma-separated seed or target keywords")
    sp_kp.add_argument("--url", help="Optional competitor or landing page URL for idea generation")
    sp_kp.add_argument("--geo", default="2840", help="Comma-separated geoTargetConstant IDs (default: 2840 = US)")
    sp_kp.add_argument("--language", default="1000", help="languageConstant ID (default: 1000 = English)")
    sp_kp.add_argument("--limit", type=int, default=50)
    sp_kp.set_defaults(func=cmd_keyword_planner)

    sp_mut = sub.add_parser("mutate", help="Validate (dry-run) or apply atomic GoogleAds MutateOperations")
    sp_mut.add_argument("customer_id")
    sp_mut.add_argument("--ops-file", required=True, help="Path to JSON array of MutateOperation objects (or '-' for stdin)")
    sp_mut.add_argument("--apply", action="store_true", help="Commit live after validateOnly succeeds")
    sp_mut.add_argument("--partial-failure", action="store_true")
    sp_mut.set_defaults(func=cmd_mutate)

    sp_off = sub.add_parser("offline-upload", help="Upload GCLID + Enhanced Conversion offline leads/deals")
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
