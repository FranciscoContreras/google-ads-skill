# AGENTS.md

Notes for coding agents working on this repository. To use the skill itself, read `skills/google-ads/SKILL.md`.

## Layout

- `skills/google-ads/` is the skill: `SKILL.md`, `scripts/`, `references/`, `assets/`. Everything inside it ships to users.
- `tests/` holds the unittest suite. `docs/tutorials/` holds the human tutorials.
- `.claude-plugin/`, `gemini-extension.json` and `pyproject.toml` carry the package metadata.

## Commands

```bash
python3 -m unittest discover -s tests -v
python3 skills/google-ads/scripts/secret_guard.py .
uvx ruff check . && uvx ruff format --check .
claude plugin validate . --strict
```

## Rules

- Standard library only in `skills/google-ads/scripts/`. Python 3.11 is the floor.
- Tests never call live APIs, and nothing reads `~/.google-ads.yaml`.
- Keep `SKILL.md` short; put detail in `references/`. Its `name` must match its folder.
- The plugin name (`google-ads`) and the marketplace name (`google-ads-skill`) must stay in sync across manifests. Bump versions together (see CONTRIBUTING.md).
- Every account write and upload goes through the write contract in `scripts/write_guard.py` (dry run, single-use approval, `--confirm`, audit intent, sent once). Don't add another path, and never retry a live write.
- Exit codes: 0 ok, 2 refused or invalid, 6 partial failure, 7 outcome unknown. After 6 or 7, never re-run the same command; read the account back first. Script-specific: `conversions.py` 3 API error, 4 quota, 5 authentication; `feedback.py` 8 a plan is ready; `research_vault.py lint-rsa` and `page_check.py` 1 when a check fails; `triad_router.py` 10 when a handoff fell back to the base model.
- `tests/test_readme.py` pins the output the README prints. A changed message in those commands means updating the README block too.
