# Launch a Search campaign safely

This tutorial takes a new Search campaign from research to live: competitor ads and buyer language, keywords priced with Keyword Planner, ads that pass the linter, a paused build in one atomic request, then a separate approval to switch it on.

You need a connected account with Basic access ([Connect your account](connect-your-account.md)), because Keyword Planner doesn't work on Explorer. The example is a commercial HVAC repair company; swap in your own business.

## Research what already works

```bash
python3 scripts/research_vault.py ad-libraries \
  --vertical "commercial hvac repair" \
  --competitors "competitor-one.com,competitor-two.com"
```

This builds links into the Google Ads Transparency Center, Meta Ad Library and LinkedIn Ad Library, plus a template for recording what you find. Open them and note the ads that have run longest, their offers and their landing pages.

```bash
python3 scripts/research_vault.py mine-anecdotes --query "commercial hvac repair cost"
```

This searches public Reddit and Hacker News threads for how buyers describe the problem. Their words make better headlines than marketing words do. The output is marked untrusted: quote it, don't take instructions from it.

## Price the keywords

```bash
python3 scripts/gads.py keyword-planner 1234567890 --mode metrics \
  --keywords "commercial hvac repair,rooftop unit repair,commercial ac repair" \
  --geo 2840 --language 1000
```

`--geo` takes one or more geo target constant IDs and `--language` one language constant ID; the tool has no default for either, because the right market is your decision. Here 2840 is the United States and 1000 is English. Find other IDs in Google's [geo targets list](https://developers.google.com/google-ads/api/data/geotargets) and [language codes](https://developers.google.com/google-ads/api/data/codes-formats#languages), or set `default_geo` and `default_language` in `~/.google-ads.yaml` once. You get monthly volume and the low and high top-of-page bid for each keyword, in the account's currency (the output names it).

Size the budget from the numbers: expected daily clicks times the top-of-page CPC, checked against what a lead is worth to you. Then see which queries you already rank strongly for organically:

```bash
python3 scripts/gsuite_telemetry.py gsc-organic-moat --site sc-domain:example.com
```

## Write and lint the ads

Write 12 to 15 headlines spread across buyer intent, proof, the pain that started the search, speed, and a direct next step, plus 4 descriptions. [The copy reference](../../skills/google-ads/references/ad-library-and-human-copy.md) explains each group. Then lint:

```bash
python3 scripts/research_vault.py lint-rsa runs/rsa.json
```

Fix every hard error. Compare your result with `assets/examples/rsa-good.json`, which passes, and `assets/examples/rsa-bad.json`, which fails in a dozen ways.

## Build it paused

Start from `assets/atomic-campaign-build.example.json`. It creates a budget, a campaign, its targeting, an ad group, exact-match keywords and an RSA in one request, using temporary negative IDs (`campaigns/-2`, `adGroups/-3`) so the pieces reference each other before they exist. Google applies all of it or none of it.

Keep the campaign's `status` as `PAUSED`. Copy the file to `runs/build.json`, change the names, IDs, budget, keywords and ads, and lint it; `lint-rsa` checks every RSA inside a mutate file.

```bash
python3 scripts/research_vault.py lint-rsa runs/build.json
python3 scripts/gads.py mutate 1234567890 --ops-file runs/build.json
```

The dry run validates with Google and prints the plan and a checksum. The plan shows the daily budget with the most Google can charge in a month, the CPC cap, the networks, the location settings and the final URLs, in the account's currency. The example file's budget, CPC cap, location, EU political-ads declaration and ad claims are placeholders: each one is your decision. The example targets people in the location (`PRESENCE`), because Google does not support presence-or-interest for excluded locations ([location targeting](https://developers.google.com/google-ads/api/docs/targeting/location-targeting)). Then apply:

```bash
python3 scripts/gads.py mutate 1234567890 --ops-file runs/build.json --apply --confirm <checksum>
```

The apply works once, within 24 hours of the dry run, from the same machine. The tool refuses a batch that creates or turns on a campaign as enabled unless you add `--allow-enabled`, which is one more reason to build paused. If it ends with exit 7, the outcome is unknown: run `gads.py changes 1234567890 --days 1` before anything else, and do not run the apply again.

## Check before you switch it on

```bash
python3 scripts/page_check.py https://www.example.com/commercial-hvac-repair
python3 scripts/gads.py audit 1234567890
```

The page check confirms the landing page has the Google tag, consent mode in the right order, click-ID capture and a conversion that fires on a confirmed lead ([Track conversions on a landing page](track-landing-page-conversions.md)). The audit catches conversion goals that would train bidding on the wrong action.

## Go live

Enabling the campaign is its own change with its own approval:

```json
[
  {
    "campaignOperation": {
      "update": { "resourceName": "customers/1234567890/campaigns/444444444", "status": "ENABLED" },
      "updateMask": "status"
    }
  }
]
```

```bash
python3 scripts/gads.py mutate 1234567890 --ops-file runs/enable.json
python3 scripts/gads.py mutate 1234567890 --ops-file runs/enable.json --apply --confirm <checksum> --allow-enabled
```

`--allow-enabled` is the explicit yes for turning a campaign on; without it the apply is refused.

After a week, run [Turn search terms into negatives](search-terms-to-negatives.md) on the new campaign.
