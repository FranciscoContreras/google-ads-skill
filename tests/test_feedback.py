from __future__ import annotations

import contextlib
import csv
import hashlib
import io
import json
import os
import re
import shutil
import sys
import tempfile
import unittest
import urllib.error
import urllib.parse
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from email.message import Message
from pathlib import Path
from typing import Any
from unittest import mock

if sys.version_info < (3, 11):  # noqa: UP036
    sys.exit("google-ads-skill needs Python 3.11+.")

TESTS_DIR = Path(__file__).resolve().parent
SCRIPTS_DIR = TESTS_DIR.parent / "skills" / "google-ads" / "scripts"
ASSETS_DIR = TESTS_DIR.parent / "skills" / "google-ads" / "assets"
FIXTURES = TESTS_DIR / "fixtures" / "feedback"
sys.path.insert(0, str(SCRIPTS_DIR))

import conversions  # noqa: E402
import feedback  # noqa: E402
import gads  # noqa: E402
import write_guard  # noqa: E402

NOW = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
CONFIG_TEXT = (
    "client_id: placeholder-client-id\nclient_secret: placeholder-client-secret\nrefresh_token: placeholder-refresh\n"
)
HEADER = [
    "Lead ID",
    "Stage",
    "Stage changed at",
    "gclid",
    "gbraid",
    "wbraid",
    "click_captured_at",
    "Email",
    "Phone",
    "First name",
    "Last name",
    "Postal code",
    "Country",
    "Deal value",
    "Currency",
    "consent_ad_user_data",
    "consent_ad_personalization",
]
NEW_ROW = (
    "L1008,Qualified,2026-11-29T10:00:00+00:00,gclid-example-1008,,,2026-11-24T09:00:00+00:00,"
    "hal.eight@example.com,,,,,,,,GRANTED,GRANTED\n"
)
LEAD_FIXTURE_VALUES = [
    "ana.one@example.com",
    "bob.two@example.com",
    "cy.three@example.com",
    "dee.four@example.com",
    "eve.five@example.com",
    "fay.six@example.com",
    "gus.seven@example.com",
    "hal.eight@example.com",
    "+44 7700 900101",
    "+44 7700 900103",
    "Quillon",
    "Vandermeer",
    "ZZ99 9ZZ",
]


class Interrupted(Exception):
    pass


def http_error(status: int) -> urllib.error.HTTPError:
    body = json.dumps({"error": {"message": "placeholder"}}).encode()
    return urllib.error.HTTPError("https://example.com", status, "placeholder", Message(), io.BytesIO(body))


class FakeResponse:
    def __init__(self, raw: bytes) -> None:
        self.raw = raw

    def read(self) -> bytes:
        return self.raw

    def __enter__(self) -> FakeResponse:
        return self

    def __exit__(self, *exc: object) -> None:
        return None


class FakeHttp:
    def __init__(self) -> None:
        self.live_script: list[Any] = []
        self.status: dict[str, Any] = {}
        self.requests: list[dict[str, Any]] = []

    def __call__(self, req: Any, timeout: float | None = None) -> FakeResponse:
        body = json.loads(req.data) if req.data else None
        self.requests.append({"url": req.full_url, "method": req.get_method(), "body": body})
        if req.get_method() == "GET":
            request_id = urllib.parse.parse_qs(urllib.parse.urlparse(req.full_url).query)["requestId"][0]
            return FakeResponse(json.dumps(self.status.get(request_id, {})).encode())
        if body["validateOnly"]:
            item: Any = {"requestId": f"validate-{len(self.requests)}"}
        elif self.live_script:
            item = self.live_script.pop(0)
        else:
            item = {"requestId": f"req-{len(self.live)}"}
        if isinstance(item, BaseException):
            raise item
        return FakeResponse(json.dumps(item).encode())

    @property
    def live(self) -> list[dict[str, Any]]:
        return [r for r in self.requests if r["method"] == "POST" and r["body"]["validateOnly"] is False]

    def sent_transactions(self) -> list[str]:
        return [event["transactionId"] for request in self.live for event in request["body"]["events"]]

    def validated_transactions(self) -> list[str]:
        return [
            event["transactionId"]
            for request in self.requests
            if request["body"] and request["body"]["validateOnly"] is True
            for event in request["body"]["events"]
        ]


