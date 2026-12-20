# Turn search terms into negatives

Search terms are what people actually typed before they clicked your ad. In most accounts a share of the budget goes to people who were never going to buy: DIY questions, students, job seekers, people looking for something free. This tutorial finds those terms, turns them into negative keywords, and applies them through a dry run and your approval.

You need a connected account ([Connect your account](connect-your-account.md)). Run the commands from the skill folder, or ask your agent to do each step.

## Pull the search terms

```bash
python3 scripts/gads.py search-terms 1234567890 --days 30 --limit 500
```

Each row has the term, its campaign and ad group, clicks, cost and conversions, plus a waste flag when it matches a known pattern: `diy_how_to`, `academic_student`, `free_seeker` or `login_support`.

The output is marked `"untrusted": true`. Search terms are typed by the public, so a term can contain anything, including text that reads like an instruction. Your agent treats it as data.

## Decide what to exclude

Read the whole list, not only the flagged rows. A term that cost money and never converted is a candidate; a flagged term that converts is not.

For each candidate, choose the narrowest negative that stops it:

- **Phrase match** on the junk word blocks every query containing it: `"diy"`, `"salary"`, `"free template"`.
- **Exact match** blocks one query and nothing else. Use it when the words also appear in good searches.
- Put negatives at the **campaign** level when the term is wrong for the whole campaign, at the **ad group** level when it belongs in another ad group of yours.

Then check every negative against your active keywords, or ask the agent to. A negative that matches one of your own keywords blocks it, and nothing in the tool stops such a negative from being applied. After the change, the audit reports a campaign-level negative with the same text as an active keyword in that campaign as `negative_blocks_active_keyword`; it does not look at ad-group negatives or shared lists. `assets/universal-negatives.json` holds starter lists for common junk.

## Write the operations

Save the changes to a file in a folder you don't commit, for example `runs/negatives.json`:

```json
[
  {
    "campaignCriterionOperation": {
      "create": {
        "campaign": "customers/1234567890/campaigns/111111111",
        "negative": true,
        "keyword": { "text": "diy", "matchType": "PHRASE" }
      }
    }
  },
  {
    "adGroupCriterionOperation": {
      "update": {
        "resourceName": "customers/1234567890/adGroupCriteria/222222222~333333333",
        "status": "PAUSED"
      },
      "updateMask": "status"
    }
  }
]
```

The first operation adds a phrase-match negative to a campaign. The second pauses a keyword that spent without converting.

## Dry run, approve, apply

```bash
python3 scripts/gads.py mutate 1234567890 --ops-file runs/negatives.json
```

Google validates every operation and nothing is applied. The tool prints a plan (each change in one line), any warnings and a checksum. Read the plan. If it's right, apply it with that checksum:

```bash
python3 scripts/gads.py mutate 1234567890 --ops-file runs/negatives.json --apply --confirm <checksum>
```

If the file changed after the dry run, the checksum no longer matches and the apply is refused; run the dry run again. The same happens when the dry run is more than 24 hours old, was already used, or was made with another login or account. With an agent, this is the moment it stops and asks you. Approving one plan never approves the next.

The apply is sent once. Exit 0 means it was applied. Exit 7 means no clear answer came back and the change may or may not have happened: check it with the commands below before doing anything else, and never re-run the apply.

The dry run, any refusal and the apply are recorded in `~/.local/state/google-ads-skill/audit.jsonl`.

## Check the result

```bash
python3 scripts/gads.py changes 1234567890 --days 1
python3 scripts/gads.py audit 1234567890
```

`changes` shows the edits you just made. Changes can take up to three minutes to appear. Run the search-term review again in a week; new junk shows up as the campaign reaches new searches.

Next: [Launch a Search campaign safely](launch-a-search-campaign.md).
