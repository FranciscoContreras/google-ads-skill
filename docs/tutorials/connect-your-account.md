# Connect your account

By the end of this tutorial your agent can read your Google Ads account, and you'll have run a first audit that changes nothing. Allow about fifteen minutes, plus Google's approval for production access.

You need a Google account with access to the Google Ads account you want to manage, Python 3.11 or newer, and the skill installed (see the [README](../../README.md#install)). Run the commands from the skill folder: `skills/google-ads/` in a clone, or wherever your agent installed it.

## Create a Google Cloud project

Access to the Google Ads API belongs to a Google Cloud project, the one that owns your OAuth client. Google sunset developer tokens on September 9, 2026: one that is sent is ignored, Google plans to reject them in a future API version, and this tool never sends one. So there is nothing to request in the Google Ads interface, and you don't need a manager account.

1. Open [Google Cloud Console](https://console.cloud.google.com/) and create a project, or pick one you already use.
2. Go to **APIs & Services → Library**, search for **Google Ads API** and enable it.
3. If you will send offline conversions or use the feedback loop, enable the **Data Manager API**. If you want Search Console and GA4 checks, enable the **Search Console API**, **Google Analytics Admin API** and **Google Analytics Data API** as well. With the gcloud CLI, all of them at once:

   ```bash
   gcloud services enable googleads.googleapis.com datamanager.googleapis.com \
     searchconsole.googleapis.com analyticsadmin.googleapis.com analyticsdata.googleapis.com
   ```

Enabling the API gives the project **Test** access, which only works on test accounts. You'll apply for production access below.

## Create the OAuth client

1. Go to **APIs & Services → OAuth consent screen** and set the publishing status to **In production**. For an External app in Testing, Google's refresh tokens expire after 7 days ([Google: refresh token expiration](https://developers.google.com/identity/protocols/oauth2#expiration)), which would silently break the skill a week from now.
2. Go to **APIs & Services → Credentials → Create credentials → OAuth client ID**, choose **Desktop app**, and download the JSON file.

## Authorize

```bash
python3 scripts/gads.py auth --client-secret-file ~/Downloads/client_secret_XXXX.json
```

A browser opens on Google's consent page. If Google warns that the app isn't verified, that's your own app: choose **Advanced → Go to (your app)**. When you approve, the browser sends the code back to a temporary address on your machine (`127.0.0.1`), and the tool saves the refresh token to `~/.google-ads.yaml` with permissions 0600. It never prints the token, and it refuses to write the file inside a git repository.

By default one token covers Google Ads, read-only Search Console and GA4, and the Data Manager API for conversion uploads. Add `--ads-only` to request Google Ads alone.

## Apply for Basic access

Open the [Google Ads API Overview page](https://console.cloud.google.com/google/ads-apis/overview) in Cloud Console and apply for **Basic** access.

| Level | Daily operations | What it allows |
| --- | --- | --- |
| Test | Test accounts only | What you have after enabling the API |
| Explorer | 2,880 on production accounts | Audits and reports; no Keyword Planner |
| Basic | 15,000 | Everything this skill does |
| Standard | Unlimited | For large multi-account tools; manual review |

Basic applications are reviewed automatically within minutes once your Cloud project has completed brand verification. Keyword Planner needs Basic or Standard; Explorer can't use it. Tools used only by your own team are exempt from Google's Required Minimum Functionality rules.

## Check the connection

```bash
python3 scripts/gads.py doctor
```

`doctor` checks the credential file's location and permissions, the OAuth login, the API version and the accounts you can reach. A healthy result lists your accessible customer IDs and an empty `security_warnings` list. `doctor --offline` runs the local checks without contacting Google, and `gads.py setup` prints a full offline checklist with the fix for each open item.

If you reach client accounts through a manager account, add the manager's ID to `~/.google-ads.yaml`:

```yaml
login_customer_id: 1234567890
```

Ten digits, or the `123-456-7890` form Google Ads shows. Leave it out when you work on a single account directly.

The same file can hold your market, so commands that need one don't ask every time. The tool never assumes a country or language:

```yaml
phone_country_code: 44
default_geo: 2826
default_language: 1000
```

`phone_country_code` is used to read phone numbers stored without `+` in conversion uploads; `default_geo` (geo target constant IDs) and `default_language` (a language constant ID) are used by Keyword Planner. A command-line flag overrides the file, and the environment variables `GOOGLE_ADS_PHONE_COUNTRY_CODE`, `GOOGLE_ADS_DEFAULT_GEO` and `GOOGLE_ADS_DEFAULT_LANGUAGE` sit in between.

Where the credentials live, what the tool writes to disk and what to do if a token leaks: [security and setup](../../skills/google-ads/references/security-and-setup.md).

## Run a first audit

```bash
python3 scripts/gads.py audit 1234567890 --days 30
```

The audit only reads. It returns each check with a status (pass, warn, fail or error), what it found, the fix and a link to Google's documentation. Or ask your agent:

> Audit my Google Ads account 123-456-7890 and rank the problems by wasted spend.

## If something goes wrong

- **`CLOUD_PROJECT_NOT_APPROVED_FOR_PRODUCTION`**: the project still has Test access only. Apply for Basic on the Overview page.
- **Keyword Planner permission errors**: the project is on Explorer. Apply for Basic.
- **The token stops working after a week**: the consent screen is still in Testing. Set it to In production and run `auth` again.
- **`USER_PERMISSION_DENIED`**: the Google user you authorized has no access to that Google Ads account, or the account sits under a manager and `login_customer_id` is missing.

Next: [Turn search terms into negatives](search-terms-to-negatives.md).