def sha(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def export_row(lead: str, stage: str = "Qualified", when: str = "2026-11-25T10:00:00+00:00", **fields: str) -> dict:
    base = dict.fromkeys(HEADER, "")
    base.update({"Lead ID": lead, "Stage": stage, "Stage changed at": when})
    base.update({"consent_ad_user_data": "GRANTED", "consent_ad_personalization": "GRANTED"})
    base.update(fields)
    return base


class Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        env = mock.patch.dict(
            os.environ,
            {
                "HOME": str(self.root / "home"),
                "XDG_STATE_HOME": str(self.root / "state"),
                "XDG_CACHE_HOME": str(self.root / "cache"),
            },
        )
        env.start()
        self.addCleanup(env.stop)
        for key in [k for k in os.environ if k.startswith("GOOGLE_ADS_")]:
            del os.environ[key]
        self.http = FakeHttp()
        self.clock = NOW
        patches = [
            mock.patch.object(gads, "mint_access_token", side_effect=lambda cfg, force=False: "token-1"),
            mock.patch("urllib.request.urlopen", self.http),
            mock.patch.object(conversions.time, "sleep"),
            mock.patch.object(feedback, "_now", side_effect=lambda: self.clock),
        ]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)
        self.work = self.root / "work"
        self.work.mkdir()
        shutil.copy(FIXTURES / "config.toml", self.work / "config.toml")
        shutil.copy(FIXTURES / "leads.csv", self.work / "leads.csv")
        self.cfg = self.work / "config.toml"
        self.export = self.work / "leads.csv"
        self.google = self.root / "google-ads.yaml"
        self.google.write_text(CONFIG_TEXT, encoding="utf-8")
        self.google.chmod(0o600)

    def run_cli(self, *argv: str) -> tuple[int, str]:
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            code = feedback.main(list(argv))
        return code, out.getvalue()

    def call(self, *argv: str) -> tuple[int, dict[str, Any]]:
        code, text = self.run_cli(*argv)
        return code, (json.loads(text) if text.strip() else {})

    def common(self, cfg: Path | None = None) -> list[str]:
        return ["--config", str(cfg or self.cfg), "--google-config", str(self.google)]

    def plan(self, cfg: Path | None = None) -> tuple[int, dict[str, Any]]:
        return self.call("plan", *self.common(cfg))

    def send(self, checksum: str, cfg: Path | None = None) -> tuple[int, dict[str, Any]]:
        return self.call("send", *self.common(cfg), "--confirm", checksum)

    def status(self, *extra: str) -> tuple[int, dict[str, Any]]:
        return self.call("status", *self.common(), *extra)

    def plan_and_send(self) -> tuple[int, dict[str, Any]]:
        code, planned = self.plan()
        self.assertEqual(code, 8, planned)
        return self.send(planned["plan_checksum"])

    def state_file(self, cfg: Path | None = None) -> Path:
        return feedback._paths(feedback.parse_config(cfg or self.cfg))[0]

    def state(self) -> dict[str, Any]:
        return json.loads(self.state_file().read_text(encoding="utf-8"))

    def write_export(self, rows: list[dict[str, str]], path: Path | None = None) -> None:
        with open(path or self.export, "w", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(handle, fieldnames=HEADER)
            writer.writeheader()
            writer.writerows(rows)

    def edit_config(self, old: str, new: str, *, count: int = -1) -> None:
        text = self.cfg.read_text(encoding="utf-8")
        self.assertIn(old, text)
        self.cfg.write_text(text.replace(old, new, count), encoding="utf-8")


class PlanAndSendTests(Base):
    def test_new_stage_is_planned_once_and_never_again_after_an_accepted_send(self) -> None:
        code, planned = self.plan()
        self.assertEqual(code, 8)
        self.assertEqual([b["conversion_action_id"] for b in planned["batches"]], ["555", "666", "777"])
        code, sent = self.send(planned["plan_checksum"])
        self.assertEqual(code, 0, sent)
        self.assertEqual(
            sorted(self.http.sent_transactions()),
            ["L1001:qualified", "L1002:qualified", "L1003:won", "L1004:booked"],
        )
        live_before = len(self.http.live)
        code, text = self.run_cli("plan", *self.common())
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(text)["message"], "Nothing new to send.")
        self.assertEqual(len(self.http.live), live_before)
        state = self.state()
        self.assertEqual({r["status"] for r in state["transactions"].values()}, {"received"})
        self.assertTrue(state["last_plan"]["sent_at"])

    def test_changed_value_is_reported_and_not_sent(self) -> None:
        self.plan_and_send()
        text = self.export.read_text(encoding="utf-8").replace("1200.50", "1500.00")
        self.export.write_text(text + NEW_ROW, encoding="utf-8")
        code, planned = self.plan()
        self.assertEqual(code, 8)
        changed = planned["changed"]["items"]
        self.assertEqual([item["transaction_id"] for item in changed], ["L1003:won"])
        self.assertIn(feedback.ADJUSTMENTS_URL, changed[0]["message"])
        self.assertEqual([b["conversion_action_id"] for b in planned["batches"]], ["555"])
        before = len(self.http.live)
        code, _ = self.send(planned["plan_checksum"])
        self.assertEqual(code, 0)
        second = [e["transactionId"] for r in self.http.live[before:] for e in r["body"]["events"]]
        self.assertEqual(second, ["L1008:qualified"])

    def test_unknown_outcome_is_held_and_not_retried_on_the_next_plan(self) -> None:
        code, planned = self.plan()
        self.http.live_script = [http_error(503)]
        code, sent = self.send(planned["plan_checksum"])
        self.assertEqual(code, 7)
        records = self.state()["transactions"]
        self.assertEqual(records["L1001:qualified"]["status"], "held")
        code, again = self.plan()
        self.assertEqual(code, 8)
        held = {item["transaction_id"]: item["reason"] for item in again["held"]["items"]}
        self.assertEqual(set(held), {"L1001:qualified", "L1002:qualified"})
        self.assertTrue(all(reason.startswith("outcome unknown") for reason in held.values()))
        planned_txs = [t for b in self.state()["last_plan"]["batches"] for chunk in b["transactions"] for t in chunk]
        self.assertEqual(sorted(planned_txs), ["L1003:won", "L1004:booked"])

    def test_consent_denied_row_is_never_in_a_batch(self) -> None:
        code, planned = self.plan()
        self.assertEqual(code, 8)
        self.assertNotIn("L1005:qualified", self.http.validated_transactions())
        self.assertEqual(planned["counts"]["total"]["dropped_consent"], 1)
        self.send(planned["plan_checksum"])
        self.assertNotIn("L1005:qualified", self.http.sent_transactions())
        self.assertNotIn("L1005:qualified", self.state()["transactions"])

    def test_export_edited_between_plan_and_send_is_refused(self) -> None:
        code, planned = self.plan()
        before = self.state_file().read_bytes()
        self.export.write_text(self.export.read_text(encoding="utf-8") + NEW_ROW, encoding="utf-8")
        code, out = self.send(planned["plan_checksum"])
        self.assertEqual(code, 2)
        self.assertIn("export changed", out["error"])
        self.assertEqual(self.http.live, [])
        self.assertEqual(self.state_file().read_bytes(), before)

    def test_checksum_from_another_mapping_account_or_action_is_refused(self) -> None:
        code, planned = self.plan()
        other_dir = self.root / "other"
        other_dir.mkdir()
        shutil.copy(self.export, other_dir / "leads.csv")
        other = other_dir / "config.toml"
        shutil.copy(self.cfg, other)
        text = other.read_text(encoding="utf-8").replace('conversion_action_id = "555"', 'conversion_action_id = "556"')
        text = text.replace('operating_account = "1234567890"', 'operating_account = "1234567891"')
        other.write_text(text, encoding="utf-8")
        code, other_plan = self.plan(other)
        self.assertEqual(code, 8)
        self.assertNotEqual(other_plan["plan_checksum"], planned["plan_checksum"])
        code, out = self.send(other_plan["plan_checksum"])
        self.assertEqual(code, 2)
        self.assertIn("does not match", out["error"])
        self.edit_config('conversion_action_id = "555"', 'conversion_action_id = "557"')
        code, out = self.send(planned["plan_checksum"])
        self.assertEqual(code, 2)
        self.assertIn("config changed", out["error"])
        self.edit_config('conversion_action_id = "557"', 'conversion_action_id = "555"')
        self.edit_config('operating_account = "1234567890"', 'operating_account = "1234567892"')
        code, out = self.send(planned["plan_checksum"])
        self.assertEqual(code, 2)
        self.assertIn("no plan to send", out["error"])
        self.assertEqual(self.http.live, [])

    def test_send_without_confirm_or_with_a_wrong_one_sends_nothing(self) -> None:
        self.plan()
        with self.assertRaises(SystemExit) as raised, contextlib.redirect_stderr(io.StringIO()):
            feedback.main(["send", *self.common()])
        self.assertEqual(raised.exception.code, 2)
        code, out = self.send("0" * 64)
        self.assertEqual(code, 2)
        self.assertEqual(self.http.live, [])

    def test_send_twice_and_after_24_hours_are_refused(self) -> None:
        code, planned = self.plan()
        self.clock = NOW + timedelta(hours=25)
        code, out = self.send(planned["plan_checksum"])
        self.assertEqual(code, 2)
        self.assertIn("older than 24 hours", out["error"])
        self.clock = NOW
        code, _ = self.send(planned["plan_checksum"])
        self.assertEqual(code, 0)
        code, out = self.send(planned["plan_checksum"])
        self.assertEqual(code, 2)
        self.assertIn("already been sent", out["error"])

    def test_three_batches_second_answered_503(self) -> None:
        code, planned = self.plan()
        self.http.live_script = [{"requestId": "req-one"}, http_error(503)]
        code, sent = self.send(planned["plan_checksum"])
        self.assertEqual(code, 7)
        records = self.state()["transactions"]
        self.assertEqual(records["L1001:qualified"]["status"], "received")
        self.assertEqual(records["L1001:qualified"]["request_id"], "req-one")
        self.assertEqual(records["L1004:booked"]["status"], "held")
        self.assertNotIn("L1003:won", records)
        self.assertEqual(sent["not_sent_batches"], ["777"])
        self.assertEqual(len(self.http.live), 2)
        self.assertEqual(self.state()["requests"]["req-one"]["transactions"], ["L1001:qualified", "L1002:qualified"])
        code, again = self.plan()
        self.assertEqual(code, 8)
        self.assertEqual([b["conversion_action_id"] for b in again["batches"]], ["777"])

    def test_crash_between_batches_leaves_a_consistent_state(self) -> None:
        code, planned = self.plan()
        real = conversions.live_run
        calls: list[int] = []

        def flaky(plan: Any, confirm: Any) -> Any:
            calls.append(1)
            if len(calls) == 2:
                raise Interrupted("interrupted")
            return real(plan, confirm)

        with mock.patch.object(conversions, "live_run", side_effect=flaky), self.assertRaises(Interrupted):
            self.send(planned["plan_checksum"])
        records = self.state()["transactions"]
        self.assertEqual(records["L1001:qualified"]["status"], "received")
        self.assertEqual(records["L1004:booked"]["status"], "in_flight")
        self.assertNotIn("L1003:won", records)
        code, again = self.plan()
        self.assertEqual(code, 8)
        held = {item["transaction_id"]: item["reason"] for item in again["held"]["items"]}
        self.assertEqual(held, {"L1004:booked": feedback.HELD_INTERRUPTED})
        self.assertEqual([b["conversion_action_id"] for b in again["batches"]], ["777"])
        code, status = self.status()
        self.assertEqual(status["received_by_stage"], {"qualified": 2})

    def test_kill_after_the_200_and_before_the_state_update_holds_the_batch(self) -> None:
        code, planned = self.plan()
        real = write_guard.write_private_json
        calls: list[int] = []

        def failing(path: Path, obj: Any) -> None:
            calls.append(1)
            if len(calls) == 2:
                raise Interrupted("killed")
            real(path, obj)

        with mock.patch.object(write_guard, "write_private_json", side_effect=failing), self.assertRaises(Interrupted):
            self.send(planned["plan_checksum"])
        self.assertEqual(len(self.http.live), 1)
        self.assertEqual(self.state()["transactions"]["L1001:qualified"]["status"], "in_flight")
        code, again = self.plan()
        self.assertEqual(code, 8)
        held = {item["transaction_id"] for item in again["held"]["items"]}
        self.assertEqual(held, {"L1001:qualified", "L1002:qualified"})
        self.assertEqual([b["conversion_action_id"] for b in again["batches"]], ["666", "777"])

    def test_plan_started_while_the_lock_is_held_exits_2_and_changes_nothing(self) -> None:
        cfg = feedback.parse_config(self.cfg)
        state_path, lock_path = feedback._paths(cfg)
        with feedback._locked(lock_path):
            code, text = self.run_cli("plan", *self.common())
        self.assertEqual(code, 2)
        self.assertIn("another feedback run is in progress", text)
        self.assertFalse(state_path.exists())
        self.assertEqual(self.http.requests, [])

    def test_no_lock_primitive_refuses(self) -> None:
        with mock.patch.object(feedback, "fcntl", None), mock.patch.object(feedback, "msvcrt", None):
            code, text = self.run_cli("plan", *self.common())
        self.assertEqual(code, 2)
        self.assertIn("another feedback run is in progress", text)

    def test_nothing_new_prints_exactly_one_line(self) -> None:
        self.write_export([])
        code, text = self.run_cli("plan", *self.common())
        self.assertEqual(code, 0)
        self.assertEqual(len(text.strip().splitlines()), 1)
        payload = json.loads(text)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["message"], "Nothing new to send.")
        self.assertEqual(payload["counts"]["total"]["held"], 0)

    def test_plan_exits_8_and_wraps_export_text_as_untrusted(self) -> None:
        code, planned = self.plan()
        self.assertEqual(code, 8)
        for name in ("rejected", "changed", "held", "unmapped_stages"):
            self.assertTrue(planned[name]["untrusted"], name)
            self.assertEqual(planned[name]["notice"], feedback.NOTICE)
        self.assertEqual(planned["unmapped_stages"]["items"], [{"value": "Contacted", "rows": 1}])
        self.assertEqual(set(planned["counts"]["total"]), set(feedback.COUNT_KEYS))
        self.assertEqual(set(planned["counts"]["by_stage"]), {"qualified", "booked", "won"})
        self.assertEqual(planned["counts"]["total"]["new"], 4)
        self.assertEqual(planned["counts"]["total"]["with_click_id"], 3)
        self.assertEqual(planned["counts"]["total"]["with_email"], 4)
        self.assertEqual(planned["consent_default"], {"value": None, "rows_applied": 0})
        self.assertIn(f"--confirm {planned['plan_checksum']}", planned["next"])
        self.assertEqual(planned["expires_at"], "2026-12-02T12:00:00+00:00")
        self.assertTrue(any("click-through window" in w["message"] for w in planned["warnings"]))
        self.assertEqual(
            {"rows", "chunks", "checksum", "stage_keys", "conversion_action_id"}, set(planned["batches"][0])
        )

    def test_email_shaped_lead_id_is_refused_and_never_echoed(self) -> None:
        code, text = self.run_cli("plan", *self.common())
        planned = json.loads(text)
        refused = [item for item in planned["rejected"]["items"] if item["row"] == 6]
        self.assertEqual(len(refused), 1)
        self.assertIn("email address", refused[0]["message"])
        self.assertIsNone(refused[0]["transaction_id"])
        self.assertNotIn("example.com", text)

    def test_offline_status_shows_pending_held_and_received(self) -> None:
        code, status = self.status()
        self.assertEqual(status["pending_new"], {"qualified": 2, "booked": 1, "won": 1})
        self.plan_and_send()
        code, status = self.status()
        self.assertEqual(status["received_by_stage"], {"booked": 1, "qualified": 2, "won": 1})
        self.assertFalse(status["last_plan"]["confirmable"])
        self.assertEqual(status["last_send"]["outcome"], "accepted")
        self.assertEqual(status["pending_new"], {"qualified": 0, "booked": 0, "won": 0})
        self.assertNotIn("delivered", json.dumps(status).lower())

    def test_status_gives_the_export_error_and_still_shows_the_rest(self) -> None:
        self.plan_and_send()
        self.export.unlink()
        code, status = self.status()
        self.assertEqual(code, 0)
        self.assertIn("no file matches", status["pending_new"]["error"])
        self.assertEqual(status["received_by_stage"]["qualified"], 2)


