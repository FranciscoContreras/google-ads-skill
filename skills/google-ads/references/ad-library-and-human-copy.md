# Ad Library Research and Human-First Copy

Do not stare at a blank cursor trying to invent 15 headlines. Your market has already tested what makes buyers click, and the winning ads sit in public ad libraries for free. Study them, then write something better and more specific.

## Ad library research

Generate the target URLs:
```bash
python3 scripts/research_vault.py ad-libraries \
  --vertical "commercial hvac repair" \
  --competitors "competitor-one.com,competitor-two.com,competitor-three.com" \
  --country US
```

How to read the libraries:

1. **Google Ads Transparency Center** (`adstransparency.google.com`):
   - Search by competitor domain, not just brand name; that catches DBAs and parent companies.
   - Filter Format = Text to see the Search ads served in your region, then Image or Video for Demand Gen and YouTube hooks.
   - Compare local incumbents with strong operators in bigger markets. If you write ads for a roofer in a mid-size city, study the offer structures of the best roofer in a larger metro; few local competitors will have seen that angle.
2. **Meta Ad Library** (`facebook.com/ads/library`) and **LinkedIn Ad Library** (`linkedin.com/ad-library`):
   - Rule of thumb, not a Google rule: ignore ads launched this week and look at ads that have been active for 60 days or more. Advertisers tend to stop unprofitable ads quickly, so long-running ads are more likely to be profitable.
   - Record the offer mechanism, not the styling. A weak offer is "Contact us for a free consultation". A stronger one is "Free 48-Hour Competitor Teardown" or "Same-Day Inspection, $50 Off First Visit".
3. **Buyer language:**
   - Run `python3 scripts/research_vault.py mine-anecdotes --query "..."` and read one-star reviews of competitors and five-star reviews of your own client on Google Maps, Yelp or G2.
   - A one-star review such as "Locked us into a 12-month contract and just sent automated PDFs" becomes the headline `No 12-Month SEO Lock-In` (23 characters) and a description such as `Tired of monthly PDF reports with zero leads? Work directly with senior engineers.`
   - A five-star review such as "Showed up the same day at 7pm and fixed it" becomes proof headlines such as `Same-Day Service Available` or `Open 24 Hours, 7 Days`.

## Anatomy of a 15-headline RSA

Google assembles up to 3 headlines and 2 descriptions per auction. If 12 of your 15 headlines say the same thing ("Top SEO Agency", "Best SEO Company", "Expert SEO Services"), the combinations read as repetition and buyers scroll past.

Build the set from five distinct buckets. Avoid pinning a single headline to `HEADLINE_1`: pinning one headline cuts the combinations Google can test and usually lowers ad strength.

| Slots | Bucket | Purpose | Examples (30 characters or fewer) |
| :--- | :--- | :--- | :--- |
| 1 to 4 | Exact buyer intent | Mirror the exact commercial search so the buyer knows they are in the right place. | `Commercial HVAC Repair` / `Website Redesign Company` / `24/7 Emergency Plumber` |
| 5 to 7 | Verifiable proof | Numbers a pretender cannot fake: review count, rating, license number, years operating. Use only figures you can document. | `4.9 Stars, 300+ Reviews` / `Licensed & Insured` / `Serving Since 2009` |
| 8 to 10 | Pain naming | Name the frustration that triggered today's search, taken from buyer language. | `No 12-Month Lock-In` / `Stop Paying for Junk Clicks` / `Leaking Roof? We Come Today` |
| 11 to 13 | Speed and ownership | Remove risk; answer "how fast?" and "what do I keep?" | `Same-Day Service Available` / `You Own Every Page & Account` / `Open 24 Hours, 7 Days` |
| 14 to 15 | Direct action | A concrete next step, never "Learn More" or "Submit". | `Get a Free Growth Teardown` / `Call 24/7 or Get a Quote` |

### Buzzwords the linter rejects

`research_vault.py lint-rsa` rejects these in headlines and descriptions: `unlock`, `elevate`, `seamless`, `seamlessly`, `synergy`, `cutting-edge`, `next-gen`, `next-generation`, `empower`, `empowering`, `supercharge`, `turbocharge`, `delve`, `tapestry`, `revolutionary`, `game-changing`, `game changer`, `tailored solutions`, `bespoke solutions`, `holistic`, `paradigm`, `leverage`, `transformative`, `unleash`. It also warns about em-dashes, which spend scarce character width.

The linter accepts one RSA spec, a list of specs, or a mutate-operations file; see `assets/examples/rsa-good.json` and `rsa-bad.json`.

## Landing page conversion basics

A high click-through rate still produces no revenue if the landing page leaks intent.

1. **Send paid clicks to a dedicated landing page**, not a homepage menu, a blog post or a free tool. Strip the navigation down to logo, tracked phone number and the primary call to action.
2. **Show a tracked phone number.** Many high-intent buyers call from the search results page. Configure a Google Ads call conversion (a minimum call duration of 60 seconds is a common choice) and Google's call-forwarding number swap so the visible number and `tel:` links change on paid clicks.
3. **Put scheduling after the lead form.** A hero button that links straight to an external calendar sends paid traffic off your domain before the lead form endpoint captures `gclid`, fires the conversion or creates a CRM record. Capture the lead with a short form (a two-step form is one option: name and email first, then phone and a note), fire the Google Ads conversion with `transaction_id` set to the order ID, then redirect to a post-conversion page that embeds the booking calendar.
