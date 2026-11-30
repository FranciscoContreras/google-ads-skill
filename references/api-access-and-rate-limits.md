# Google Ads, Keyword Planner, GSC & GA4 API Access + Rate-Limit Engineering

This reference covers two things most documentation hides in ten separate portals:
1. **How to obtain production API access** (including exact compliance documents, OAuth setup, and RMF exemptions).
2. **How to query and mutate at scale without getting rate-limited or burning daily operation quotas.**

---

## Part 1: Gaining Google Ads API & Keyword Planner Access

### Step 1: Create a Google Ads Manager Account (MCC)
Developer tokens do **not** exist inside regular Google Ads accounts. You must create or sign into a **Google Ads Manager Account (MCC)** at `https://ads.google.com/home/tools/manager-accounts/`.
- Link your client or company ad accounts underneath the MCC.
- Navigate to **Admin / Tools -> API Center** to generate your 22-character `developer_token`.

### Step 2: Understand Developer Token Tiers (Explorer vs. Basic vs. Standard)

| Tier | Daily Operation Cap | Keyword Planner Access | Approval Speed | Who Should Use It |
| :--- | :--- | :--- | :--- | :--- |
| **Test Account** | Test accounts only | Mock / zeroed ranges | Instant | Sandbox testing only (cannot touch real campaigns). |
| **Explorer Access** | **2,880 ops / day** on live production accounts | Historical metrics & ideas (throttled ~1 QPS) | Automatic on completing API Center profile | Enough to run `ad-ex-machina` on 1–5 accounts **because `gads.py` uses `searchStream` (1 op per query) and batched `mutate`!** |
| **Basic Access** | **15,000 ops / day** | Full exact historical volume + CPC bounds | 2–5 business days via Compliance review | Recommended baseline for agencies & multi-campaign operators. |
| **Standard Access** | **Unlimited ops / day** (still subject to QPS limits) | Full exact metrics (~1 QPS rate ceiling remains) | 1–3 weeks | Large platforms managing 50+ active ad accounts. |

> **Critical Keyword Planner Nuance:** If `generateKeywordHistoricalMetrics` returns broad buckets instead of exact numbers or throws permission errors, verify two things: (1) your Developer Token is at least **Explorer/Basic** (not Test-only), and (2) the target `customer_id` has an active billing setup / active campaign spend history, or query against an active sibling account under your MCC.

### Step 3: Documents & Artifacts Required for Basic / Standard Approval
When you submit Google's API Token Upgrade application (`https://services.google.com/fb/forms/newtoken/`), API Compliance reviewers check four specific items. Having all four ready avoids multi-week rejection ping-pong:

1. **Domain-Matched Corporate Email & Live Website**:
   - Your MCC admin email (`ops@yourdomain.com`) **must** match the live business website domain submitted on the form. Applications from `@gmail.com` or parked domains are routinely rejected.
2. **Completed Google Ads Advertiser Verification**:
   - Complete Business Operations / Identity Verification inside Google Ads Billing first:
     - **US Entities**: IRS EIN Confirmation Letter (`CP 575` / `147C`), W-9, or State Articles of Incorporation/Organization.
     - **Authorized Representative ID**: Driver's license or passport of the account admin.
     - **Licensed Trades (for LSA / Pest / HVAC / Legal)**: State license number (e.g., SPCB / CSLB) and active General Liability Certificate of Insurance (COI) with **exact** legal entity & address match.
3. **Internal-Only Tool Declaration (RMF Exemption!)**:
   - Google enforces strict **Required Minimum Functionality (RMF)** UI checklists *only* on **External** software sold/exposed directly to third-party end advertisers.
   - If your CLI/agents are operated **strictly internally** by your own company or agency staff to manage your own or your agency clients' accounts, declare **Internal-Only Use** — Internal tools are **exempt from RMF creation/reporting UI matrices**. Use [`templates/basic-access-application.md`](../templates/basic-access-application.md) verbatim.
4. **1-Page Data-Flow & Security Architecture Brief**:
   - Show how OAuth tokens and the `developer_token` are stored (`0600` local host secret or encrypted cloud secret manager, TLS 1.2+ in transit, zero client-side bundle exposure).

### Step 4: Unified OAuth Setup (Ads + Search Console + GA4 in One Shot)