class MappingTests(Base):
    def test_mapped_column_missing_from_the_export_is_an_error_naming_it(self) -> None:
        self.edit_config('email = "Email"', 'email = "Mail Address"')
        code, out = self.plan()
        self.assertEqual(code, 2)
        self.assertFalse(out["ok"])
        self.assertTrue(any("Mail Address" in error and "columns.email" in error for error in out["errors"]))
        self.assertEqual(self.http.requests, [])

    def test_a_glob_picks_the_newest_file_and_ties_go_to_the_lexically_last(self) -> None:
        folder = self.work / "exports"
        folder.mkdir()
        first, second = folder / "leads-a.csv", folder / "leads-b.csv"
        shutil.copy(self.export, first)
        shutil.copy(self.export, second)
        self.edit_config('path = "leads.csv"', 'path = "exports/leads-*.csv"')
        os.utime(first, (2_000_000_000, 2_000_000_000))
        os.utime(second, (1_900_000_000, 1_900_000_000))
        code, _ = self.plan()
        self.assertEqual(code, 8)
        self.assertEqual(self.state()["last_plan"]["source"]["path"], str(first.resolve()))
        os.utime(second, (2_000_000_000, 2_000_000_000))
        code, _ = self.plan()
        self.assertEqual(self.state()["last_plan"]["source"]["path"], str(second.resolve()))

    def test_declared_format_must_agree_with_the_file(self) -> None:
        self.edit_config('format = "csv"', 'format = "json"')
        code, out = self.plan()
        self.assertEqual(code, 2)
        self.assertTrue(any("export.format" in error for error in out["errors"]))

    def test_init_copies_the_template_and_refuses_to_overwrite(self) -> None:
        target = self.work / "mapping.toml"
        code, out = self.call("init", "--output", str(target))
        self.assertEqual(code, 0)
        self.assertEqual(target.read_bytes(), (ASSETS_DIR / "feedback-config.example.toml").read_bytes())
        self.assertIn("setup --config", out["next"])
        code, out = self.call("init", "--output", str(target))
        self.assertEqual(code, 2)
        self.assertFalse(out["ok"])

    def test_template_with_placeholders_is_refused_and_filled_in_it_passes(self) -> None:
        target = self.work / "mapping.toml"
        self.call("init", "--output", str(target))
        with self.assertRaises(feedback.InvalidInput) as raised:
            feedback.parse_config(target)
        errors = raised.exception.errors
        self.assertIn("still the template placeholder: replace accounts.operating_account", errors)
        self.assertIn("still the template placeholder: replace stages.qualified.conversion_action_id", errors)
        self.assertIn("still the template placeholder: replace stages.won.conversion_action_id", errors)
        text = target.read_text(encoding="utf-8")
        text = text.replace('operating_account = "0000000000"', 'operating_account = "1234567890"')
        text = text.replace('conversion_action_id = "0000000000"', 'conversion_action_id = "555"', 1)
        text = text.replace('conversion_action_id = "0000000000"', 'conversion_action_id = "777"', 1)
        target.write_text(text, encoding="utf-8")
        cfg = feedback.parse_config(target)
        self.assertEqual(cfg.operating, "1234567890")
        self.assertEqual(cfg.login, "1234567890")
        self.assertEqual(set(cfg.stages), {"qualified", "won"})

    def test_config_errors_name_the_key(self) -> None:
        original = self.cfg.read_text(encoding="utf-8")
        cases = [
            ("version = 1", "version = 2", "version"),
            ("version = 1", "bogus = 1\nversion = 1", "bogus"),
            ('currency = "EUR"', "", "stages.booked.currency"),
            ('match = ["Booked"]', 'match = ["Qualified"]', "also matches"),
            ('value = "Deal value"', 'value = ""', "stages.won.value"),
            ('value = "none"', 'value = "none"\ncurrency = "EUR"', "stages.qualified.currency"),
            ('event_source = "WEB"', 'event_source = ""', "defaults.event_source"),
            ('conversion_action_id = "555"', 'conversion_action_id = "0000000000"', "stages.qualified"),
            ("[stages.qualified]", "[stages.Qualified]", "stages.Qualified"),
            ('lead_id = "Lead ID"', 'lead_id = ""', "columns.lead_id"),
            ('consent = ""', 'consent = "MAYBE"', "defaults.consent"),
        ]
        for old, new, expected in cases:
            self.cfg.write_text(original.replace(old, new, 1), encoding="utf-8")
            with self.assertRaises(feedback.InvalidInput, msg=expected) as raised:
                feedback.parse_config(self.cfg)
            self.assertTrue(
                any(expected in error for error in raised.exception.errors), (expected, raised.exception.errors)
            )

    def test_config_errors_exit_2_with_a_list(self) -> None:
        self.edit_config("version = 1", "version = 3")
        code, out = self.plan()
        self.assertEqual(code, 2)
        self.assertEqual(out["ok"], False)
        self.assertIsInstance(out["errors"], list)

    def test_stage_key_rename_is_refused(self) -> None:
        self.plan_and_send()
        self.edit_config("[stages.qualified]", "[stages.mql]")
        live = len(self.http.live)
        code, out = self.plan()
        self.assertEqual(code, 2)
        self.assertIn("repeat every lead under a new transaction id", out["error"])
        self.assertIn("keeping the old key", out["error"])
        self.assertEqual(len(self.http.live), live)
        self.assertEqual(sorted(self.state()["stage_keys"]), ["booked", "qualified", "won"])

    def test_dropping_a_stage_without_a_lookalike_is_allowed(self) -> None:
        self.plan()
        text = self.cfg.read_text(encoding="utf-8")
        self.cfg.write_text(
            text[: text.index("[stages.booked]")] + text[text.index("[stages.won]") :], encoding="utf-8"
        )
        code, _ = self.plan()
        self.assertEqual(code, 8)
        self.assertEqual(sorted(self.state()["stage_keys"]), ["booked", "qualified", "won"])


