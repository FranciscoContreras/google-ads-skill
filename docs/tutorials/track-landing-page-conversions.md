# Track conversions on a landing page

Google Ads bids on what you tell it is a conversion. If the page fires the conversion on a button click instead of a confirmed lead, loses the click ID before the form, or loads the tag before consent mode is set, bidding learns from bad data. This tutorial checks a landing page, fixes it with the skill's copyable code, and confirms the result.

You need a landing page you can edit and a Google Ads conversion action for leads (its ID looks like `AW-123456789/AbCdEfGh`). Run the commands from the skill folder.

## Check the page as it is

```bash
python3 scripts/page_check.py https://www.example.com/landing
```

The checker fetches the page (public addresses only) and reports each check as pass, warn, fail, unknown or not applicable, with the fix and a Google source:

| Check | What it looks for |
| --- | --- |
| `http_status` | The page answers with a working status. A 404 or 500 fails the whole run, however good the tags are; a redirect chain is a warning |
| `google_tag` | A Google tag (`G-`, `AW-`, `GT-`) or Tag Manager container (`GTM-`), outside HTML comments |
| `consent_default` | A consent-mode default with all four signals, placed before the first Google tag |
| `ads_conversion_id` | A Google Ads conversion ID on the page |
| `conversion_events` | Conversion events with `send_to` and a `transaction_id` |
| `conversion_trigger` | Conversions fired inside click handlers instead of after a confirmed lead |
| `enhanced_conversions` | `user_data` set for enhanced conversions |
| `form_click_ids` | Hidden `gclid`, `gbraid` and `wbraid` fields on every form, and a script that fills them |
| `phone_calls` | `tel:` links and a `phone_conversion_number` for call tracking |
| `loader_async` | A Google tag that doesn't block rendering |
| `first_party_tag` | The tag served from your own domain (Google tag gateway) |
| `third_party_origins` | How many other script origins load on the page |

The output also has a `cannot_see` list. A static check can't read inside a Tag Manager container, see markup built by JavaScript, or watch whether a conversion fires only on success. Those you confirm in the browser at the end.

To check a page that isn't public yet, save its HTML and run `page_check.py --html-file page.html`. A saved file has no HTTP status, so `http_status` reports not applicable.

## Fix it with the template

`assets/tracking/landing-page.html` is a complete, working page. `assets/tracking/nextjs/` holds the same pieces for a Next.js App Router site. Both follow the same order, and the order matters:

1. **Consent default first.** All four signals (`ad_storage`, `analytics_storage`, `ad_user_data`, `ad_personalization`) set to denied before the Google tag loads. Your consent banner then calls `applyConsent({ ad_storage, analytics_storage, ad_user_data, ad_personalization })` with true or false for each. A default set after the tag doesn't take effect. Google's EU user consent policy applies to visitors in the EEA and the UK; the template shows how to scope the default by region. If you grant by default outside a region, call `applyConsent` for those visitors too, because the template's own code follows `applyConsent`, not the region default.
2. **The Google tag, loaded async,** configured for GA4 and for Google Ads.
3. **One attribution snapshot per page view.** When the page loads, `gclid`, `gbraid` and `wbraid` are read from the URL, with the time they arrived and the landing URL (its path plus campaign parameters only). That snapshot is what the form sends, so a click in another tab can't swap itself into this lead. The IDs are saved to first-party cookies only once `ad_storage` is granted; before that they stay in memory and still go with the lead, together with the consent state.
4. **The conversion fires after the server confirms the lead.** The form posts JSON with `fetch`. Only a 2xx response whose `id` is a real value (a non-empty string or a number) triggers the conversion: `gtag('set', 'user_data', ...)` when `ad_user_data` is granted, the Google Ads conversion with `transaction_id` set to that lead ID, and GA4's `generate_lead`. Anything else, including `{"id": null}`, fires nothing and lets the visitor try again. After a confirmed lead the form can't be sent twice, and a reload doesn't fire twice.
5. **Tracking can't cost you the lead.** A broken cookie, blocked storage or a missing Google tag doesn't stop the request, and once your server confirms the lead the visitor sees the thank-you message even if a tracking call fails.

Replace the placeholders (`G-XXXXXXXXXX`, `AW-XXXXXXXXXX`, the labels and the phone number) with your own. Then decide the settings, which are all off or empty until you set them:

