"""Tests for the multi-model review gates in triad_router.py.

No model is ever started: `shutil.which` and `subprocess.run` are mocked. Nothing here reads credentials.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

if sys.version_info < (3, 11):  # noqa: UP036
    sys.exit(f"google-ads-skill needs Python 3.11+ (found {sys.version_info[0]}.{sys.version_info[1]}).")

SCRIPTS_DIR = Path(__file__).resolve().parent.parent / "skills" / "google-ads" / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import triad_router  # noqa: E402

CLEAN_ENV = {k: v for k, v in os.environ.items() if k not in (triad_router.ENV_MODELS, triad_router.ENV_BASE)}
CLEAN_ENV.pop("CLAUDECODE", None)

STATE_DIR = tempfile.TemporaryDirectory()
STATE_ENV = {"XDG_STATE_HOME": STATE_DIR.name, "HOME": STATE_DIR.name}


def tearDownModule() -> None:
    STATE_DIR.cleanup()


def fake_which(available: list[str]) -> Any:
    return lambda name, *a, **k: f"/usr/bin/{name}" if name in available else None


def version_run(available: list[str]) -> Any:
    def run(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        if argv[1:] == ["--version"] and argv[0] in available:
            return subprocess.CompletedProcess(argv, 0, stdout=f"{argv[0]} 1.0\n", stderr="")
        return subprocess.CompletedProcess(argv, 1, stdout="", stderr="no")

    return run


@contextlib.contextmanager
def installed(available: list[str], env: dict[str, str] | None = None) -> Any:
    with (
        mock.patch.dict(os.environ, {**CLEAN_ENV, **STATE_ENV, **(env or {})}, clear=True),
        mock.patch.object(triad_router.shutil, "which", fake_which(available)),
        mock.patch.object(triad_router.subprocess, "run", version_run(available)),
    ):
        yield


def call(argv: list[str]) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            rc = triad_router.main(argv)
        except SystemExit as exc:
            rc = int(exc.code or 0)
    return rc, out.getvalue(), err.getvalue()


def plan(ws: Path, available: list[str], *extra: str, env: dict[str, str] | None = None) -> tuple[int, dict[str, Any]]:
    with installed(available, env):
        rc, _, _ = call(["plan", "--workspace", str(ws), "--mission", "m", *extra])
    manifest = triad_router.load_manifest(ws) or {}
    return rc, manifest


class DetectionTests(unittest.TestCase):
    def test_detects_available_and_version(self) -> None:
        with installed(["claude", "codex"]):
            found = triad_router.detect_models(None)
        self.assertTrue(found["claude"]["available"])
        self.assertEqual(found["codex"]["version"], "codex 1.0")
        self.assertFalse(found["gemini"]["available"])
        self.assertEqual(found["gemini"]["family"], "google")

    def test_models_command_prints_json(self) -> None:
        with installed(["claude"]):
            rc, out, _ = call(["models", "--base", "claude"])
        data = json.loads(out)
        self.assertEqual(rc, 0)
        self.assertEqual(data["base_model"], "claude")
        self.assertTrue(data["models"]["claude"]["available"])

    def test_allow_list_restricts(self) -> None:
        with installed(["claude", "codex", "gemini"]):
            found = triad_router.detect_models(["codex"])
        self.assertTrue(found["codex"]["available"])
        self.assertFalse(found["claude"]["available"])

    def test_none_forces_solo(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            _, manifest = plan(Path(tmp) / "w", ["claude", "codex", "gemini"], "--models", "none")
            self.assertEqual(manifest["mode_resolved"], "solo")
            self.assertTrue(manifest["fallback_reason"])

    def test_env_allow_list(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            _, manifest = plan(
                Path(tmp) / "w",
                ["claude", "codex"],
                env={triad_router.ENV_MODELS: "none", triad_router.ENV_BASE: "claude"},
            )
            self.assertEqual(manifest["mode_resolved"], "solo")

    def test_unknown_model_in_allow_list_exits_2(self) -> None:
        with installed(["claude"]):
            rc, _, err = call(["models", "--models", "bogus"])
        self.assertEqual(rc, 2)
        self.assertIn("bogus", err)

    def test_base_model_resolution(self) -> None:
        with mock.patch.dict(os.environ, CLEAN_ENV, clear=True):
            self.assertEqual(triad_router.resolve_base(None), "unknown")
            self.assertEqual(triad_router.resolve_base("Codex"), "codex")
        with mock.patch.dict(os.environ, {**CLEAN_ENV, "CLAUDECODE": "1"}, clear=True):
            self.assertEqual(triad_router.resolve_base(None), "claude")
        with mock.patch.dict(os.environ, {**CLEAN_ENV, "CLAUDECODE": "1", triad_router.ENV_BASE: "gemini"}, clear=True):
            self.assertEqual(triad_router.resolve_base(None), "gemini")


class ModeTests(unittest.TestCase):
    def test_default_mode_is_auto_and_resolves_multi(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            rc, manifest = plan(Path(tmp) / "w", ["claude", "codex"], "--base", "claude")
            self.assertEqual(rc, 0)
            self.assertEqual(manifest["mode_requested"], "auto")
            self.assertEqual(manifest["mode_resolved"], "multi")
            self.assertEqual(set(manifest["lane_assignments"]), set(triad_router.LANE_ORDER))
            self.assertIn("claude", manifest["models_detected"])
            self.assertEqual(manifest["base_model"], "claude")
            self.assertIsNone(manifest["fallback_reason"])

    def test_auto_with_one_family_is_solo_with_reason(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            _, manifest = plan(Path(tmp) / "w", ["claude"], "--base", "claude")
            self.assertEqual(manifest["mode_resolved"], "solo")
            self.assertIn("family", manifest["fallback_reason"])

    def test_gemini_and_agy_are_one_family(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            _, manifest = plan(Path(tmp) / "w", ["gemini", "agy"], "--base", "unknown")
            self.assertEqual(manifest["mode_resolved"], "solo")

    def test_base_family_counts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            # claude is not on PATH but is the running base model
            _, manifest = plan(Path(tmp) / "w", ["codex"], "--base", "claude")
            self.assertEqual(manifest["mode_resolved"], "multi")

    def test_multi_with_too_few_families_exits_2(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, installed(["claude"]):
            rc, _, err = call(
                ["plan", "--workspace", str(Path(tmp) / "w"), "--mission", "m", "--mode", "multi", "--base", "claude"]
            )
        self.assertEqual(rc, 2)
        self.assertIn("family", err)

    def test_triad_alias_is_multi(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            _, manifest = plan(Path(tmp) / "w", ["claude", "codex"], "--mode", "triad", "--base", "claude")
            self.assertEqual(manifest["mode_resolved"], "multi")
            self.assertEqual(manifest["mode_requested"], "triad")

    def test_solo_mode_ignores_models(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            _, manifest = plan(Path(tmp) / "w", ["claude", "codex"], "--mode", "solo", "--base", "claude")
            self.assertEqual(manifest["mode_resolved"], "solo")
            self.assertTrue(all(v["author"] == "claude" for v in manifest["lane_assignments"].values()))


class AssignmentTests(unittest.TestCase):
    def assign(self, names: list[str], base: str) -> dict[str, dict[str, Any]]:
        return triad_router.build_assignments(names, base)

    def check_reviewers(self, assignments: dict[str, dict[str, Any]]) -> None:
        for lane, entry in assignments.items():
            self.assertIsNotNone(entry["reviewer"], lane)
            self.assertNotEqual(entry["author_family"], entry["reviewer_family"], lane)

    def test_four_clis_use_preferences(self) -> None:
        a = self.assign(["claude", "codex", "gemini", "agy"], "claude")
        self.assertEqual(a["research"]["author"], "codex")
        self.assertEqual(a["site_and_tracking"]["author"], "claude")
        self.assertIn(a["ads_changes"]["author"], ("gemini", "agy"))
        self.assertEqual(len({e["author_family"] for e in a.values()}), 3)
        self.check_reviewers(a)

    def test_three_families(self) -> None:
        a = self.assign(["claude", "codex", "gemini"], "claude")
        self.assertEqual(len({e["author_family"] for e in a.values()}), 3)
        self.check_reviewers(a)

    def test_two_families_split_site_and_ads(self) -> None:
        for names in (["claude", "codex"], ["claude", "gemini"], ["codex", "agy"], ["gemini", "claude"]):
            a = self.assign(names, names[0])
            self.assertNotEqual(a["site_and_tracking"]["author_family"], a["ads_changes"]["author_family"], names)
            self.check_reviewers(a)

    def test_reviewer_prefers_base(self) -> None:
        a = self.assign(["claude", "codex", "gemini"], "claude")
        for entry in a.values():
            if entry["author"] != "claude":
                self.assertEqual(entry["reviewer"], "claude")

    def test_one_cli_has_no_reviewer(self) -> None:
        a = self.assign(["claude"], "claude")
        self.assertTrue(all(e["reviewer"] is None for e in a.values()))

    def test_manifest_assignments_have_different_family_reviewers(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            _, manifest = plan(Path(tmp) / "w", ["claude", "codex", "gemini", "agy"], "--base", "claude")
            self.check_reviewers(manifest["lane_assignments"])


def brief_ws(tmp: str, available: list[str], base: str = "claude") -> Path:
    ws = Path(tmp) / "w"
    rc, _ = plan(ws, available, "--base", base)
    assert rc == 0
    return ws


class HandoffTests(unittest.TestCase):
    def test_dry_run_prints_argv_and_writes_brief_without_running(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = brief_ws(tmp, ["claude", "codex", "gemini"])
            with installed(["claude", "codex", "gemini"]), mock.patch.object(triad_router.subprocess, "run") as run:
                rc, out, _ = call(["handoff", "--workspace", str(ws), "--lane", "research"])
            run.assert_not_called()
            data = json.loads(out)
            self.assertEqual(rc, 0)
            self.assertEqual(data["status"], "dry_run")
            self.assertTrue((ws / "briefs" / "research.md").exists())
            self.assertEqual(data["argv"][0], data["model"])

    def test_argv_has_no_forbidden_flags_and_prompt_is_one_argument(self) -> None:
        for model in triad_router.MODEL_REGISTRY:
            argv = triad_router.build_argv(model, "do the thing; rm -rf /", Path("/tmp/ws"))
            self.assertEqual(argv.count("do the thing; rm -rf /"), 1, model)
            for arg in argv:
                for marker in triad_router.FORBIDDEN_FLAG_MARKERS:
                    self.assertNotIn(marker, arg.lower(), model)

    def test_forbidden_flag_in_template_is_refused(self) -> None:
        bad = {"family": "x", "binary": "x", "argv": ["x", "--dangerously-skip-permissions", "{prompt}"]}
        with mock.patch.dict(triad_router.MODEL_REGISTRY, {"x": bad}):
            with self.assertRaises(ValueError):
                triad_router.build_argv("x", "p", Path("."))

    def test_briefs_carry_every_safety_rule(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = brief_ws(tmp, ["claude", "codex"])
            with installed(["claude", "codex"]):
                for lane in triad_router.LANE_ORDER:
                    for extra in ([], ["--review"]):
                        call(["handoff", "--workspace", str(ws), "--lane", lane, *extra])
            briefs = sorted((ws / "briefs").glob("*.md"))
            self.assertEqual(len(briefs), 6)
            for path in briefs:
                text = path.read_text(encoding="utf-8")
                for rule in triad_router.SAFETY_RULES:
                    self.assertIn(rule, text, path.name)
                self.assertIn("mutate --apply", text)
                self.assertIn("~/.google-ads.yaml", text)
                self.assertIn(f"{triad_router.SCRIPT_DIR / 'conversions.py'}` upload --send", text)
            review = (ws / "briefs" / "research-review.md").read_text(encoding="utf-8")
            self.assertIn("reviews/research.json", review)
            self.assertIn('"approved"', review)

    def test_handoff_in_solo_workspace_is_refused(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = brief_ws(tmp, ["claude"])
            with installed(["claude"]):
                rc, _, err = call(["handoff", "--workspace", str(ws), "--lane", "research"])
            self.assertEqual(rc, 2)
            self.assertIn("solo", err)

    def run_handoff(
        self, ws: Path, lane: str, run_side_effect: Any, review: bool = False
    ) -> tuple[int, dict[str, Any]]:
        argv = ["handoff", "--workspace", str(ws), "--lane", lane, "--run"]
        if review:
            argv.append("--review")
        with installed(["claude", "codex", "gemini"]), mock.patch.object(triad_router.subprocess, "run") as run:
            run.side_effect = run_side_effect
            rc, out, _ = call(argv)
        return rc, json.loads(out)

    def author_writes(self, ws: Path, content: str | None = None, rc: int = 0) -> Any:
        target = ws / "01-research-dossier.json"

        def effect(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
            self.assertEqual(kwargs["cwd"], str(ws.resolve()))
            self.assertEqual(kwargs["stdin"], subprocess.DEVNULL)
            self.assertIsInstance(argv, list)
            if content is not None:
                target.write_text(content, encoding="utf-8")
            return subprocess.CompletedProcess(argv, rc, stdout="ok", stderr="")

        return effect

    def test_run_success_marks_done(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = brief_ws(tmp, ["claude", "codex", "gemini"])
            good = json.dumps({"vertical": "hvac", "competitor_ads_analyzed": [1, 2], "human_voc_quotes": [1, 2, 3]})
            rc, data = self.run_handoff(ws, "research", self.author_writes(ws, good))
            self.assertEqual(rc, 0)
            self.assertEqual(data["status"], "done")
            manifest = triad_router.load_manifest(ws) or {}
            self.assertEqual(manifest["lane_status"]["research"]["status"], "done")
            self.assertTrue((ws / "logs" / "research.log").exists())

    def test_log_is_scrubbed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = brief_ws(tmp, ["claude", "codex"])
            secret = "ya29." + "A" * 40

            def effect(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
                (ws / "01-research-dossier.json").write_text("{}", encoding="utf-8")
                return subprocess.CompletedProcess(argv, 0, stdout=f"token {secret}", stderr="")

            self.run_handoff(ws, "research", effect)
            log = (ws / "logs" / "research.log").read_text(encoding="utf-8")
            self.assertNotIn(secret, log)

    def assert_fallback(self, ws: Path, effect: Any, lane: str = "research", review: bool = False) -> dict[str, Any]:
        rc, data = self.run_handoff(ws, lane, effect, review)
        self.assertEqual(rc, 10)
        self.assertEqual(data["status"], "fallback_base" if not review else data["status"])
        self.assertTrue(data["reason"])
        if not review:
            self.assertEqual(data["next"], "Do this lane yourself (base model), then run verify-gate.")
            manifest = triad_router.load_manifest(ws) or {}
            self.assertEqual(manifest["lane_status"][lane]["status"], "fallback_base")
            self.assertEqual(manifest["lane_assignments"][lane]["author"], "claude")
        return data

    def test_failure_binary_missing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = brief_ws(tmp, ["claude", "codex", "gemini"])
            self.assert_fallback(ws, FileNotFoundError("codex"))

    def test_failure_nonzero_exit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = brief_ws(tmp, ["claude", "codex", "gemini"])
            self.assert_fallback(ws, self.author_writes(ws, "{}", rc=1))

    def test_failure_timeout(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = brief_ws(tmp, ["claude", "codex", "gemini"])
            self.assert_fallback(ws, subprocess.TimeoutExpired(["codex"], 1))

    def test_failure_artifact_missing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = brief_ws(tmp, ["claude", "codex", "gemini"])
            (ws / "01-research-dossier.json").unlink()
            data = self.assert_fallback(ws, self.author_writes(ws, None))
            self.assertIn("not written", data["reason"])

    def test_failure_artifact_invalid_json(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = brief_ws(tmp, ["claude", "codex", "gemini"])
            data = self.assert_fallback(ws, self.author_writes(ws, "{not json"))
            self.assertIn("JSON", data["reason"])

    def test_failure_artifact_unchanged(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = brief_ws(tmp, ["claude", "codex", "gemini"])
            self.assert_fallback(ws, self.author_writes(ws, None))

    def test_review_success_and_invalid_review(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = brief_ws(tmp, ["claude", "codex", "gemini"])
            review = {
                "lane": "research",
                "author": "codex",
                "reviewer": "claude",
                "approved": True,
                "issues": [],
                "artifact_sha256": "0" * 64,
            }

            def good(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
                (ws / "reviews").mkdir(exist_ok=True)
                (ws / "reviews" / "research.json").write_text(json.dumps(review), encoding="utf-8")
                return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

            rc, data = self.run_handoff(ws, "research", good, review=True)
            self.assertEqual(rc, 0)
            self.assertEqual(data["status"], "done")
            manifest = triad_router.load_manifest(ws) or {}
            self.assertEqual(manifest["lane_status"]["research-review"]["status"], "done")

    def test_review_failure_falls_back_to_other_family(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = brief_ws(tmp, ["claude", "codex", "gemini"])
            # research is authored by codex; the base (claude) is a different family
            rc, data = self.run_handoff(ws, "research", subprocess.TimeoutExpired(["claude"], 1), review=True)
            self.assertEqual(rc, 10)
            self.assertNotEqual(triad_router.family_of(data["next"].split("(")[1].split(")")[0]), "openai")

    def test_review_with_no_other_family_is_self_review(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = brief_ws(tmp, ["claude", "codex"])
            manifest = triad_router.load_manifest(ws) or {}
            manifest["models_detected"] = {"codex": {"available": True}}
            manifest["base_model"] = "codex"
            manifest["lane_assignments"]["research"]["author"] = "codex"
            manifest["lane_assignments"]["research"]["reviewer"] = "claude"
            triad_router.save_manifest(ws, manifest)
            rc, data = self.run_handoff(ws, "research", FileNotFoundError("claude"), review=True)
            self.assertEqual(rc, 10)
            self.assertEqual(data["status"], "self_review")


def competitor(name: str) -> dict[str, Any]:
    return {
        "competitor": name,
        "longest_running_hooks": ["Same-day service"],
        "dominant_offer": "Free quote",
        "landing_page_weakness": "No phone number above the fold",
        "improved_angle": "Lead with the fixed fee",
    }


def write_ws_artifacts(ws: Path) -> None:
    (ws / "01-research-dossier.json").write_text(
        json.dumps(
            {
                "competitor_ads_analyzed": [competitor("a"), competitor("b")],
                "human_voc_quotes": ["q1", "q2", "q3"],
            }
        ),
        encoding="utf-8",
    )


def write_review(ws: Path, **overrides: Any) -> None:
    review = {
        "lane": "research",
        "author": "codex",
        "reviewer": "claude",
        "approved": True,
        "issues": [],
        "artifact_sha256": triad_router.sha256_file(ws / "01-research-dossier.json"),
        "reviewed_at": "2026-01-01T00:00:00Z",
    }
    review.update(overrides)
    (ws / "reviews").mkdir(exist_ok=True)
    (ws / "reviews" / "research.json").write_text(json.dumps(review), encoding="utf-8")


class GateTests(unittest.TestCase):
    def gate(self, ws: Path) -> tuple[int, dict[str, Any]]:
        with mock.patch.dict(os.environ, STATE_ENV):
            rc, out, _ = call(["verify-gate", "--workspace", str(ws), "--gate", "research"])
        return rc, json.loads(out)

    def multi_ws(self, tmp: str) -> Path:
        ws = brief_ws(tmp, ["claude", "codex"])
        write_ws_artifacts(ws)
        return ws

    def test_multi_gate_refuses_missing_review(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            rc, data = self.gate(self.multi_ws(tmp))
            self.assertEqual(rc, 3)
            self.assertTrue(any("reviews/research.json" in e for e in data["errors"]))

    def test_multi_gate_refuses_unapproved(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = self.multi_ws(tmp)
            write_review(ws, approved=False, issues=["weak"])
            rc, data = self.gate(ws)
            self.assertEqual(rc, 3)
            self.assertTrue(any("not approved" in e for e in data["errors"]))

    def test_multi_gate_refuses_same_family(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = self.multi_ws(tmp)
            write_review(ws, author="gemini", reviewer="agy")
            rc, _ = self.gate(ws)
            self.assertEqual(rc, 3)
            write_review(ws, author="codex", reviewer="codex")
            rc, _ = self.gate(ws)
            self.assertEqual(rc, 3)

    def test_multi_gate_passes_with_independent_approved_review(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = self.multi_ws(tmp)
            write_review(ws)
            rc, data = self.gate(ws)
            self.assertEqual((rc, data["errors"]), (0, []))

    def test_multi_gate_applies_to_fallback_lane(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = self.multi_ws(tmp)
            manifest = triad_router.load_manifest(ws) or {}
            manifest["lane_status"] = {"research": {"status": "fallback_base"}}
            triad_router.save_manifest(ws, manifest)
            rc, _ = self.gate(ws)
            self.assertEqual(rc, 3)
            write_review(ws, author="claude", reviewer="codex")
            manifest["lane_assignments"]["research"]["author"] = "claude"
            triad_router.save_manifest(ws, manifest)
            rc, _ = self.gate(ws)
            self.assertEqual(rc, 0)

    def test_solo_gate_needs_no_review(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp) / "w"
            plan(ws, ["claude"], "--base", "claude")
            write_ws_artifacts(ws)
            rc, data = self.gate(ws)
            self.assertEqual((rc, data["errors"]), (0, []))


if __name__ == "__main__":
    unittest.main()