class ShapeTests(Base):
    def analyse(self) -> feedback.Analysis:
        cfg = feedback.parse_config(self.cfg)
        return feedback._analyse(cfg, feedback._read_export(cfg).rows)

    def test_history_keeps_every_stage_of_a_lead(self) -> None:
        self.write_export(
            [
                export_row("H1", "Qualified", gclid="gclid-example-h1"),
                export_row("H1", "Booked", "2026-11-26T10:00:00+00:00", gclid="gclid-example-h1"),
            ]
        )
        analysis = self.analyse()
        self.assertEqual([c.tx for c in analysis.candidates], ["H1:qualified", "H1:booked"])
        self.assertEqual(analysis.rejected, [])

    def test_snapshot_rejects_a_lead_in_two_rows_with_different_stages(self) -> None:
        self.edit_config('shape = "history"', 'shape = "snapshot"')
        self.write_export(
            [
                export_row("S1", "Qualified", gclid="gclid-example-s1"),
                export_row("S1", "Booked", gclid="gclid-example-s1"),
                export_row("S2", "Qualified", gclid="gclid-example-s2"),
            ]
        )
        analysis = self.analyse()
        self.assertEqual([c.tx for c in analysis.candidates], ["S2:qualified"])
        self.assertEqual([item["row"] for item in analysis.rejected], [1, 2])

    def test_identical_duplicates_collapse_and_disagreeing_ones_reject_only_that_id(self) -> None:
        self.write_export(
            [
                export_row("D1", gclid="gclid-example-d1"),
                export_row("D2", gclid="gclid-example-d2"),
                export_row("D1", gclid="gclid-example-d1"),
                export_row("D2", gclid="gclid-example-other"),
                export_row("D3", gclid="gclid-example-d3"),
            ]
        )
        analysis = self.analyse()
        self.assertEqual([(c.tx, c.row) for c in analysis.candidates], [("D1:qualified", 1), ("D3:qualified", 5)])
        self.assertEqual(len(analysis.rejected), 1)
        rejected = analysis.rejected[0]
        self.assertEqual(rejected["transaction_id"], "D2:qualified")
        self.assertEqual(rejected["rows"], [2, 4])
        self.assertIn("rows 2 and 4", rejected["message"])

    def test_lead_id_rules(self) -> None:
        cases = {
            "": False,
            "a@b": False,
            "+44 7700 900101": False,
            "020 7946 0958": False,
            "(020) 7946-0958": False,
            "447700900101": True,
            "L-1001": True,
            "12345": True,
        }
        for lead, allowed in cases.items():
            self.assertEqual(feedback._lead_id(lead)[1] is None, allowed, lead)
        self.assertIsNotNone(feedback._lead_id(True)[1])
        self.assertIsNone(feedback._lead_id(1001)[1])

    def test_value_rules(self) -> None:
        self.write_export(
            [
                export_row("V1", "Won", gclid="gclid-example-v1", **{"Deal value": "10", "Currency": "EUR"}),
                export_row("V2", "Won", gclid="gclid-example-v2", **{"Deal value": "10"}),
                export_row("V3", "Won", gclid="gclid-example-v3", **{"Currency": "EUR"}),
                export_row("V4", "Won", gclid="gclid-example-v4"),
                export_row("V5", "Won", gclid="gclid-example-v5", **{"Deal value": "abc", "Currency": "EUR"}),
                export_row("V6", "Booked", gclid="gclid-example-v6", **{"Deal value": "999", "Currency": "USD"}),
            ]
        )
        analysis = self.analyse()
        self.assertEqual([c.tx for c in analysis.candidates], ["V1:won", "V6:booked"])
        self.assertEqual([item["row"] for item in analysis.rejected], [2, 3, 4, 5])
        booked = analysis.candidates[1]
        self.assertEqual(booked.digest, feedback._digest(40.0, "EUR"))
        self.assertEqual(booked.prepared["conversion_value"], 40.0)

    def test_timing_rules(self) -> None:
        click = "click_captured_at"
        self.write_export(
            [
                export_row(
                    "T1",
                    when="2026-11-20T10:00:00+00:00",
                    gclid="gclid-example-t1",
                    **{click: "2026-11-22T10:00:00+00:00"},
                ),
                export_row("T2", gclid="gclid-example-t2", **{click: "2026-08-27T10:00:00+00:00"}),
                export_row("T3", Email="t3@example.com", **{click: "2026-09-22T10:00:00+00:00"}),
                export_row("T4", when="2026-12-05T10:00:00+00:00", gclid="gclid-example-t4"),
                export_row("T5", gclid="gclid-example-t5", **{click: "2026-11-24T10:00:00+00:00"}),
                export_row("T6", when="2026-09-22T10:00:00+00:00", Email="t6@example.com"),
            ]
        )
        code, planned = self.plan()
        self.assertEqual(code, 8)
        messages = {item["row"]: item["message"] for item in planned["rejected"]["items"]}
        self.assertIn("must be after the click", messages[1])
        self.assertIn("up to 90 days after the click", messages[2])
        self.assertIn("up to 63 days after the last click", messages[3])
        self.assertIn("without a click id this tool applies the same limit", messages[3])
        self.assertIn("in the future", messages[4])
        self.assertEqual(sorted(messages), [1, 2, 3, 4])
        self.assertEqual(planned["counts"]["total"]["new"], 2)
        self.assertTrue(any(w.get("rows") == [6] for w in planned["warnings"]))

    def test_a_value_that_cannot_be_sent_exactly_is_rejected(self) -> None:
        values = ["999999999999999.99", "150", "150.00", "0.125", "8400.5"]
        self.write_export(
            [
                export_row(
                    f"V{index}",
                    "Closed won",
                    gclid=f"gclid-example-v{index}",
                    **{"Deal value": value, "Currency": "EUR"},
                )
                for index, value in enumerate(values)
            ]
        )
        code, planned = self.plan()
        self.assertEqual(code, 8, planned)
        messages = {item["row"]: item["message"] for item in planned["rejected"]["items"]}
        self.assertEqual(
            messages,
            {
                1: "the conversion value 999999999999999.99 cannot be sent exactly; "
                "it would arrive as 1000000000000000.0"
            },
        )
        self.assertEqual(planned["counts"]["total"]["new"], 4)
        self.assertEqual(planned["counts"]["total"]["rejected"], 1)

    def test_a_fixed_value_that_cannot_be_sent_exactly_is_a_config_error(self) -> None:
        self.edit_config("value = 40", "value = 999999999999999999")
        with self.assertRaises(feedback.InvalidInput) as raised:
            feedback.parse_config(self.cfg)
        self.assertEqual(
            raised.exception.errors,
            [
                "stages.booked.value: the conversion value 999999999999999999 cannot be sent exactly; "
                "it would arrive as 1e+18"
            ],
        )
        self.edit_config("value = 999999999999999999", "value = 0.125")
        self.assertEqual(feedback.parse_config(self.cfg).stages["booked"].value, 0.125)

    def test_value_digest_is_the_hash_of_value_and_currency_as_sent(self) -> None:
        self.plan_and_send()
        records = self.state()["transactions"]
        self.assertEqual(records["L1003:won"]["value_digest"], feedback._digest(1200.5, "EUR"))
        self.assertEqual(records["L1001:qualified"]["value_digest"], feedback._digest(None, None))
        self.assertEqual(records["L1004:booked"]["value_digest"], feedback._digest(40.0, "EUR"))


class HeldAndStatusTests(Base):
    def hold_first_batch(self) -> None:
        code, planned = self.plan()
        self.http.live_script = [http_error(503)]
        code, _ = self.send(planned["plan_checksum"])
        self.assertEqual(code, 7)

    def test_resolve_as_new_plans_again_and_as_received_does_not(self) -> None:
        self.hold_first_batch()
        code, out = self.call("resolve", "--config", str(self.cfg), "--as", "received", "L1001:qualified")
        self.assertEqual(code, 0, out)
        self.assertTrue(out["transactions"]["untrusted"])
        code, out = self.call("resolve", "--config", str(self.cfg), "--as", "new", "L1002:qualified")
        self.assertEqual(code, 0, out)
        record = self.state()["transactions"]["L1001:qualified"]
        self.assertEqual((record["status"], record["resolved"]), ("received", True))
        self.assertNotIn("L1002:qualified", self.state()["transactions"])
        code, planned = self.plan()
        self.assertEqual(code, 8)
        planned_txs = [t for b in self.state()["last_plan"]["batches"] for chunk in b["transactions"] for t in chunk]
        self.assertIn("L1002:qualified", planned_txs)
        self.assertNotIn("L1001:qualified", planned_txs)

    def test_resolve_refuses_anything_that_is_not_held_and_changes_nothing(self) -> None:
        self.hold_first_batch()
        before = self.state_file().read_bytes()
        code, out = self.call(
            "resolve", "--config", str(self.cfg), "--as", "new", "L1001:qualified", "L1004:booked", "missing:id"
        )
        self.assertEqual(code, 2)
        self.assertTrue(out["errors"]["untrusted"])
        self.assertEqual(len(out["errors"]["items"]), 2)
        self.assertEqual(self.state_file().read_bytes(), before)

    def test_online_status_maps_partial_success_indices_to_transactions(self) -> None:
        code, sent = self.plan_and_send()
        self.assertEqual(code, 0)
        self.http.status = {
            "req-1": {
                "requestStatusPerDestination": [
                    {
                        "requestStatus": "PARTIAL_SUCCESS",
                        "errorInfo": {
                            "errorCounts": [{"reason": "INVALID_VALUE", "recordCount": 1, "recordIndices": [1]}]
                        },
                    }
                ]
            },
            "req-2": {"requestStatusPerDestination": [{"requestStatus": "SUCCESS"}]},
            "req-3": {"requestStatusPerDestination": [{"requestStatus": "PROCESSING"}]},
        }
        code, status = self.status("--online")
        self.assertEqual(code, 0)
        self.assertEqual(
            status["online"], {"processed": 1, "failed": 1, "processing": 1, "unknown": 0, "already_final": 0}
        )
        records = self.state()["transactions"]
        self.assertEqual(records["L1002:qualified"]["status"], "held")
        self.assertEqual(records["L1002:qualified"]["reason"], "failed in processing: INVALID_VALUE")
        self.assertEqual(records["L1001:qualified"]["status"], "received")
        self.assertTrue(records["L1004:booked"]["processed"])
        held = [item["transaction_id"] for item in status["held"]["items"]]
        self.assertEqual(held, ["L1002:qualified"])
        code, status = self.status("--online")
        self.assertEqual([item["transaction_id"] for item in status["held"]["items"]], ["L1002:qualified"])

    def test_online_status_holds_every_transaction_of_a_failed_request(self) -> None:
        self.plan_and_send()
        self.http.status = {
            "req-1": {
                "requestStatusPerDestination": [
                    {"requestStatus": "FAILED", "errorInfo": {"errorCounts": [{"reason": "NO_PERMISSION"}]}}
                ]
            }
        }
        code, status = self.status("--online")
        self.assertEqual(status["online"]["failed"], 1)
        self.assertEqual(status["online"]["unknown"], 2)
        reasons = {item["reason"] for item in status["held"]["items"]}
        self.assertEqual(reasons, {"failed in processing: NO_PERMISSION"})
        self.assertEqual(len(status["held"]["items"]), 2)