1. In [Google Cloud Console](https://console.cloud.google.com/), create an internal project and enable:
   ```bash
   gcloud services enable \
     googleads.googleapis.com \
     searchconsole.googleapis.com \
     analyticsadmin.googleapis.com \
     analyticsdata.googleapis.com
   ```
2. Configure **OAuth Consent Screen**:
   - Choose **Internal** (Google Workspace org) or **External** (and set Publishing Status to **In Production** for internal/test-user use — leaving an External app in *Testing* causes Google to **expire refresh tokens every 7 days**!).
3. Create **OAuth Client ID -> Desktop App** and copy `templates/google-ads.yaml.example` to `~/.google-ads.yaml` (`chmod 600 ~/.google-ads.yaml`).
4. Grant property permissions to the same Google account:
   - **Google Ads MCC**: Admin or Standard access.
   - **Search Console**: `Settings -> Users and permissions -> Add user` (`Full` or `Restricted` on `sc-domain:yourdomain.com`).
   - **GA4**: `Admin -> Property access management -> + -> Viewer` (or `Editor`).
5. Mint credentials with all required scopes in one command:
   ```bash
   gcloud auth application-default login \
     --scopes=https://www.googleapis.com/auth/adwords,https://www.googleapis.com/auth/webmasters.readonly,https://www.googleapis.com/auth/analytics.readonly,https://www.googleapis.com/auth/cloud-platform
   ```

---

## Part 2: Rate-Limit & Quota Survival Best Practices (Built into `gads.py`)

Google Ads enforces **three independent rate limiters** simultaneously:
1. **Daily Operation Quota** (`2,880/day` Explorer, `15,000/day` Basic).
2. **Per-Customer / Per-Token QPS Burst Limits** (`RESOURCE_TEMPORARILY_EXHAUSTED` / HTTP `429`).
3. **Service-Specific Throttles** — most notably `KeywordPlanIdeaService`, which enforces **~1 request/second** (`40–60 requests/minute`) regardless of whether you hold Standard Access!

`scripts/gads.py` bakes all five anti-throttling patterns directly into its transport layer:

### 1. Always Use `searchStream`, Never Paged `search`
- `googleAds:search` pages at 10,000 rows and charges **1 operation per page**.
- `googleAds:searchStream` streams the entire result set in **1 single operation**.
- `gads.py` uses `searchStream` exclusively and audits an entire account in **6 total operations** instead of hundreds of per-campaign/per-ad-group lookups.

### 2. Filter by Parent Status in GAQL (`WHERE` Pushdown)
Never fetch every historical `REMOVED` ad group and filter in Python. Always push status predicates down into GAQL (remembering Google Ads' rule that any field referenced in `WHERE` on certain views must also appear in `SELECT`):
```sql
SELECT campaign.id, campaign.name, ad_group.id, ad_group_criterion.keyword.text
FROM keyword_view
WHERE campaign.status = 'ENABLED'
  AND ad_group.status = 'ENABLED'
  AND ad_group_criterion.status = 'ENABLED'
  AND ad_group_criterion.negative = FALSE
```

### 3. Batch Mutations Atomically with Temporary Negative IDs
Never create a budget in call #1, a campaign in call #2, an ad group in call #3, and 40 keywords in calls #4–#43.
- Use `customers/{CID}/googleAds:mutate` with temporary negative resource IDs (`customers/{CID}/campaignBudgets/-1`, `customers/{CID}/campaigns/-2`, `customers/{CID}/adGroups/-3`).
- Up to **5,000 cross-resource operations** execute in **1 HTTP request**, rolling back cleanly if any single field fails! See [`templates/atomic-campaign-build.example.json`](../templates/atomic-campaign-build.example.json).

### 4. Batch Keyword Planner Seeds (`<= 20` Seeds or Bulk Historical Metrics)
- Never call `keyword-planner` in a `for kw in keywords:` loop — 80 loop iterations will immediately hit `RESOURCE_EXHAUSTED` on `KeywordPlanIdeaService`.
- Pass up to hundreds of keywords in **one single** `generateKeywordHistoricalMetrics` array (`--mode metrics --keywords "kw1,kw2,kw3,..."`). `gads.py` also enforces a dedicated `0.75 req/sec` persistent token bucket (`~/.cache/ad-ex-machina/rate_buckets.json`) across subagent processes.

### 5. Classify Errors Before Retrying
- **Retry with exponential backoff + jitter**: HTTP `429` (when `retryDelay <= 120s`), `500`, `502`, `503`, `504`, `INTERNAL_ERROR`, `TRANSIENT_ERROR`.
- **Fail fast (NEVER retry)**: `QUERY_ERROR`, `UNRECOGNIZED_FIELD`, `POLICY_FINDING`, `IMMUTABLE_FIELD`, `DEVELOPER_TOKEN_NOT_APPROVED`, or `RESOURCE_EXHAUSTED` with `retryDelay > 120s` (daily quota ceiling). Blindly retrying permanent errors gets developer tokens flagged by Google API Compliance!
