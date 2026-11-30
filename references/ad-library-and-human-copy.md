# Ad Library Reconnaissance & Human-First Copy Architecture

> *"Good artists borrow, great artists steal."*
> Never stare at a blank cursor trying to invent 15 Google Ads headlines. Your market has already spent millions of dollars A/B testing what makes buyers click — and every winning ad is sitting in public Ad Libraries for free.

---

## 1. Free Ad Library Reconnaissance Workflow

Run the built-in deep-linker to generate your target URLs:
```bash
python3 scripts/research_vault.py ad-libraries \
  --vertical "emergency rodent control" \
  --competitors "competitor1.com,competitor2.com,competitor3.com" \
  --country US
```

### How to Read Public Ad Libraries Like an Operator

1. **Google Ads Transparency Center (`adstransparency.google.com`)**:
   - Search by **competitor domain**, not just brand name (catches DBAs and parent agencies).
   - Filter **Format = Text** to inspect exact Search RSA combinations Google is serving in your target region, then **Format = Image / Video** to inspect Demand Gen / YouTube hooks.
   - Compare **local incumbents** vs. **top-tier operators in bigger metros** (e.g., if writing ads for a roofer in Salinas, steal proven offer structures from the #1 roofer in Phoenix or Dallas — nobody in Salinas has seen that angle yet!).
2. **Meta Ad Library (`facebook.com/ads/library`) & LinkedIn Ad Library (`linkedin.com/ad-library`)**:
   - **The 60-Day Rule**: Ignore ads launched this week. Scroll straight to the bottom for ads that have been **active continuously for 60–180+ days**. Paid media buyers ruthlessy kill unprofitable ads within 14 days; an ad running for 6 months is an ATM.
   - Extract the **Offer Mechanism**, not the brand styling:
     - *Weak generic offer:* `"Contact us for a free consultation"`
     - *Stolen & upgraded mechanism:* `"Free 48-Hour Competitor SEO Teardown"` or `"Same-Day Rodent Inspection · $50 Off First Treatment"`
3. **Human Anecdotal Voice-of-Customer (VoC) Mining**:
   - Run `python3 scripts/research_vault.py mine-anecdotes --query "..."` AND read **1-star reviews of competitors** + **5-star reviews of your client** on Google Maps / Yelp / G2.
   - **1-star competitor reviews give you your Anti-Enemy Headlines**:
     - Review says: *"Locked us into a 12-month contract and just sent automated PDFs."* -> Headline (`24 chars`): `No 12-Month SEO Lock-In` + Description: `Tired of monthly PDF reports with zero leads? Work directly with senior engineers.`
   - **5-star client reviews give you your Proof Headlines**:
     - Review says: *"Showed up same day at 7pm and sealed every rat entry point."* -> Headline (`26 chars`): `Same-Day Rodent Exclusion` / `Open 24 Hours, 7 Days`.

---

## 2. The Anatomy of a Human-First 15-Headline RSA

Google assembles 3 headlines + 2 descriptions per auction. If 12 of your 15 headlines say the same thing (`"Top SEO Agency"`, `"Best SEO Company"`, `"Expert SEO Services"`), Google shows redundant wallpaper (`Top SEO Agency | Best SEO Company | Expert SEO Services`) and buyers scroll past.

Build every 15-headline RSA from **5 distinct functional buckets** (never pin a single headline to `HEADLINE_1`, which drops Google Ad Strength to `POOR`):

| Slots | Bucket | Purpose | Concrete Human Examples (`<= 30 chars`) |
| :--- | :--- | :--- | :--- |
| **1–4** | **Exact Buyer Intent** | Mirror the exact commercial `[EXACT]` search query so the buyer knows they are in the right place in `0.2s`. | `Technical & Local SEO Agency` · `Website Redesign Company` · `24/7 Emergency Rat Control` · `Termite Tenting & Fumigation` |
| **5–7** | **Hard Verifiable Proof** | Numbers a pretender cannot fake: review count, star rating, client lift, license `#`, years operating. | `5.0 Stars (482 Google Reviews)` · `631% Organic Lift in 9 Months` · `CA Licensed (SPCB #9119)` · `$120K to $6.8M Client Growth` |
| **8–10** | **Enemy / Pain Naming** | Call out the exact frustration that triggered today's search (from VoC mining). | `No 12-Month Agency Lock-In` · `Fire Reporting-Only SEO Teams` · `Stop Paying for Junk Clicks` · `Rats in Attic or Crawlspace?` |
| **11–13** | **Speed & Ownership** | Remove risk and answer *"how fast?"* and *"what do I keep?"* | `Same-Day Service Available` · `You Own Every Page & Account` · `Senior Engineers, Zero Juniors` · `Open 24 Hours, 7 Days` |
| **14–15** | **Direct Action Offer** | Concrete next step — never `"Learn More"` or `"Submit"`. | `Get a Free Growth Teardown` · `Call 24/7 or Get a Quote Now` · `10% Off First Pest Service` |

### Banned AI-Slop Vocabulary (Enforced by `research_vault.py lint-rsa`)
Never ship any headline or description containing:
`unlock`, `elevate`, `seamless`, `synergy`, `cutting-edge`, `next-gen`, `empower`, `supercharge`, `delve`, `revolutionary`, `game-changing`, `tailored solutions`, `bespoke solutions`, `holistic`, `paradigm`, `transformative`, `unleash`, or decorative em-dashes (`—`).

---

## 3. Landing Page Conversion Architecture (Why Clicks Turn Into Clients)

Even a `15%` CTR exact-match campaign produces **$0 revenue** if the landing page leaks intent:

1. **Never Send Paid Clicks to Homepage Menus, Blogs, or Free Tools**:
   - Paid visitors land on dedicated `/lp/<slug>` pages stripped of top-nav distractions (`Logo + Tracked Phone + Primary Offer CTA` only).
2. **Surface Tracked Phone Forwarding Everywhere**:
   - High-intent buyers (both emergency home services *and* $5k+/mo B2B buyers) call directly from mobile SERPs and landing headers.
   - Configure a native Google Ads `WEBSITE_CALL` conversion action (`60s` minimum call duration) and load `gtag('config', 'AW-XXXX/LABEL', { phone_conversion_number: '(XXX) XXX-XXXX' })` so Google swaps visible numbers and `tel:` links with a forwarding number on paid clicks.
3. **Gate Booking Calendars *Behind* the Lead Form (`/thank-you`)**:
   - Linking a header or hero button directly to `calendar.app.google` or `calendly.com` in a new tab sends paid traffic off your domain **before** `/api/contact` captures `gclid`, fires `conversion`, or creates a CRM record.
   - Instead: capture the lead via a fast **2-step form** (`Step 1`: Website/Name/Email -> `Step 2`: Phone/Budget/Note -> `POST /api/contact` -> fire Google Ads conversion with `transaction_id: orderId`), then immediately redirect to `/contact/thank-you` with the live booking calendar embedded right on the confirmation page!