class PrivacyAndSourceTests(Base):
    def test_no_state_file_carries_contact_details_raw_or_hashed(self) -> None:
        code, planned = self.plan()
        self.http.live_script = [{"requestId": "req-one"}, http_error(503)]
        self.send(planned["plan_checksum"])
        self.plan()
        self.status("--online")
        needles = set(LEAD_FIXTURE_VALUES)
        for value in LEAD_FIXTURE_VALUES:
            needles.update({sha(value), sha(value.lower()), sha(value.strip())})
        for email in (v for v in LEAD_FIXTURE_VALUES if "@" in v):
            needles.add(gads.sha256_norm(gads.normalize_email_for_ec(email)))
        for phone in (v for v in LEAD_FIXTURE_VALUES if v.startswith("+")):
            needles.add(gads.sha256_norm(gads.normalize_phone_e164(phone)))
            needles.add(gads.normalize_phone_e164(phone))
        files = [p for p in (self.root / "state").rglob("*") if p.is_file()]
        self.assertTrue(any(p.suffix == ".json" and p.parent.name == "feedback" for p in files))
        for path in files:
            text = path.read_bytes().decode("utf-8", errors="replace")
            for needle in needles:
                self.assertNotIn(needle, text, f"{path.name} holds {needle[:12]}")

    def test_the_script_has_no_transport_and_no_comments(self) -> None:
        source = (SCRIPTS_DIR / "feedback.py").read_text(encoding="utf-8")
        for pattern in (r"urllib", r"http\.client", r"call_api", r"(?<![A-Za-z0-9])_send\b", r"api_call"):
            self.assertIsNone(re.search(pattern, source), pattern)
        comments = [line for line in source.splitlines()[5:] if line.lstrip().startswith("#")]
        self.assertEqual(comments, [])

    def test_help_runs(self) -> None:
        with self.assertRaises(SystemExit) as raised, contextlib.redirect_stdout(io.StringIO()) as out:
            feedback.main(["--help"])
        self.assertEqual(raised.exception.code, 0)
        self.assertIn("plan", out.getvalue())


