# Track conversions on a landing page

Google Ads bids on what you tell it is a conversion. If the page fires the conversion on a button click instead of a confirmed lead, loses the click ID before the form, or loads the tag before consent mode is set, bidding learns from bad data. This tutorial checks a landing page, fixes it with the skill's copyable code, and confirms the result.

You need a landing page you can edit and a Google Ads conversion action for leads (its ID looks like `AW-123456789/AbCdEfGh`). Run the commands from the skill folder.

## Check the page as it is

```bash
python3 scripts/page_check.py https://www.example.com/landing
```

The checker fetches the page (public addresses only) and reports each check as pass, warn, fail or unknown, with the fix and a Google source:

| Check | What it looks for |
| --- | --- |
| `google_tag` | A Google tag (`G-`, `AW-`, `GT-`) or Tag Manager container (`GTM-`) |
| `consent_default` | A consent-mode default with all four signals, placed before the first Google tag |
| `ads_conversion_id` | A Google Ads conversion ID on the page |
| `conversion_events` | Conversion events with `send_to` and a `transaction_id` |
| `conversion_trigger` | Conversions fired inside click handlers instead of after a confirmed lead |
| `enhanced_conversions` | `user_data` set for enhanced conversions |
| `form_click_ids` | Hidden `gclid`, `gbraid` and `wbraid` fields, or a script that captures them |
| `phone_calls` | `tel:` links and a `phone_conversion_number` for call tracking |
| `loader_async` | A Google tag that doesn't block rendering |
| `first_party_tag` | The tag served from your own domain (Google tag gateway) |
| `third_party_origins` | How many other script origins load on the page |

The output also has a `cannot_see` list. A static check can't read inside a Tag Manager container, see markup built by JavaScript, or watch whether a conversion fires only on success. Those you confirm in the browser at the end.

To check a page that isn't public yet, save its HTML and run `page_check.py --html-file page.html`.

## Fix it with the template

`assets/tracking/landing-page.html` is a complete, working page. `assets/tracking/nextjs/` holds the same pieces for a Next.js App Router site. Both follow the same order, and the order matters:

1. **Consent default first.** All four signals (`ad_storage`, `analytics_storage`, `ad_user_data`, `ad_personalization`) set to denied before the Google tag loads, then updated when the visitor answers your consent banner. A default set after the tag doesn't take effect. Google's EU user consent policy applies to visitors in the EEA and the UK; the template shows how to scope the default by region.
2. **The Google tag, loaded async,** configured for GA4 and for Google Ads.
3. **Click IDs saved on arrival.** `gclid`, `gbraid` and `wbraid` are read from the landing URL into a first-party cookie, then copied into hidden form fields so they reach your server with the lead.
4. **The conversion fires after the server confirms the lead.** The form posts with `fetch`. Only a 2xx response carrying a lead ID triggers `gtag('set', 'user_data', ...)`, the Google Ads conversion with `transaction_id` set to that lead ID, and GA4's `generate_lead`. A failed submit fires nothing, and a reload doesn't fire twice.
5. **Calls are tracked.** `phone_conversion_number` lets Google swap your number for a forwarding number on paid clicks, and tap-to-call fires its own conversion.

Replace the placeholders (`G-XXXXXXXXXX`, `AW-XXXXXXXXXX`, the labels and the phone number) with your own. On Next.js, the lead endpoint `app/api/leads/route.ts` validates the input, stores the lead with its click IDs, consent and timestamp, and returns the lead ID; connect its `saveLead` stub to your database or CRM.

## Store what offline uploads need

The front end is half the loop. To send qualified leads and closed deals back to Google Ads later, every lead record must keep its click IDs, the time they were captured, the consent state and a lead ID that never changes. `assets/tracking/lead-schema.md` lists the columns. [Send offline conversions](send-offline-conversions.md) picks up from there.

## Check again and test for real

```bash
python3 scripts/page_check.py https://www.example.com/landing
```

Then confirm what a static check can't:

1. Open the page with `?gclid=test123` added to the URL and submit a test lead. The lead in your store should carry `gclid = test123`.
2. In [Tag Assistant](https://tagassistant.google.com/), check that the consent default appears before the tag and that the conversion fires once, after the success response.
3. In Google Ads, check that the conversion action's status changes from "No recent conversions" within a day.
4. Run `python3 scripts/gsuite_telemetry.py ga4-funnel --property <GA4 property ID>` after a week to see where paid visitors start the form and drop out.

Keep the page fast while you're at it. Google's Core Web Vitals targets are LCP under 2.5 seconds, INP under 200 milliseconds and CLS under 0.1. Tags are a common cause of slow interaction, so load them async and remove the ones nobody reads.

Background and sources: [conversion-tracking reference](../../skills/google-ads/references/conversion-tracking.md).
