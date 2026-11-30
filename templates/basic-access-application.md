# Google Ads API — Basic Access Application Template (Internal-Only / RMF-Exempt)

Use this template when completing `https://services.google.com/fb/forms/newtoken/` inside your Manager Account (MCC). Adapt bracketed fields (`[COMPANY NAME]`, `https://www.example.com`) to your verified legal entity.

---

## 1. Pre-Submission Checklist
- [ ] Logged into MCC using corporate domain email (`ops@example.com`) matching your live website (`https://www.example.com`).
- [ ] Google Ads Advertiser Business Verification (`Billing -> Advertiser verification`) marked **Verified** (EIN/Incorporation + Authorized Rep ID).
- [ ] API Contact Email in `Tools -> API Center` monitored daily (Google API Compliance replies from `googleadsapi-compliance` on the `google.com` domain and closes tickets after 7 days of silence).

---

## 2. Form Field Answers (Internal Tool / Agency Use)

**Who will have access to your tool?**
> Internal employees and authorized contractors of `[COMPANY NAME]` only. No external clients or third parties log into or directly operate the API software. *(Note: Internal-only tools are exempt from Required Minimum Functionality [RMF] UI matrices.)*

**Describe your company's business model and how you use Google Ads:**
> `[COMPANY NAME]` (`https://www.example.com`) manages Google Search and Local Services acquisition campaigns under our Manager Account (MCC). We use the Google Ads REST API internally to audit conversion tracking health, research keyword search volumes and CPC benchmarks via `KeywordPlanIdeaService`, inspect search-term reports for negative-keyword hygiene, validate Responsive Search Ads via `validateOnly` dry-runs, and upload CRM-verified offline lead conversions (`ConversionUploadService`).

**Why is Explorer Access (2,880 operations/day) insufficient, or why are you requesting Basic Access (15,000 operations/day)?**
> Automated daily diagnostics, multi-geo Keyword Planner research, search-term negative hygiene, and scheduled offline CRM conversion uploads across our managed campaigns require reliable headroom above Explorer's 2,880 daily operation cap without risking mid-day throttling.

**How do you protect API credentials and comply with rate limits?**
> 1. Credentials (`developer_token` and OAuth 2.0 refresh tokens) are stored exclusively outside source control in `0600`-permissioned host secret files / encrypted secret storage and transmitted strictly over HTTPS (TLS 1.2+).
> 2. All reporting queries use `googleAds:searchStream` to minimize request volume, all mutations run `validateOnly: true` before execution, and a persistent token-bucket rate limiter with exponential backoff + jitter enforces per-service QPS limits and fails fast on non-retryable errors.

---

## 3. Data-Flow Architecture Diagram (Attach as 1-Page PDF if Requested)

```text
+-------------------------------------------------------------------+
|                 AUTHORIZED INTERNAL OPERATOR                      |
|             ([COMPANY NAME] Staff Workstation / CI)               |
+---------------------------------+---------------------------------+
                                  |
                                  | Reads 0600 External Host Secret
                                  | (~/.google-ads.yaml + OAuth 2.0)
                                  v
+-------------------------------------------------------------------+
|             INTERNAL CLI ENGINE (Python Stdlib HTTPS)             |
|  • Persistent Token-Bucket Rate Limiter & Jittered Backoff        |
|  • Streaming Reads (`googleAds:searchStream`)                     |
|  • Mandatory `validateOnly: true` Dry-Run Gate                    |
+----------------+---------------------------------+----------------+
                 | TLS 1.3                         | TLS 1.3
                 v                                 v
+--------------------------------+ +--------------------------------+
|   GOOGLE ADS API (v18..v27+)   | |    INTERNAL CRM / ANALYTICS    |
| • GoogleAdsService             | | • GA4 & Search Console Read    |
| • KeywordPlanIdeaService       | | • GCLID + SHA-256 Enhanced     |
| • ConversionUploadService      | |   Offline Lead Verification    |
+--------------------------------+ +--------------------------------+
```