class StateHistoryTests(Base):
    def drop_stage(self, name: str) -> None:
        text = self.cfg.read_text(encoding="utf-8")
        start = text.index(f"[stages.{name}]")
        following = text.find("\n[stages.", start + 1)
        end = len(text) if following == -1 else following + 1
        self.cfg.write_text(text[:start] + text[end:], encoding="utf-8")

    def feedback_dir(self) -> Path:
        return self.root / "state" / "google-ads-skill" / "feedback"

    def test_retiring_a_key_then_adding_its_label_under_a_new_key_is_refused(self) -> None:
        self.plan_and_send()
        self.drop_stage("qualified")
        code, _ = self.plan()
        self.assertIn(code, (0, 8))
        self.assertEqual(self.state()["stage_keys"]["qualified"], ["qualified"])
        extra = '\n[stages.qual]\nmatch = ["Qualified"]\nconversion_action_id = "555"\nvalue = "none"\n'
        self.cfg.write_text(self.cfg.read_text(encoding="utf-8") + extra, encoding="utf-8")
        live = len(self.http.live)
        code, out = self.plan()
        self.assertEqual(code, 2)
        for word in ("'qual'", "'qualified'", "qualified"):
            self.assertIn(word, out["error"])
        self.assertIn("repeat every lead under a new transaction id", out["error"])
        self.assertEqual(len(self.http.live), live)

    def rename_qualified(self, extra: str = "") -> None:
        self.edit_config('[stages.qualified]\nmatch = ["Qualified"]', f'[stages.mql]\n{extra}match = ["Qualified"]')

    def test_takes_over_lets_a_new_key_claim_the_labels_of_a_removed_key(self) -> None:
        self.plan_and_send()
        self.rename_qualified()
        code, out = self.plan()
        self.assertEqual(code, 2)
        self.assertIn("repeat every lead under a new transaction id", out["error"])
        self.edit_config("[stages.mql]\n", '[stages.mql]\ntakes_over = ["qualified"]\n')
        self.edit_config('conversion_action_id = "555"', 'conversion_action_id = "888"')
        live = len(self.http.live)
        code, out = self.plan()
        self.assertEqual(code, 8, out)
        self.assertEqual(out["counts"]["by_stage"]["mql"]["new"], 2)
        self.assertEqual(len(self.http.live), live)
        code, sent = self.send(out["plan_checksum"])
        self.assertEqual(code, 0, sent)
        self.assertEqual(
            sorted(tx for tx in self.state()["transactions"] if tx.endswith(":mql")), ["L1001:mql", "L1002:mql"]
        )

    def test_takes_over_to_the_same_action_is_refused(self) -> None:
        self.plan_and_send()
        self.rename_qualified('takes_over = ["qualified"]\n')
        live = len(self.http.live)
        code, out = self.plan()
        self.assertEqual(code, 2, out)
        self.assertIn(
            "stage key 'mql' cannot take over 'qualified': both report to conversion action 555", out["error"]
        )
        self.assertIn("Point 'mql' at a new conversion action.", out["error"])
        self.assertEqual(len(self.http.live), live)

    def test_takes_over_to_a_new_action_is_allowed_and_announced_with_the_count(self) -> None:
        self.plan_and_send()
        self.rename_qualified('takes_over = ["qualified"]\n')
        self.edit_config('conversion_action_id = "555"', 'conversion_action_id = "888"')
        code, out = self.plan()
        self.assertEqual(code, 8, out)
        self.assertEqual(
            out["takes_over"],
            [{"stage": "mql", "from": "qualified", "conversion_action_id": "888", "already_sent_leads": 2}],
        )
        message = (
            "Stage mql takes over qualified: 2 lead(s) already sent under qualified will be sent again, "
            "under mql, to conversion action 888."
        )
        self.assertIn({"row": None, "field": "takes_over", "message": message}, out["warnings"])

    def test_takes_over_with_no_recorded_action_is_refused(self) -> None:
        self.plan_and_send()
        state = self.state()
        for record in state["transactions"].values():
            record.pop("action", None)
        self.state_file().write_text(json.dumps(state), encoding="utf-8")
        self.rename_qualified('takes_over = ["qualified"]\n')
        self.edit_config('conversion_action_id = "555"', 'conversion_action_id = "888"')
        code, out = self.plan()
        self.assertEqual(code, 2, out)
        self.assertIn("does not record which conversion action 'qualified' was sent to", out["error"])
        self.assertIn("Keep the old key.", out["error"])

    def test_takes_over_does_not_loosen_any_other_refusal(self) -> None:
        self.plan_and_send()
        self.rename_qualified('takes_over = ["another_old_key"]\n')
        code, out = self.plan()
        self.assertEqual(code, 2)
        self.assertIn("'qualified'", out["error"])

    def test_takes_over_must_be_stage_key_shaped_and_not_a_current_key(self) -> None:
        for label, value in (
            ("not a list", '"qualified"'),
            ("not text", "[5]"),
            ("bad shape", '["Old Key"]'),
            ("current key", '["won"]'),
        ):
            with self.subTest(label):
                shutil.copy(FIXTURES / "config.toml", self.cfg)
                self.edit_config("[stages.qualified]\n", f"[stages.qualified]\ntakes_over = {value}\n")
                code, out = self.plan()
                self.assertEqual(code, 2)
                self.assertTrue(any("stages.qualified.takes_over" in item for item in out["errors"]), out)

    def test_a_mapping_nothing_was_sent_under_can_still_be_corrected(self) -> None:
        code, _ = self.plan()
        self.assertEqual(code, 8)
        self.edit_config("[stages.qualified]", "[stages.mql]")
        code, planned = self.plan()
        self.assertEqual(code, 8, planned)
        self.assertEqual(self.state()["stage_keys"]["mql"], ["qualified"])
        self.assertEqual(self.state()["stage_keys"]["qualified"], ["qualified"])

    def test_an_existing_key_that_adds_a_label_of_a_retired_sent_key_is_refused(self) -> None:
        self.plan_and_send()
        self.drop_stage("booked")
        code, _ = self.plan()
        self.assertIn(code, (0, 8))
        self.edit_config('match = ["Closed won", "Won"]', 'match = ["Closed won", "Won", "Booked"]')
        code, out = self.plan()
        self.assertEqual(code, 2)
        self.assertIn("'won'", out["error"])
        self.assertIn("'booked'", out["error"])
        self.assertIn("booked", out["error"])

    def test_the_state_file_follows_the_account_not_the_folder(self) -> None:
        self.plan_and_send()
        moved = self.root / "moved"
        moved.mkdir()
        shutil.copy(self.cfg, moved / "config.toml")
        shutil.copy(self.export, moved / "leads.csv")
        self.assertEqual(self.state_file(moved / "config.toml"), self.state_file())
        code, out = self.plan(moved / "config.toml")
        self.assertEqual(code, 0, out)
        self.assertFalse(out["history"]["first_run"])
        self.assertEqual(out["history"]["state_path"], str(self.state_file()))

    def test_the_history_survives_every_spelling_of_the_export_path(self) -> None:
        self.plan_and_send()
        self.assertEqual(self.state_file().name, "1234567890.json")
        current = "leads.csv"
        for spelling in ("./leads.csv", str(self.export), "*.csv", "leads.csv"):
            with self.subTest(spelling=spelling):
                self.edit_config(f'path = "{current}"', f'path = "{spelling}"')
                current = spelling
                code, out = self.plan()
                self.assertEqual(code, 0, out)
                self.assertFalse(out["history"]["first_run"])
                self.assertEqual(out["counts"]["total"]["new"], 0)

    def test_a_config_moved_with_another_export_spelling_keeps_the_history(self) -> None:
        self.plan_and_send()
        moved = self.root / "elsewhere"
        moved.mkdir()
        shutil.copy(self.export, moved / "leads.csv")
        text = self.cfg.read_text(encoding="utf-8").replace('path = "leads.csv"', 'path = "./*.csv"')
        (moved / "config.toml").write_text(text, encoding="utf-8")
        code, out = self.plan(moved / "config.toml")
        self.assertEqual(code, 0, out)
        self.assertFalse(out["history"]["first_run"])

    def test_feed_name_is_an_unknown_key(self) -> None:
        for value in ('"crm-a"', '""', "5"):
            with self.subTest(value=value):
                self.edit_config('login_account = ""', f'login_account = ""\nfeed_name = {value}')
                code, out = self.plan()
                self.assertEqual(code, 2)
                self.assertIn("accounts.feed_name: unknown key", out["errors"])
                shutil.copy(FIXTURES / "config.toml", self.cfg)
        self.assertEqual(self.http.live, [])

    def test_a_deleted_state_is_flagged_as_a_first_run_with_a_warning(self) -> None:
        self.plan_and_send()
        self.state_file().unlink()
        code, out = self.plan()
        self.assertEqual(code, 8)
        self.assertEqual(out["history"], {"state_path": str(self.state_file()), "first_run": True})
        expected = {
            "row": None,
            "field": "history",
            "message": (
                f"No send history exists for this account at {self.state_file()}. Every stage in this export will "
                "be sent as new. Sending conversions that were already uploaded (from another computer, another "
                "config, or before the state file was lost) duplicates them. Check before you confirm."
            ),
        }
        self.assertIn(expected, out["warnings"])

    def test_a_plan_that_was_never_sent_still_warns_on_the_next_plan(self) -> None:
        code, first = self.plan()
        self.assertTrue(first["history"]["first_run"])
        code, again = self.plan()
        self.assertEqual(code, 8)
        self.assertTrue(again["history"]["first_run"])
        self.assertEqual(len([w for w in again["warnings"] if w["field"] == "history"]), 1)

    def test_a_state_with_sends_is_not_a_first_run(self) -> None:
        self.plan_and_send()
        self.write_export([export_row("R9", gclid="gclid-example-r9")])
        code, out = self.plan()
        self.assertEqual(code, 8, out)
        self.assertFalse(out["history"]["first_run"])
        self.assertFalse([w for w in out["warnings"] if w["field"] == "history"])

    def test_first_run_warns_even_for_recent_stages(self) -> None:
        self.clock = datetime(2026, 11, 28, 0, 0, tzinfo=UTC)
        self.write_export([export_row("R1", when="2026-11-27T10:00:00+00:00", gclid="gclid-example-r1")])
        code, out = self.plan()
        self.assertEqual(code, 8, out)
        self.assertTrue(out["history"]["first_run"])
        warned = [w for w in out["warnings"] if w["field"] == "history"]
        self.assertEqual(
            warned,
            [
                {
                    "row": None,
                    "field": "history",
                    "message": (
                        f"No send history exists for this account at {self.state_file()}. Every stage in this "
                        "export will be sent as new. Sending conversions that were already uploaded (from another "
                        "computer, another config, or before the state file was lost) duplicates them. "
                        "Check before you confirm."
                    ),
                }
            ],
        )

    def test_a_stage_moved_to_another_action_says_what_was_skipped(self) -> None:
        self.plan_and_send()
        sent = sum(1 for tx in self.state()["transactions"] if tx.endswith(":qualified"))
        self.assertGreater(sent, 0)
        self.edit_config('conversion_action_id = "555"', 'conversion_action_id = "556"')
        message = (
            f"{sent} lead(s) at stage qualified were already sent to conversion action 555 and are not sent to 556. "
            'To start a series on 556, add a new stage key for it with takes_over = ["qualified"].'
        )
        expected = {"row": None, "field": "conversion_action", "message": message}
        code, out = self.plan()
        self.assertEqual(code, 0, out)
        self.assertEqual(out["message"], "Nothing new to send.")
        self.assertEqual(out["counts"]["by_stage"]["qualified"]["skipped_other_action"], sent)
        self.assertEqual(out["counts"]["by_stage"]["booked"]["skipped_other_action"], 0)
        self.assertEqual(out["counts"]["total"]["skipped_other_action"], sent)
        self.assertEqual(out["warnings"].count(expected), 1)
        self.assertEqual(len([w for w in out["warnings"] if w["field"] == "conversion_action"]), 1)
        self.export.write_text(self.export.read_text(encoding="utf-8") + NEW_ROW, encoding="utf-8")
        code, out = self.plan()
        self.assertEqual(code, 8, out)
        self.assertEqual(out["counts"]["by_stage"]["qualified"]["skipped_other_action"], sent)
        self.assertEqual(out["counts"]["total"]["skipped_other_action"], sent)
        self.assertEqual(out["warnings"].count(expected), 1)

    def test_a_record_without_an_action_is_not_counted_as_another_action(self) -> None:
        self.plan_and_send()
        state = self.state()
        for record in state["transactions"].values():
            record.pop("action", None)
        self.state_file().write_text(json.dumps(state), encoding="utf-8")
        self.edit_config('conversion_action_id = "555"', 'conversion_action_id = "556"')
        code, out = self.plan()
        self.assertEqual(code, 0, out)
        self.assertEqual(out["counts"]["total"]["skipped_other_action"], 0)
        self.assertFalse([w for w in out["warnings"] if w["field"] == "conversion_action"])

    def test_two_stages_on_one_action_are_warned_in_plan_and_setup(self) -> None:
        self.edit_config('conversion_action_id = "666"', 'conversion_action_id = "555"')
        message = (
            "Stages booked, qualified report to conversion action 555: "
            "a lead that reaches both counts twice on that action."
        )
        expected = {"row": None, "field": "conversion_action", "message": message}
        code, out = self.plan()
        self.assertEqual(code, 8, out)
        self.assertEqual(out["warnings"].count(expected), 1)
        code, setup = self.call("setup", *self.common())
        self.assertEqual(code, 0)
        ids = [item["id"] for item in setup["checks"]]
        self.assertEqual(ids.index("stages_share_action"), ids.index("stages_valid") + 1)
        check = setup["checks"][ids.index("stages_share_action")]
        self.assertEqual(check["state"], "action_required")
        self.assertEqual(check["detail"], message)
        self.assertEqual(
            check["remediation"], "Give each stage its own conversion action unless counting a lead twice is intended."
        )
        self.assertEqual(setup["result"], "action_required")
        shutil.copy(FIXTURES / "config.toml", self.cfg)
        code, setup = self.call("setup", *self.common())
        check = {item["id"]: item for item in setup["checks"]}["stages_share_action"]
        self.assertEqual(check["state"], "pass")
        self.assertEqual(check["detail"], "Each stage reports to its own conversion action.")
        code, out = self.plan()
        self.assertFalse([w for w in out["warnings"] if w["message"].startswith("Stages ")])

    def test_a_state_file_that_is_not_valid_is_refused(self) -> None:
        self.plan()
        path = self.state_file()
        good = json.loads(path.read_text(encoding="utf-8"))
        cases = {
            "version 99": {**good, "version": 99},
            "missing version": {key: value for key, value in good.items() if key != "version"},
            "version text": {**good, "version": "1"},
            "version bool": {**good, "version": True},
            "version float": {**good, "version": 1.0},
            "transaction text": {**good, "transactions": {"L1:qualified": "received"}},
            "request list": {**good, "requests": {"req-1": []}},
        }
        for label, data in cases.items():
            with self.subTest(label):
                path.write_text(json.dumps(data), encoding="utf-8")
                before = path.read_bytes()
                code, out = self.plan()
                self.assertEqual(code, 2)
                self.assertIn("the feedback state file is not valid; nothing was changed", out["error"])
                self.assertEqual(path.read_bytes(), before)

    @unittest.skipIf(os.name == "nt", "POSIX modes")
    def test_a_loose_feedback_directory_is_refused(self) -> None:
        folder = self.feedback_dir()
        folder.parent.mkdir(parents=True)
        folder.parent.chmod(0o700)
        folder.mkdir()
        folder.chmod(0o777)
        code, out = self.plan()
        self.assertEqual(code, 2)
        self.assertIn(str(folder), out["error"])
        self.assertIn("chmod 700", out["error"])
        self.assertEqual(list(folder.iterdir()), [])
        self.assertEqual(self.http.requests, [])

    @unittest.skipIf(os.name == "nt", "POSIX modes")
    def test_a_loose_state_directory_is_refused(self) -> None:
        folder = self.feedback_dir()
        folder.mkdir(parents=True)
        folder.chmod(0o700)
        folder.parent.chmod(0o755)
        code, out = self.plan()
        self.assertEqual(code, 2)
        self.assertIn(str(folder.parent), out["error"])
        self.assertIn("chmod 700", out["error"])

    @unittest.skipIf(os.name == "nt", "POSIX modes")
    def test_a_symlinked_feedback_directory_is_refused(self) -> None:
        elsewhere = self.root / "elsewhere"
        elsewhere.mkdir()
        elsewhere.chmod(0o700)
        base = self.root / "state" / "google-ads-skill"
        base.mkdir(parents=True)
        base.chmod(0o700)
        (base / "feedback").symlink_to(elsewhere, target_is_directory=True)
        code, out = self.plan()
        self.assertEqual(code, 2)
        self.assertIn(str(base / "feedback"), out["error"])
        self.assertEqual(list(elsewhere.iterdir()), [])

    @unittest.skipIf(os.name == "nt", "POSIX symlinks")
    def test_a_symlinked_lock_file_is_refused(self) -> None:
        cfg = feedback.parse_config(self.cfg)
        _, lock = feedback._paths(cfg)
        lock.parent.mkdir(parents=True)
        lock.parent.parent.chmod(0o700)
        lock.parent.chmod(0o700)
        target = self.root / "victim.lock"
        lock.symlink_to(target)
        code, out = self.plan()
        self.assertEqual(code, 2)
        self.assertIn(str(lock), out["error"])
        self.assertFalse(target.exists())


