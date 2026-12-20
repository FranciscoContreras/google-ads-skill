from __future__ import annotations

import difflib
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
import unittest
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import NamedTuple
from urllib.parse import unquote

if sys.version_info < (3, 11):  # noqa: UP036
    sys.exit(f"google-ads-skill needs Python 3.11+ (found {sys.version_info[0]}.{sys.version_info[1]}).")

TESTS_DIR = Path(__file__).resolve().parent
ROOT = TESTS_DIR.parent
README = ROOT / "README.md"
if str(TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(TESTS_DIR))

import test_write_contract as contract  # noqa: E402

SCRIPT_DIR = "python3 skills/google-ads/scripts"
ASSET_DIR = "skills/google-ads/assets"
LIVE_COMMANDS = sorted(
    [
        f"{SCRIPT_DIR}/research_vault.py lint-rsa {ASSET_DIR}/examples/rsa-bad.json",
        f"{SCRIPT_DIR}/conversions.py lint --input {ASSET_DIR}/examples/leads.csv",
        f"{SCRIPT_DIR}/page_check.py --html-file {ASSET_DIR}/tracking/landing-page.html",
    ]
)
REPLAY_PREFIX = "$ python3 skills/google-ads/scripts/gads.py mutate "
REPLAY_OPS = [
    {
        "campaignCriterionOperation": {
            "create": {
                "campaign": "customers/1234567890/campaigns/111",
                "negative": True,
                "keyword": {"text": "free", "matchType": "BROAD"},
            }
        }
    },
    {
        "campaignCriterionOperation": {
            "create": {
                "campaign": "customers/1234567890/campaigns/111",
                "negative": True,
                "keyword": {"text": "diy", "matchType": "BROAD"},
            }
        }
    },
    {
        "adGroupCriterionOperation": {
            "update": {"resourceName": "customers/1234567890/adGroupCriteria/222~333", "status": "PAUSED"},
            "updateMask": "status",
        }
    },
]
LINK_FILES = [
    "README.md",
    "CONTRIBUTING.md",
    "SECURITY.md",
    "CODE_OF_CONDUCT.md",
    "AGENTS.md",
    "CHANGELOG.md",
    "skills/google-ads/SKILL.md",
]
LINK_GLOBS = ["docs/tutorials/*.md", "skills/google-ads/references/*.md"]
FENCE = re.compile(r"^\s*```(.*)$")
HEADING = re.compile(r"^\s{0,3}#{1,6}\s+(.*?)\s*#*\s*$")
MD_TARGET = re.compile(r"\]\(\s*<?([^)\s>]+)")
HTML_TARGET = re.compile(r"""\b(?:src|srcset)\s*=\s*["']([^"']*)["']""")
INLINE_CODE = re.compile(r"`[^`\n]*`")
SKIPPED_SCHEMES = ("http://", "https://", "mailto:")


class Block(NamedTuple):
    info: str
    lines: list[str]
    start: int


class Entry(NamedTuple):
    command: str
    expected: list[str]
    status: str | None


Runner = Callable[[str], tuple[int, str]]


def fenced_blocks(text: str) -> list[Block]:
    blocks: list[Block] = []
    current: Block | None = None
    for number, line in enumerate(text.splitlines(), 1):
        if current is None:
            match = FENCE.match(line)
            if match:
                current = Block(match.group(1).strip(), [], number)
        elif line.strip() == "```":
            blocks.append(current)
            current = None
        else:
            current.lines.append(line)
    return blocks


def prose_lines(text: str) -> Iterator[tuple[int, str]]:
    inside = False
    for number, line in enumerate(text.splitlines(), 1):
        if FENCE.match(line) and not inside:
            inside = True
        elif inside and line.strip() == "```":
            inside = False
        elif not inside:
            yield number, line


