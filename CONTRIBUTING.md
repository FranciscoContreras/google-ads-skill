# Contributing

Thanks for helping. A few rules keep this skill safe to point at a real ad account.

## Ground rules

- Runtime code uses the Python standard library only. Development tools such as ruff run in CI, never at runtime.
- Every behaviour change comes with a test in `tests/`. Tests never call live APIs; mock the HTTP layer.
- Anything that writes to an account or sends data to Google goes through the one write contract in `scripts/write_guard.py`, as `gads.py mutate`, `gads.py offline-upload` and `conversions.py upload` do: a dry run that Google validated, a recorded approval used once, `--confirm` with the checksum, an audit intent before the live request, the request sent once, and exit 6 for a partial failure and 7 for an unknown outcome. Don't add a write that skips it, and don't add retries to a live write.
- Claims about Google's APIs or policies cite a `developers.google.com` or `support.google.com` URL next to the claim.
- No real customer IDs, client names, tokens or personal data in code, tests, examples or issues. `secret_guard.py` runs in CI.

## Set up and check

```bash
git clone https://github.com/FranciscoContreras/google-ads-skill
cd google-ads-skill
python3 -m unittest discover -s tests -v
python3 skills/google-ads/scripts/secret_guard.py .
uvx ruff check . && uvx ruff format --check .
claude plugin validate . --strict    # if you have Claude Code installed
```

## Where changes belong

- A recurring account mistake: a check in `run_deep_audit()` in `gads.py`, with a test.
- A new kind of junk search term: `WASTE_PATTERNS` in `gads.py` and `assets/universal-negatives.json`.
- A new ad copy rule: the linter in `research_vault.py`.
- A tracking problem a page shows in its HTML: a check in `page_check.py`.
- Long explanations: `skills/google-ads/references/`. Keep `SKILL.md` short; agents load it on every Google Ads task.

## Pull requests

Keep them small and focused. Fill in the template, tick the box if the change touches writes, credentials or conversion uploads, and say how you tested it without a live account.

## Releases

Versions follow [Semantic Versioning](https://semver.org/). To release, update `CHANGELOG.md` and the version in `.claude-plugin/plugin.json`, `gemini-extension.json`, `pyproject.toml` and the `SKILL.md` metadata, then push a `vX.Y.Z` tag. The release workflow runs the tests and attaches `google-ads-<version>.zip` for the Claude apps.