class InputRuleTests(Base):
    def use_json(self, rows: list[dict[str, Any]]) -> None:
        self.edit_config('path = "leads.csv"', 'path = "leads.json"')
        self.edit_config('format = "csv"', 'format = "json"')
        (self.work / "leads.json").write_text(json.dumps(rows), encoding="utf-8")
        self.export.unlink()

    def test_non_text_cells_in_a_json_export_are_rejected_and_never_sent(self) -> None:
        bad = [{"zzmarker": 1}, ["zzmarker"], True, 12345]
        rows = [export_row("Jok", gclid="gclid-example-ok")]
        expected: dict[int, str] = {}
        for column, name in (("gclid", "columns.gclid"), ("Email", "columns.email")):
            for value in bad:
                lead = f"J{len(rows)}"
                fields = {"gclid": "gclid-example-ok", column: value} if column == "Email" else {column: value}
                rows.append(export_row(lead, **fields))
                expected[len(rows)] = name
        self.use_json(rows)
        code, text = self.run_cli("plan", *self.common())
        self.assertEqual(code, 8, text)
        self.assertNotIn("zzmarker", text)
        planned = json.loads(text)
        messages = {item["row"]: item["message"] for item in planned["rejected"]["items"]}
        for row, name in expected.items():
            self.assertEqual(messages[row], f"{name}: must be text in the export", row)
        self.assertEqual(self.http.validated_transactions(), ["Jok:qualified"])

    def test_numbers_are_accepted_only_for_the_lead_id_and_the_value(self) -> None:
        rows = [
            export_row(1001, gclid="gclid-example-n1"),
            export_row("N2", "Won", gclid="gclid-example-n2", **{"Deal value": 150.5, "Currency": "EUR"}),
            export_row("N3", "Won", gclid="gclid-example-n3", **{"Deal value": True, "Currency": "EUR"}),
            export_row("N4", gclid="gclid-example-n4", Phone=7700900101),
        ]
        self.use_json(rows)
        code, text = self.run_cli("plan", *self.common())
        self.assertEqual(code, 8, text)
        messages = {item["row"]: item["message"] for item in json.loads(text)["rejected"]["items"]}
        self.assertEqual(messages[3], "columns.value: must be text in the export")
        self.assertEqual(messages[4], "columns.phone: must be text in the export")
        self.assertEqual(sorted(self.http.validated_transactions()), ["1001:qualified", "N2:won"])

    def test_an_integral_float_lead_id_is_the_whole_number_and_any_other_float_is_rejected(self) -> None:
        rows = [
            export_row(1002.0, gclid="gclid-example-f1"),
            export_row(1002.5, gclid="gclid-example-f2"),
        ]
        self.use_json(rows)
        code, text = self.run_cli("plan", *self.common())
        self.assertEqual(code, 8, text)
        messages = {item["row"]: item["message"] for item in json.loads(text)["rejected"]["items"]}
        self.assertEqual(messages[2], "the lead id must be text or a whole number")
        self.assertEqual(self.http.validated_transactions(), ["1002:qualified"])
        self.assertEqual(feedback._lead_id(1002.0), ("1002", None))
        self.assertEqual(feedback._lead_id(-3.0)[0], "-3")
        for value in (1002.5, float("inf"), float("nan")):
            self.assertEqual(feedback._lead_id(value), ("", "the lead id must be text or a whole number"))

    def test_a_non_text_consent_cell_is_rejected_with_a_message_that_says_how_to_convert(self) -> None:
        rows = [
            export_row("Cok", gclid="gclid-example-c0"),
            export_row("C1", gclid="gclid-example-c1", consent_ad_user_data=True),
            export_row("C2", gclid="gclid-example-c2", consent_ad_personalization=False),
            export_row("C3", gclid="gclid-example-c3", consent_ad_user_data=1),
        ]
        self.use_json(rows)
        code, text = self.run_cli("plan", *self.common())
        self.assertEqual(code, 8, text)
        messages = {item["row"]: item["message"] for item in json.loads(text)["rejected"]["items"]}
        tail = ": must be the text GRANTED, DENIED or UNSPECIFIED; convert true and false in the export"
        self.assertEqual(messages[2], "columns.consent_ad_user_data" + tail)
        self.assertEqual(messages[3], "columns.consent_ad_personalization" + tail)
        self.assertEqual(messages[4], "columns.consent_ad_user_data" + tail)
        self.assertEqual(self.http.validated_transactions(), ["Cok:qualified"])

    def test_phone_like_lead_ids_starting_with_00_are_refused(self) -> None:
        for lead in ("00447700900101", "0012345678", "001234567890123", "00123456"):
            self.assertIn("phone number", feedback._lead_id(lead)[1] or "", lead)
        for lead in ("0012345", "0044770090010123", "L0044770090", "100447700900101"):
            self.assertIsNone(feedback._lead_id(lead)[1], lead)

    def test_duplicates_that_differ_only_in_formatting_collapse(self) -> None:
        cfg = feedback.parse_config(self.cfg)
        pairs = {
            "P1": [
                export_row("P1", "Won", gclid="gclid-example-p1", **{"Deal value": "150", "Currency": "EUR"}),
                export_row("P1", "Won", gclid="gclid-example-p1", **{"Deal value": "150.00", "Currency": "EUR"}),
            ],
            "P2": [
                export_row("P2", gclid="gclid-example-p2", Email="Pat@Example.com"),
                export_row("P2", "QUALIFIED", gclid="gclid-example-p2", Email=" pat@example.com "),
            ],
            "P3": [
                export_row("P3", "Booked", gclid="gclid-example-p3", Currency="gbp"),
                export_row("P3", "Booked", gclid="gclid-example-p3", Currency="GBP"),
            ],
            "P4": [
                export_row("P4", gclid="gclid-example-p4", Phone="+44 7700 900101"),
                export_row("P4", gclid="gclid-example-p4", Phone="+44-7700-900101"),
            ],
            "P5": [
                export_row("P5", gclid="gclid-example-p5", when="2026-11-25T10:00:00+00:00"),
                export_row("P5", gclid="gclid-example-p5", when="2026-11-25T11:00:00+01:00"),
            ],
        }
        rows = [row for items in pairs.values() for row in items]
        self.write_export(rows)
        analysis = feedback._analyse(cfg, feedback._read_export(cfg).rows)
        self.assertEqual(analysis.rejected, [])
        self.assertEqual(sorted(c.tx.split(":")[0] for c in analysis.candidates), ["P1", "P2", "P3", "P4", "P5"])
        first_rows = {c.tx.split(":")[0]: c.row for c in analysis.candidates}
        self.assertEqual(first_rows["P1"], 1)
        self.assertEqual(first_rows["P2"], 3)

    def test_duplicates_with_a_different_value_are_still_rejected(self) -> None:
        cfg = feedback.parse_config(self.cfg)
        self.write_export(
            [
                export_row("Q1", "Won", gclid="gclid-example-q1", **{"Deal value": "150", "Currency": "EUR"}),
                export_row("Q1", "Won", gclid="gclid-example-q1", **{"Deal value": "160", "Currency": "EUR"}),
            ]
        )
        analysis = feedback._analyse(cfg, feedback._read_export(cfg).rows)
        self.assertEqual(analysis.candidates, [])
        self.assertEqual(analysis.rejected[0]["rows"], [1, 2])

    def test_a_rejected_row_says_when_its_phone_was_skipped(self) -> None:
        self.write_export(
            [
                export_row("W1", gclid="gclid-example-w1"),
                export_row("W3", Phone="07700 900101"),
                export_row("W4", Email="[not-an-email]"),
            ]
        )
        code, planned = self.plan()
        self.assertEqual(code, 8)
        messages = {item["row"]: item["message"] for item in planned["rejected"]["items"]}
        self.assertTrue(messages[2].startswith("identifier: no identifier"), messages[2])
        self.assertTrue(messages[2].endswith(f"; phone: {feedback.PHONE_WARNING}"), messages[2])
        self.assertIn("; email: email could not be normalised and was skipped.", messages[3])