def parse_entries(lines: list[str]) -> list[Entry]:
    raw: list[tuple[str, list[str]]] = []
    for line in lines:
        if line.startswith("$ "):
            raw.append((line[2:].strip(), []))
        elif raw:
            raw[-1][1].append(line)
    entries: list[Entry] = []
    for command, output in raw:
        if command == "echo $?":
            if not entries:
                raise ValueError("`echo $?` has no command before it")
            body = [line for line in output if line.strip()]
            if len(body) != 1:
                raise ValueError(f"`echo $?` after {entries[-1].command!r} needs exactly one status line")
            entries[-1] = entries[-1]._replace(status=body[0].strip())
        else:
            while output and not output[-1].strip():
                output.pop()
            entries.append(Entry(command, output, None))
    return entries


def is_cut(line: str) -> bool:
    stripped = line.strip()
    return stripped.startswith("[cut:") and stripped.endswith("]")


def output_matches(expected: list[str], actual: list[str]) -> bool:
    if not any(is_cut(line) for line in expected):
        return expected == actual
    chunks: list[list[str]] = [[]]
    for line in expected:
        if is_cut(line):
            chunks.append([])
        else:
            chunks[-1].append(line)
    first, last, middle = chunks[0], chunks[-1], chunks[1:-1]
    if len(actual) < len(first) + len(last):
        return False
    if actual[: len(first)] != first:
        return False
    end = len(actual) - len(last)
    if last and actual[end:] != last:
        return False
    position = len(first)
    for chunk in middle:
        if not chunk:
            continue
        for index in range(position, end - len(chunk) + 1):
            if actual[index : index + len(chunk)] == chunk:
                position = index + len(chunk)
                break
        else:
            return False
    return True


def compare(command: str, expected: list[str], actual_text: str) -> str | None:
    actual = actual_text.rstrip("\n").splitlines()
    if output_matches(expected, actual):
        return None
    diff = "\n".join(difflib.unified_diff(expected, actual, "README", "actual", lineterm=""))
    return f"output differs for: {command}\n{diff}"


def check_entries(entries: list[Entry], run: Runner, require_status: bool) -> list[str]:
    problems: list[str] = []
    for entry in entries:
        if require_status and entry.status is None:
            problems.append(f"no `echo $?` follows: {entry.command}")
            continue
        code, output = run(entry.command)
        problem = compare(entry.command, entry.expected, output)
        if problem:
            problems.append(problem)
        if entry.status is not None and str(code) != entry.status:
            problems.append(f"exit status {code}, README says {entry.status}, for: {entry.command}")
    return problems


def live_blocks(text: str) -> list[Block]:
    return [block for block in fenced_blocks(text) if block.info == "console"]


def replay_blocks(text: str) -> list[Block]:
    return [
        block
        for block in fenced_blocks(text)
        if block.info == "text" and block.lines and block.lines[0].startswith(REPLAY_PREFIX)
    ]


def live_entries(text: str) -> list[Entry]:
    entries: list[Entry] = []
    for block in live_blocks(text):
        entries.extend(parse_entries(block.lines))
    return entries


def slug(heading: str) -> str:
    kept = "".join(c for c in heading.lower() if c.isalnum() or c in " -_")
    return kept.replace(" ", "-")


def heading_slugs(text: str) -> set[str]:
    return {slug(match.group(1)) for _, line in prose_lines(text) if (match := HEADING.match(line))}


def link_targets(text: str) -> Iterator[tuple[int, str]]:
    for number, line in prose_lines(text):
        bare = INLINE_CODE.sub("", line)
        for target in MD_TARGET.findall(bare):
            yield number, target
        for value in HTML_TARGET.findall(bare):
            for candidate in value.split(","):
                parts = candidate.split()
                if parts:
                    yield number, parts[0]


