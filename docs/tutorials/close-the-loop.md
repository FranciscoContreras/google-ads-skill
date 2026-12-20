# Close the loop

Bidding learns from what you tell it. If Google only hears about form fills, it finds more form fills; if it hears which leads became qualified and which became customers, it finds more of those. This tutorial sets up `feedback.py` for a fictional kitchen fitter, Harbour Kitchens, so their CRM's lead stages reach Google Ads every day, with a person approving each send.

You need landing pages that save click IDs and consent with each lead ([Track conversions on a landing page](track-landing-page-conversions.md)), a connected account with the Data Manager scope ([Connect your account](connect-your-account.md), [Send offline conversions](send-offline-conversions.md)), and Python 3.11. Run the commands from the skill folder.

## The business and its data

Harbour Kitchens takes enquiries through a landing page. Their CRM exports a CSV every night to `exports/leads-2026-12-19.csv`, with one row each time a lead changes stage:

| Lead ID | Stage | Stage changed at | gclid | click_captured_at | Email | Deal value | Currency | consent_ad_user_data | consent_ad_personalization |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| HK-1001 | Survey booked | 2026-12-02T10:15:00+00:00 | Cj0KCQiA-example-1001 | 2026-11-30T19:02:00+00:00 | jo@example.com | | | GRANTED | GRANTED |
| HK-1001 | Won | 2026-12-16T16:40:00+00:00 | Cj0KCQiA-example-1001 | 2026-11-30T19:02:00+00:00 | jo@example.com | 8400 | GBP | GRANTED | GRANTED |
| HK-1002 | Survey booked | 2026-12-05T09:00:00+00:00 | | | sam@example.com | | | GRANTED | DENIED |

They have two conversion actions in Google Ads, both with the conversion source "Website (Import from clicks)": "Survey booked" (ID `555`) and "Kitchen sold" (ID `556`). Their account is `123-456-7890`.

## Write the mapping

```
python3 scripts/feedback.py init --output feedback.toml
```

They open `feedback.toml` and replace the placeholders:

```toml
version = 1

[accounts]
operating_account = "123-456-7890"
login_account = ""

[export]
path = "exports/leads-*.csv"
format = "csv"
shape = "history"

[columns]
lead_id = "Lead ID"
stage = "Stage"
stage_time = "Stage changed at"
gclid = "gclid"
click_time = "click_captured_at"
email = "Email"
value = "Deal value"
currency = "Currency"
consent_ad_user_data = "consent_ad_user_data"
consent_ad_personalization = "consent_ad_personalization"

[defaults]
event_source = "WEB"

[stages.survey]
match = ["Survey booked"]
conversion_action_id = "555"
value = "none"

[stages.won]
match = ["Won", "Closed won"]
conversion_action_id = "556"
value = "column"
```

The stage keys `survey` and `won` become part of each transaction id (`HK-1001:won`), so they stay as they are from now on. Renaming the CRM's own labels is fine: add the new label to `match`.

## Check the setup

```
python3 scripts/feedback.py setup --config feedback.toml --online
```

Every check should say `pass`, apart from `enhanced_conversions_for_leads`, which is always `unknown` because the tool doesn't read it; they confirm it under Goals > Settings > Enhanced conversions in Google Ads. An `action_required` line comes with its fix: a column name that is not in the export, a conversion action whose source is not "Website (Import from clicks)", customer data terms not yet accepted. `setup` prints no text from the export: columns they have not mapped are only counted. While mapping, `setup --config feedback.toml --list-columns` shows their names, marked as text from the export.

## The first plan

```
python3 scripts/feedback.py plan --config feedback.toml
```

The plan exits 8: ready, waiting for confirmation. It shows, per stage, what is new and what was skipped, how many rows carry a click id, email or phone, and why any row was rejected. Under `values` it shows, for the won stage in GBP, how many deals, their total, and the smallest, median and largest value; a largest value more than 100 times the median would be flagged. Here, both of HK-1001's stages are new. HK-1002's survey is new too: it has no click id but has an email, and its ad user data consent is granted. The output ends with the send command and the plan checksum.

Because this is the first plan, `history` shows `first_run: true` and the path of the state file, and the plan warns that no send history exists for the account, so every stage will be sent as new and anything uploaded before by other means would be duplicated. Nothing was uploaded before, so they go on. The state file is the record of what was sent: they add it to their backups.

They read it together with whoever owns the account, values first. The plan stays valid for 24 hours.

## Send

```
python3 scripts/feedback.py send --config feedback.toml --confirm <plan checksum>
```

`send` checks that the export, the mapping and every batch are still exactly what was planned, then sends one batch per conversion action. "Received" in the result means Google accepted the upload, not that it has been processed.

## Every day after that

```
python3 scripts/feedback.py schedule --config feedback.toml
```

This prints a daily job for their computer and the commands to install and remove it. On a Mac the output has one file, a launchd job: they save its `content` to the printed `path`, then run the `install` commands. On Linux there are two systemd files, and on Windows one wrapper file, saved the same way. Nothing is installed until they do. Each morning the job plans whatever changed overnight and writes the result to the log. On a quiet day the log has a single line saying nothing is new. When there is a plan, they review it and send it as above. Nothing is ever sent without someone confirming it.

Once a week:

```
python3 scripts/feedback.py status --config feedback.toml --online
```

This shows what Google has processed, what is still processing and what failed, for every request not yet final, however old. Failed records come back as held items, each with Google's reason. It also lists rejected rows and changed values from the current export.

## When something goes wrong

| Exit | What it means | What Harbour Kitchens does |
| --- | --- | --- |
| 0 | Sent, or nothing new | Nothing |
| 2 | Refused before anything was sent: a config error, an export that changed since the plan, a plan older than 24 hours, a wrong checksum, or another run in progress | Read the message, fix the config if needed, and run `plan` again |
| 3, 4, 5 | Google's API refused, quota ran out, or sign-in failed | Follow the message; `gads.py auth` fixes a missing Data Manager scope |
| 6 | Some batches were received, a later one failed | Fix the cause in the output, then plan again; the received ones are not sent twice |
| 7 | One batch's outcome is unknown | Check the conversion action in Google Ads, then record what they found with `feedback.py resolve --config feedback.toml --as received HK-1001:won`, or `--as new` if it is not there. Never resend blindly |
| 8 | A plan is ready | Review and send |

Two things come up later. A deal value changes in the CRM after it was sent: the plan reports it as changed and does not send it, because Google would overwrite the recorded value. A lead's stage time is earlier than its click: the row is rejected with that reason, which usually means a time zone is missing from the export.