class OutputTests(Base):
    def test_nothing_new_lists_what_was_rejected_and_changed(self) -> None:
        self.plan_and_send()
        text = self.export.read_text(encoding="utf-8").replace("1200.50", "1500.00")
        self.export.write_text(text, encoding="utf-8")
        code, text = self.run_cli("plan", *self.common())
        self.assertEqual(code, 0)
        self.assertEqual(len(text.strip().splitlines()), 1)
        out = json.loads(text)
        self.assertEqual(out["message"], "Nothing new to send.")
        for name in ("rejected", "changed", "held", "unmapped_stages"):
            self.assertTrue(out[name]["untrusted"], name)
            self.assertEqual(out[name]["notice"], feedback.NOTICE)
        self.assertEqual([item["row"] for item in out["rejected"]["items"]], [6])
        self.assertEqual([item["transaction_id"] for item in out["changed"]["items"]], ["L1003:won"])
        self.assertEqual(out["unmapped_stages"]["items"], [{"value": "Contacted", "rows": 1}])
        self.assertEqual(out["held"]["items"], [])
        self.assertEqual(out["history"], {"state_path": str(self.state_file()), "first_run": False})
        self.assertEqual(out["counts"]["total"]["changed"], 1)
        self.assertEqual(out["counts"]["total"]["rejected"], 1)

    def test_an_export_without_data_rows_adds_a_warning(self) -> None:
        for text in ("", ",".join(HEADER) + "\n"):
            with self.subTest(text=text[:5]):
                self.export.write_text(text, encoding="utf-8")
                code, out = self.call("plan", *self.common())
                self.assertEqual(code, 0, out)
                self.assertIn(
                    {"row": None, "field": "export", "message": "The export has no data rows."}, out["warnings"]
                )

    def test_status_lists_rejected_and_changed_without_google_or_state_writes(self) -> None:
        code, status = self.status()
        self.assertEqual([item["row"] for item in status["rejected"]["items"]], [6])
        self.assertTrue(status["rejected"]["untrusted"])
        self.assertTrue(status["changed"]["untrusted"])
        self.assertEqual(status["changed"]["items"], [])
        self.assertEqual(self.http.requests, [])
        self.assertFalse(self.state_file().exists())
        self.plan_and_send()
        text = self.export.read_text(encoding="utf-8").replace("1200.50", "1500.00")
        self.export.write_text(text, encoding="utf-8")
        before = self.state_file().read_bytes()
        live = len(self.http.requests)
        code, status = self.status()
        self.assertEqual([item["transaction_id"] for item in status["changed"]["items"]], ["L1003:won"])
        self.assertEqual(len(self.http.requests), live)
        self.assertEqual(self.state_file().read_bytes(), before)

    def test_status_pending_new_counts_what_plan_would_count_as_new(self) -> None:
        self.write_export(
            [
                export_row("K1", gclid="gclid-example-k1", click_captured_at="2026-11-26T10:00:00+00:00"),
                export_row("K2", gclid="gclid-example-k2"),
                export_row("K3", gclid="gclid-example-k3", consent_ad_user_data="DENIED"),
                export_row("K4", Phone="07700 900101"),
            ]
        )
        code, planned = self.plan()
        self.assertEqual(code, 8, planned)
        rejected = {item["transaction_id"] for item in planned["rejected"]["items"]}
        self.assertIn("K1:qualified", rejected)
        self.assertEqual(planned["counts"]["by_stage"]["qualified"]["new"], 1)
        code, status = self.status()
        self.assertEqual(status["pending_new"]["qualified"], 1)
        self.assertEqual(
            status["pending_new"], {key: item["new"] for key, item in planned["counts"]["by_stage"].items()}
        )

    def test_status_applies_consent_drops_and_prepare_errors(self) -> None:
        self.write_export(
            [
                export_row("C1", gclid="gclid-example-c1"),
                export_row("C2", Phone="07700 900101"),
                export_row("C3", gclid="gclid-example-c3", consent_ad_user_data="DENIED"),
            ]
        )
        code, status = self.status()
        self.assertEqual([item["row"] for item in status["rejected"]["items"]], [2])
        self.assertEqual(self.http.requests, [])

    def test_plan_shows_the_values_per_stage_and_currency(self) -> None:
        code, planned = self.plan()
        self.assertEqual(code, 8)
        self.assertEqual(
            planned["values"],
            [
                {
                    "stage": "booked",
                    "currency": "EUR",
                    "count": 1,
                    "total": "40.0",
                    "min": "40.0",
                    "median": "40.0",
                    "max": "40.0",
                    "outlier": False,
                },
                {
                    "stage": "won",
                    "currency": "EUR",
                    "count": 1,
                    "total": "1200.5",
                    "min": "1200.5",
                    "median": "1200.5",
                    "max": "1200.5",
                    "outlier": False,
                },
            ],
        )
        self.assertFalse([w for w in planned["warnings"] if w["field"] == "value"])

    def test_a_value_more_than_100_times_the_median_is_flagged(self) -> None:
        values = ["10", "10", "5000", "12"]
        rows = [
            export_row(f"O{i}", "Won", gclid=f"gclid-example-o{i}", **{"Deal value": value, "Currency": "EUR"})
            for i, value in enumerate(values)
        ]
        self.write_export(rows)
        code, planned = self.plan()
        self.assertEqual(code, 8)
        entry = planned["values"][0]
        self.assertEqual(
            entry,
            {
                "stage": "won",
                "currency": "EUR",
                "count": 4,
                "total": "5032.0",
                "min": "10.0",
                "median": "11.0",
                "max": "5000.0",
                "outlier": True,
            },
        )
        message = (
            "In stage won, the largest EUR value (5000.0) is more than 100 times the median (11.0). "
            "Check the value column and the decimal point before you confirm."
        )
        self.assertIn({"row": None, "field": "value", "message": message}, planned["warnings"])

    def won_values(self, values: list[str], currency: str = "USD") -> dict[str, Any]:
        rows = [
            export_row(f"V{i}", "Won", gclid=f"gclid-example-v{i}", **{"Deal value": value, "Currency": currency})
            for i, value in enumerate(values)
        ]
        self.write_export(rows)
        code, planned = self.plan()
        self.assertEqual(code, 8, planned)
        return planned

    def requested_values(self) -> list[Decimal]:
        return [
            Decimal(repr(event["conversionValue"]))
            for request in self.http.requests
            if request["body"] and request["body"]["validateOnly"] is True
            for event in request["body"]["events"]
        ]

    def test_plan_values_are_exact_and_not_rounded(self) -> None:
        entry = self.won_values(["0.125", "1.005", "2.675"])["values"][0]
        self.assertEqual(
            (entry["total"], entry["min"], entry["median"], entry["max"]), ("3.805", "0.125", "1.005", "2.675")
        )
        self.assertFalse(entry["outlier"])

    def test_large_plan_values_equal_what_the_request_carries(self) -> None:
        entry = self.won_values(["123456789012345.67", "999999999999999.9"])["values"][0]
        sent = sorted(self.requested_values())
        self.assertEqual(len(sent), 2)
        self.assertEqual(Decimal(entry["min"]), sent[0])
        self.assertEqual(Decimal(entry["max"]), sent[1])
        self.assertEqual(Decimal(entry["total"]), sum(sent))
        self.assertEqual(Decimal(entry["median"]), sum(sent) / 2)
        for key in ("total", "min", "median", "max"):
            self.assertNotIn("e", entry[key].lower())

    def test_a_zero_median_with_a_positive_maximum_is_an_outlier(self) -> None:
        planned = self.won_values(["0", "0", "500"], "EUR")
        entry = planned["values"][0]
        self.assertEqual((entry["median"], entry["max"], entry["outlier"]), ("0.0", "500.0", True))
        self.assertTrue([w for w in planned["warnings"] if w["field"] == "value"])

    def test_all_zero_values_are_not_an_outlier(self) -> None:
        self.assertFalse(self.won_values(["0", "0"], "EUR")["values"][0]["outlier"])

    def test_a_plan_dated_in_the_future_is_not_sent(self) -> None:
        code, planned = self.plan()
        self.clock = NOW - timedelta(minutes=5)
        code, status = self.status()
        self.assertFalse(status["last_plan"]["confirmable"])
        code, out = self.send(planned["plan_checksum"])
        self.assertEqual(code, 2)
        self.assertIn("the plan is dated in the future; run plan again. Nothing was sent.", out["error"])
        self.assertEqual(self.http.live, [])

    def test_status_online_polls_old_requests_and_skips_final_ones(self) -> None:
        self.plan_and_send()
        done = {"requestStatusPerDestination": [{"requestStatus": "SUCCESS"}]}
        self.http.status = {"req-1": done, "req-2": done, "req-3": done}
        self.clock = NOW + timedelta(days=8)
        code, status = self.status("--online")
        self.assertEqual(
            status["online"], {"processed": 3, "failed": 0, "processing": 0, "unknown": 0, "already_final": 0}
        )
        polled = len([r for r in self.http.requests if r["method"] == "GET"])
        self.assertEqual(polled, 3)
        self.assertTrue(all(item["final"] for item in self.state()["requests"].values()))
        code, status = self.status("--online")
        self.assertEqual(
            status["online"], {"processed": 0, "failed": 0, "processing": 0, "unknown": 0, "already_final": 3}
        )
        self.assertEqual(len([r for r in self.http.requests if r["method"] == "GET"]), polled)

    def test_a_request_still_processing_is_polled_again(self) -> None:
        self.plan_and_send()
        self.http.status = {"req-1": {"requestStatusPerDestination": [{"requestStatus": "PROCESSING"}]}}
        self.status("--online")
        self.assertFalse(self.state()["requests"]["req-1"].get("final"))
        before = len([r for r in self.http.requests if r["method"] == "GET"])
        self.status("--online")
        self.assertEqual(len([r for r in self.http.requests if r["method"] == "GET"]), before + 3)

    def test_status_wraps_export_error_text_as_untrusted(self) -> None:
        self.export.write_text(",".join([*HEADER, "Lead ID"]) + "\n", encoding="utf-8")
        code, status = self.status()
        self.assertEqual(code, 0)
        self.assertTrue(status["pending_new"]["error"]["untrusted"])
        self.assertEqual(status["pending_new"]["error"]["notice"], feedback.NOTICE)
        cfg = feedback.parse_config(self.cfg)
        error = feedback._pending_new(cfg, feedback._blank_state())["error"]
        self.assertTrue(error["untrusted"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
