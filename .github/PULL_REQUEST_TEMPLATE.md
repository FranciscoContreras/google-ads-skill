## What changed

## Why

## How you tested it without a live account

## Checks

- [ ] `python3 -m unittest discover -s tests -v` passes
- [ ] `python3 skills/google-ads/scripts/secret_guard.py .` reports nothing
- [ ] `uvx ruff check .` and `uvx ruff format --check .` pass
- [ ] No credentials, tokens, real account ids or customer data in the diff
- [ ] This touches writes, credentials or conversion uploads (if ticked, say above how it stays dry-run first and what a reviewer should test)
