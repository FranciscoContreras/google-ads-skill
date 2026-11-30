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
- Every account write goes through the dry run and checksum path. Don't add another.
