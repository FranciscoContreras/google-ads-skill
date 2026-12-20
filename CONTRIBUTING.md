# Contributing

Thanks for helping. A few rules keep this skill safe to point at a real ad account.

## Ground rules

- Runtime code uses the Python standard library only. Development tools such as ruff run in CI, never at runtime.
- Every behaviour change comes with a test in `tests/`. Tests never call live APIs; mock the HTTP layer.
- Anything that writes to an account or sends data to Google goes through the one write contract in `skills/google-ads/scripts/write_guard.py`, as `gads.py mutate`, `gads.py offline-upload` and `conversions.py upload` do: a dry run that Google validated, a recorded approval used once, `--confirm` with the checksum, an audit intent before the live request, the request sent once, and exit 6 for a partial failure and 7 for an unknown outcome. Don't add a write that skips it, and don't add retries to a live write.
- Claims about Google's APIs or policies cite a `developers.google.com` or `support.google.com` URL next to the claim.
- No real customer IDs, client names, tokens or personal data in code, tests, examples or issues. `secret_guard.py` runs in CI.

## Set up and check

```bash
git clone https://github.com/FranciscoContreras/google-ads-skill
cd google-ads-skill
python3 -m unittest discover -s tests -v
python3 skills/google-ads/scripts/secret_guard.py .
uvx ruff check . && uvx ruff format --check .
```

CI runs all three on every push and pull request: the tests on Python 3.11 to 3.14, the secret scan, and ruff's lint and format checks. `uvx` comes with [uv](https://docs.astral.sh/uv/); `uv tool install ruff` or `pip install ruff` gives you `ruff check .` and `ruff format --check .` directly. If you have Claude Code, `claude plugin validate . --strict` also checks the plugin manifests; CI does not run it.

`tests/test_readme.py` runs the commands in the README's `console` blocks and compares their output with the page. If you change a message one of those commands prints, run the command from the repository root exactly as the README prints it and replace the lines between its `$ ` line and the `$ echo $?` line with the full output, stdout first, then stderr. Put the exit status on the line after `$ echo $?`. A deliberate omission is one line of the form `[cut: what was left out]`; nothing else may be shortened. The safe-write example in the `text` block is replayed through the offline test transport in `tests/test_write_contract.py` and is updated the same way.

## Where changes belong

All paths are from the repository root.

- A recurring account mistake: a check in `run_deep_audit()` in `skills/google-ads/scripts/gads.py`, with a test.
- A new kind of junk search term: `WASTE_PATTERNS` in `skills/google-ads/scripts/gads.py` and `skills/google-ads/assets/universal-negatives.json`.
- A new ad copy rule: the linter in `skills/google-ads/scripts/research_vault.py`.
- A tracking problem a page shows in its HTML: a check in `skills/google-ads/scripts/page_check.py`.
- Long explanations: `skills/google-ads/references/`. Keep `SKILL.md` short; agents load it on every Google Ads task.

## Pull requests

Keep them small and focused. Fill in the template, tick the box if the change touches writes, credentials or conversion uploads, and say how you tested it without a live account.

## Releases

Versions follow [Semantic Versioning](https://semver.org/). To release, update `CHANGELOG.md` and the version in `.claude-plugin/plugin.json`, `gemini-extension.json`, `pyproject.toml` and the `SKILL.md` metadata, then push a `vX.Y.Z` tag. The release workflow runs the tests and attaches `google-ads-vX.Y.Z.zip`, named after the tag, for the Claude apps.