| Setting | HTML template | Next.js (`lib/gtag.ts`) | What it does |
| --- | --- | --- | --- |
| Phone country code | `PHONE_COUNTRY_CODE` | `PHONE_COUNTRY_CODE` | Lets a number typed without `+` (for example `020 7946 0958` with `'44'`) be used for enhanced conversions. Left empty, such a number still reaches your server with the lead but isn't sent to Google. Only the countries in `PHONE_RULES` are read, and only when the number has one valid reading; the same table is in `scripts/gads.py`, so the browser and your later uploads agree. |
| Calls from the website | `CALL_TRACKING` | `CALL_CONVERSION`, `PHONE_CONVERSION_NUMBER` | Swaps your number for a Google forwarding number on paid clicks and counts calls that last the minimum length set in Google Ads. The number must match the one on the page exactly. |
| Clicks on the phone number | `CALL_CLICK_TRACKING` | `CALL_CLICK_CONVERSION` | Counts taps on the `tel:` link. A tap isn't a call; Google counts these separately. |

### Notes on the Next.js files

- `app/layout.tsx` sets the consent default before the tag and mounts `AttributionCapture`, which takes the snapshot on whichever page the visitor lands on. Keep it in the root layout, or a visitor who lands on one page and moves to the form loses the click ID.
- `components/LeadForm.tsx` sends the click IDs from the snapshot, not from hidden fields. The code that sends them is in the JavaScript bundle, which `page_check.py` doesn't read, so a page built from it doesn't pass `form_click_ids`; confirm it with the `?gclid=test123` lead below instead. The form renders with `method="post"` and keeps the Send button disabled until React has hydrated. Before hydration a click or the Enter key does nothing, so the browser can never fall back to a GET that puts the visitor's name, email and phone in the URL. A visitor who fills the form before hydration finishes only has to press Send once it's enabled.
- `app/api/leads/route.ts` validates the input and stores the lead with its click IDs, consent and timestamp, then returns the lead ID. It accepts JSON only. Click IDs, the timestamp, the landing URL or a phone number that are too long or malformed are dropped and listed in `dropped_fields`, never shortened into a different value, and the lead is still saved. Connect its `saveLead` stub to your database or CRM; until you do, every submit fails loudly. If your CRM or automation tool accepts a webhook, set `LEAD_WEBHOOK_URL` (HTTPS only) and `LEAD_WEBHOOK_SECRET` (at least 16 visible characters with no spaces, sent as `Authorization: Bearer`) instead: `lib/lead-forwarder.ts` posts the lead record as JSON and treats the lead as saved only when the reply is a 2xx of at most 64 KB with JSON carrying an `id` of up to 200 printable characters. Any other answer, or no answer within 10 seconds, fails the submit, and the forwarder never logs the lead.

## Store what offline uploads need

The front end is half the loop. To send qualified leads and closed deals back to Google Ads later, every lead record must keep its click IDs, the time they were captured, the consent state and a lead ID that never changes. `assets/tracking/lead-schema.md` lists the columns. [Send offline conversions](send-offline-conversions.md) picks up from there.

## Check again and test for real

```bash
python3 scripts/page_check.py https://www.example.com/landing
```

Then confirm what a static check can't:

1. Open the page with `?gclid=test123` added to the URL and submit a test lead. The lead in your store should carry `gclid = test123`, a `click_captured_at` time and the consent state. Try it once without accepting the banner (no click-ID cookie is written, the lead still carries the ID) and once after accepting.
2. In [Tag Assistant](https://tagassistant.google.com/), check that the consent default appears before the tag and that the conversion fires once, after the success response.
3. In Google Ads, check that the conversion action's status changes from "No recent conversions" within a day.
4. Run `python3 scripts/gsuite_telemetry.py ga4-funnel --property <GA4 property ID>` after a week to see where paid visitors start the form and drop out.

Keep the page fast while you're at it. Google's Core Web Vitals targets are LCP under 2.5 seconds, INP under 200 milliseconds and CLS under 0.1. Tags are a common cause of slow interaction, so load them async and remove the ones nobody reads.

Background and sources: [conversion-tracking reference](../../skills/google-ads/references/conversion-tracking.md).