def check_links(path: Path, root: Path) -> list[str]:
    text = path.read_text(encoding="utf-8")
    root = root.resolve()
    path = path.resolve()
    skipped = root / "docs" / "analysis"
    problems: list[str] = []
    for number, target in link_targets(text):
        if target.startswith(SKIPPED_SCHEMES):
            continue
        location, _, anchor = target.partition("#")
        resolved = (path.parent / unquote(location)).resolve() if location else path.resolve()
        if resolved == skipped or skipped in resolved.parents:
            continue
        where = f"{path.relative_to(root)}:{number}"
        if not resolved.exists():
            problems.append(f"{where}: {target} does not exist")
            continue
        if anchor and resolved.is_file() and resolved.suffix == ".md":
            if unquote(anchor).lower() not in heading_slugs(resolved.read_text(encoding="utf-8")):
                problems.append(f"{where}: no heading for #{anchor} in {resolved.relative_to(root)}")
    return problems


def link_files() -> list[Path]:
    paths = [ROOT / name for name in LINK_FILES]
    for pattern in LINK_GLOBS:
        paths.extend(sorted(ROOT.glob(pattern)))
    return paths


def clean_env(home: Path) -> dict[str, str]:
    env = {
        k: v for k, v in os.environ.items() if not k.startswith("GOOGLE_ADS_") and k != "GOOGLE_APPLICATION_CREDENTIALS"
    }
    env.update(
        HOME=str(home),
        XDG_STATE_HOME=str(home / "state"),
        XDG_CACHE_HOME=str(home / "cache"),
        XDG_CONFIG_HOME=str(home / "config"),
    )
    return env


def subprocess_runner(home: Path) -> Runner:
    env = clean_env(home)

    def run(command: str) -> tuple[int, str]:
        argv = shlex.split(command)
        if argv and argv[0] == "python3":
            argv[0] = sys.executable
        done = subprocess.run(argv, cwd=ROOT, env=env, capture_output=True, text=True, timeout=60, check=False)
        return done.returncode, done.stdout + done.stderr

    return run


