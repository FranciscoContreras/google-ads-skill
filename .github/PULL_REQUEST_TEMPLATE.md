## What changed

## Why

## Checks

- [ ] `python3 -m unittest discover -s tests -v` passes
- [ ] `uvx ruff check .` and `uvx ruff format --check .` pass
- [ ] No credentials, tokens, real account ids or customer data in the diff
- [ ] Touches writes, credentials or conversion uploads (if checked, say how it stays dry-run first and what a reviewer should test)