class GrammarTests(unittest.TestCase):
    def run_text(self, block: str, actual: str, code: int = 0) -> list[str]:
        entries = parse_entries(block.splitlines())
        return check_entries(entries, lambda _c: (code, actual), require_status=False)

    def test_exact_match_passes(self) -> None:
        self.assertEqual(self.run_text("$ run\none\ntwo", "one\ntwo\n"), [])

    def test_one_changed_character_fails(self) -> None:
        problems = self.run_text("$ run\none\ntwo", "one\ntwx\n")
        self.assertEqual(len(problems), 1)
        self.assertIn("run", problems[0])
        self.assertIn("-two", problems[0])
        self.assertIn("+twx", problems[0])

    def test_extra_or_missing_line_fails(self) -> None:
        self.assertTrue(self.run_text("$ run\none", "one\ntwo"))
        self.assertTrue(self.run_text("$ run\none\ntwo", "one"))

    def test_cut_marker_accepts_omitted_lines(self) -> None:
        block = "$ run\na\n[cut: noise]\nd"
        self.assertEqual(self.run_text(block, "a\nb\nc\nd"), [])
        self.assertEqual(self.run_text(block, "a\nd"), [])

    def test_cut_marker_still_checks_kept_chunks(self) -> None:
        block = "$ run\na\n[cut: x]\nm\n[cut: y]\nz"
        self.assertEqual(self.run_text(block, "a\n1\nm\n2\nz"), [])
        self.assertTrue(self.run_text(block, "q\n1\nm\n2\nz"))
        self.assertTrue(self.run_text(block, "a\n1\nm\n2\nq"))
        self.assertTrue(self.run_text(block, "a\n1\nn\n2\nz"))
        self.assertTrue(self.run_text("$ run\na\n[cut: x]\nb\n[cut: y]\nc\n[cut: z]\nd", "a\nc\nb\nd"))

    def test_exit_status_is_checked(self) -> None:
        block = "$ run\nout\n$ echo $?\n1"
        entries = parse_entries(block.splitlines())
        self.assertEqual(check_entries(entries, lambda _c: (1, "out"), require_status=True), [])
        self.assertTrue(check_entries(entries, lambda _c: (0, "out"), require_status=True))

    def test_live_command_without_status_is_rejected(self) -> None:
        entries = parse_entries(["$ run", "out"])
        problems = check_entries(entries, lambda _c: (0, "out"), require_status=True)
        self.assertEqual(len(problems), 1)
        self.assertIn("echo $?", problems[0])

    def test_blocks_by_info_string(self) -> None:
        text = "```bash\n$ a\n```\n<details>\n\n```console\n$ b\nout\n```\n\n</details>\n```text\n$ c\n```\n"
        self.assertEqual([b.info for b in fenced_blocks(text)], ["bash", "console", "text"])
        self.assertEqual(len(live_blocks(text)), 1)
        self.assertEqual(live_blocks(text)[0].lines, ["$ b", "out"])
        self.assertEqual(replay_blocks(text), [])

    def test_missing_anchor_is_reported(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "other.md").write_text("# Real Heading\n", encoding="utf-8")
            page = root / "page.md"
            page.write_text(
                "# Top\n[ok](#top) [bad](#nope) [fine](other.md#real-heading) [gone](other.md#missing) "
                "[nofile](missing.md) [web](https://example.invalid/x#y)\n```\n[skip](ignored.md)\n```\n",
                encoding="utf-8",
            )
            problems = check_links(page, root)
            self.assertEqual(len(problems), 3)
            self.assertTrue(any("#nope" in p for p in problems))
            self.assertTrue(any("#missing" in p for p in problems))
            self.assertTrue(any("missing.md does not exist" in p for p in problems))

    def test_html_targets_are_checked(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            page = root / "page.md"
            page.write_text('<img src="a.svg" srcset="b.svg 1x, c.svg 2x">\n', encoding="utf-8")
            self.assertEqual(len(check_links(page, root)), 3)

    def test_slug_rule(self) -> None:
        self.assertEqual(slug("What it does"), "what-it-does")
        self.assertEqual(slug("Try it (now): `x`_y-z"), "try-it-now-x_y-z")


class ReadmeLiveTests(unittest.TestCase):
    def setUp(self) -> None:
        self.text = README.read_text(encoding="utf-8")

    def test_coverage_is_exactly_the_three_demos(self) -> None:
        commands = sorted(entry.command for entry in live_entries(self.text))
        self.assertEqual(commands, LIVE_COMMANDS)

    def test_exactly_one_replay_block(self) -> None:
        self.assertEqual(len(replay_blocks(self.text)), 1)

    def test_live_output_matches_readme(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            problems = check_entries(live_entries(self.text), subprocess_runner(Path(tmp)), require_status=True)
        self.assertEqual(problems, [], "\n\n".join(problems))


class ReadmeReplayTests(contract.WriteBase):
    def test_replay_matches_readme(self) -> None:
        text = README.read_text(encoding="utf-8")
        blocks = replay_blocks(text)
        self.assertEqual(len(blocks), 1)
        entries = parse_entries(blocks[0].lines)
        ops = self.write_file("ops.json", json.dumps(REPLAY_OPS))

        def run(command: str) -> tuple[int, str]:
            tokens = shlex.split(command)
            script = next(i for i, token in enumerate(tokens) if token.endswith("/gads.py"))
            argv = tokens[script + 1 :]
            argv[argv.index("--ops-file") + 1] = str(ops)
            code, out, err = self.cli(argv)
            return code, out + err

        problems = check_entries(entries, run, require_status=False)
        self.assertEqual(problems, [], "\n\n".join(problems))


class MarkdownLinkTests(unittest.TestCase):
    def test_relative_links_resolve(self) -> None:
        problems: list[str] = []
        for path in link_files():
            if not path.exists():
                problems.append(f"{path.relative_to(ROOT)} does not exist")
                continue
            problems.extend(check_links(path, ROOT))
        self.assertEqual(problems, [], "\n".join(problems))


if __name__ == "__main__":
    unittest.main()
