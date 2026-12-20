"""Tests for conversions.py (Data Manager API offline conversion uploads). Offline, mocked HTTP."""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import ssl
import stat
import sys
import tempfile
import unittest
import urllib.error
from datetime import UTC, datetime
from email.message import Message
from pathlib import Path
from typing import Any
from unittest import mock

if sys.version_info < (3, 11):  # noqa: UP036
    sys.exit("google-ads-skill needs Python 3.11+.")

TESTS_DIR = Path(__file__).resolve().parent
SCRIPTS_DIR = TESTS_DIR.parent / "skills" / "google-ads" / "scripts"
FIXTURES = TESTS_DIR / "fixtures"
sys.path.insert(0, str(SCRIPTS_DIR))

import conversions  # noqa: E402
import gads  # noqa: E402
import write_guard  # noqa: E402

NOW = datetime(2026, 11, 29, 12, 0, tzinfo=UTC)

# Field names copied from https://datamanager.googleapis.com/$discovery/rest?version=v1 (schemas of the same names).
SCHEMA = {
    "IngestEventsRequest": {"encryptionInfo", "destinations", "validateOnly", "encoding", "events", "consent"},
    "Destination": {"operatingAccount", "linkedAccount", "loginAccount", "productDestinationId", "reference"},
    "ProductAccount": {"accountId", "accountType", "product"},
    "Event": {
        "userId",
        "transactionId",
        "eventSource",
        "userData",
        "currency",
        "conversionValue",
        "eventLocation",
        "adIdentifiers",
        "destinationReferences",
        "additionalEventParameters",
        "userProperties",
        "callInfo",
        "appInstanceId",
        "clientId",
        "conversionCount",
        "consent",
        "cartData",
        "customVariables",
        "experimentalFields",
        "thirdPartyUserData",
        "eventTimestamp",
        "lastUpdatedTimestamp",
        "eventName",
        "eventDeviceInfo",
    },  # fmt: skip
    "UserData": {"userIdentifiers"},
    "UserIdentifier": {"address", "phoneNumber", "emailAddress"},
    "AddressInfo": {"administrativeArea", "addressLine", "city", "familyName", "regionCode", "givenName", "postalCode"},
    "Consent": {"adPersonalization", "adUserData"},
    "AdIdentifiers": {
        "visitorPpid",
        "dclid",
        "sessionAttributes",
        "gbraid",
        "landingPageDeviceInfo",
        "mobileDeviceId",
        "encryptedUserIds",
        "matchId",
        "leadId",
        "ppid",
        "wbraid",
        "impressionId",
        "gclid",
    },  # fmt: skip
}
CONSENT_ENUM = {"CONSENT_STATUS_UNSPECIFIED", "CONSENT_GRANTED", "CONSENT_DENIED"}


def sha(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def run_main(argv: list[str]) -> tuple[int, dict]:
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(io.StringIO()):
        code = conversions.main(argv)
    text = buf.getvalue()
    return code, (json.loads(text) if text.strip() else {})


def good_row(**overrides: str) -> dict[str, str]:
    row = {
        "event_time": "2026-11-20T10:00:00Z",
        "transaction_id": "t-1",
        "gclid": "gclid-example-1",
        "consent_ad_user_data": "GRANTED",
        "consent_ad_personalization": "GRANTED",
    }
    row.update(overrides)
    return row


def http_error(status: int, payload: Any = None, retry_after: float | None = None) -> urllib.error.HTTPError:
    headers = Message()
    if retry_after is not None:
        headers["Retry-After"] = str(retry_after)
    body = json.dumps(payload if payload is not None else {"error": {"message": "placeholder"}}).encode()
    return urllib.error.HTTPError("https://example.com", status, "placeholder", headers, io.BytesIO(body))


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
    def __init__(self, script: list[Any] | None = None) -> None:
        self.script = list(script or [])
        self.requests: list[dict[str, Any]] = []

    def __call__(self, req: Any, timeout: float | None = None) -> FakeResponse:
        body = json.loads(req.data) if req.data else None
        self.requests.append(
            {
                "url": req.full_url,
                "method": req.get_method(),
                "body": body,
                "authorization": req.get_header("Authorization"),
            }
        )
        item = self.script.pop(0) if self.script else {}
        if isinstance(item, BaseException):
            raise item
        if isinstance(item, bytes):
            return FakeResponse(item)
        return FakeResponse(json.dumps(item).encode())

    @property
    def live(self) -> list[dict[str, Any]]:
        return [r for r in self.requests if r["body"] and r["body"]["validateOnly"] is False]


class NormalisationTests(unittest.TestCase):
    def test_non_gmail_email_hash_vector(self) -> None:
        norm = gads.normalize_email_for_ec("  Ada.Lovelace@Example.com ")
        self.assertEqual(norm, "ada.lovelace@example.com")
        self.assertEqual(gads.sha256_norm(norm), "e814ff3dc480a94c7ce9334062ec4733c75a002f4bcec0197f62ffea64059e2f")

    def test_gmail_email_drops_dots_and_plus_tag(self) -> None:
        for domain in ("gmail.com", "googlemail.com"):
            raw = "Jane.Doe+ads" + "@" + domain.upper()
            self.assertEqual(gads.normalize_email_for_ec(raw), "janedoe" + "@" + domain)
        norm = gads.normalize_email_for_ec("Jane.Doe+ads" + "@" + "Gmail.com")
        self.assertEqual(gads.sha256_norm(norm), "d6117306485ed0e50afab3ac871e98f81699151f30281527d63ff5f233656c69")

    def test_phone_e164_and_hash(self) -> None:
        self.assertEqual(gads.normalize_phone_e164("(555) 010-0100", "1"), "+15550100100")
        self.assertEqual(gads.normalize_phone_e164("+1 555 010 0200"), "+15550100200")
        self.assertEqual(
            gads.sha256_norm("+15550100100"), "e54d0c436486638a52c63894af2b2c2d5fa395441fa879df310cdbe87db907e9"
        )

    def test_rows_use_the_shared_hash_helpers(self) -> None:
        rows = [
            good_row(
                email="Ada.Lovelace@Example.com",
                phone="(555) 010-0100",
                first_name="Ada",
                last_name="Lovelace",
                postal_code="93940",
                country="us",
            )
        ]
        events = conversions.prepare_rows(rows, NOW, country_code="1")["events"]
        ids = events[0][1]["userData"]["userIdentifiers"]
        self.assertEqual(ids[0], {"emailAddress": sha("ada.lovelace@example.com")})
        self.assertEqual(ids[1], {"phoneNumber": sha("+15550100100")})
        self.assertEqual(
            ids[2]["address"],
            {"givenName": sha("ada"), "familyName": sha("lovelace"), "regionCode": "US", "postalCode": "93940"},
        )


class BuildTests(unittest.TestCase):
    def fixture_result(self) -> dict:
        rows, errors = conversions.load_rows(FIXTURES / "conversions.csv")
        self.assertEqual(errors, [])
        return conversions.prepare_rows(rows, NOW)

    def test_fixture_drops_denied_row_and_keeps_others(self) -> None:
        result = self.fixture_result()
        self.assertEqual([n for n, _ in result["events"]], [1, 2, 3])
        self.assertEqual([d["row"] for d in result["dropped"]], [4])
        self.assertEqual(result["errors"], [])

    def test_request_body_matches_discovery_schema(self) -> None:
        events = self.fixture_result()["events"]
        reqs = conversions.build_requests(
            events,
            operating_account="1234567890",
            login_account="1234567890",
            conversion_action_id="555",
            validate_only=True,
        )
        self.assertEqual(len(reqs), 1)
        body = reqs[0]["body"]
        self.assertLessEqual(set(body), SCHEMA["IngestEventsRequest"])
        self.assertEqual(body["encoding"], "HEX")
        self.assertIs(body["validateOnly"], True)
        dest = body["destinations"][0]
        self.assertLessEqual(set(dest), SCHEMA["Destination"])
        self.assertEqual(dest["productDestinationId"], "555")
        self.assertEqual(dest["operatingAccount"], {"accountType": "GOOGLE_ADS", "accountId": "1234567890"})
        for event in body["events"]:
            self.assertLessEqual(set(event), SCHEMA["Event"])
            self.assertLessEqual(set(event.get("adIdentifiers", {})), SCHEMA["AdIdentifiers"])
            self.assertLessEqual(set(event.get("consent", {})), SCHEMA["Consent"])
            self.assertTrue(set(event.get("consent", {}).values()) <= CONSENT_ENUM)
            for ident in event.get("userData", {}).get("userIdentifiers", []):
                self.assertLessEqual(set(ident), SCHEMA["UserIdentifier"])
                if "address" in ident:
                    self.assertLessEqual(set(ident["address"]), SCHEMA["AddressInfo"])
        first = body["events"][0]
        self.assertEqual(first["eventTimestamp"], "2026-11-20T22:30:00Z")
        self.assertEqual(first["transactionId"], "lead-1001:won")
        self.assertEqual(first["adIdentifiers"], {"gclid": "Cj0KCQexample001"})
        self.assertEqual(first["conversionValue"], 1500.5)
        self.assertEqual(first["currency"], "USD")
        self.assertEqual(first["eventSource"], "WEB")
        self.assertEqual(first["consent"], {"adUserData": "CONSENT_GRANTED", "adPersonalization": "CONSENT_GRANTED"})
        self.assertEqual(first["userData"]["userIdentifiers"][1], {"phoneNumber": sha("+15550100100")})

    def test_click_id_precedence_sends_only_one(self) -> None:
        rows = [good_row(gclid="g", wbraid="w", gbraid="b")]
        result = conversions.prepare_rows(rows, NOW)
        self.assertEqual(result["events"][0][1]["adIdentifiers"], {"gclid": "g"})
        self.assertTrue(any(w["field"] == "click_id" for w in result["warnings"]))

    def test_chunking_at_2000(self) -> None:
        rows = [good_row(transaction_id=f"t-{i}") for i in range(4001)]
        events = conversions.prepare_rows(rows, NOW)["events"]
        reqs = conversions.build_requests(
            events,
            operating_account="1234567890",
            login_account="1234567890",
            conversion_action_id="5",
            validate_only=True,
        )
        self.assertEqual([len(r["body"]["events"]) for r in reqs], [2000, 2000, 1])
        self.assertEqual(reqs[1]["row_ids"][0], 2001)

    def test_default_consent_is_request_level(self) -> None:
        events = conversions.prepare_rows(
            [good_row(consent_ad_user_data="", consent_ad_personalization="")], NOW, "GRANTED"
        )
        reqs = conversions.build_requests(
            events["events"],
            operating_account="1234567890",
            login_account="1234567890",
            conversion_action_id="5",
            validate_only=True,
            default_consent="GRANTED",
        )
        self.assertEqual(
            reqs[0]["body"]["consent"], {"adUserData": "CONSENT_GRANTED", "adPersonalization": "CONSENT_GRANTED"}
        )


class LintTests(unittest.TestCase):
    def codes(self, rows: list[dict[str, str]], key: str = "errors", **kw: str) -> list[tuple[str, str]]:
        result = conversions.prepare_rows(rows, NOW, kw.get("default_consent"))
        return [(item["field"], item["message"]) for item in result[key]]

    def test_future_event_time(self) -> None:
        self.assertIn("event_time", [f for f, _ in self.codes([good_row(event_time="2026-12-30T10:00:00Z")])])

    def test_missing_and_naive_event_time(self) -> None:
        self.assertEqual([f for f, _ in self.codes([good_row(event_time="")])], ["event_time"])
        self.assertEqual([f for f, _ in self.codes([good_row(event_time="2026-11-20 10:00:00")])], ["event_time"])

    def test_no_identifier(self) -> None:
        rows = [good_row(gclid="")]
        self.assertIn("identifier", [f for f, _ in self.codes(rows)])

    def test_unusable_email_only_is_no_identifier(self) -> None:
        rows = [good_row(gclid="", email="not-an-email")]
        self.assertIn("identifier", [f for f, _ in self.codes(rows)])
        self.assertIn("email", [f for f, _ in self.codes(rows, "warnings")])

    def test_duplicate_transaction_id(self) -> None:
        rows = [good_row(), good_row(gclid="other")]
        self.assertEqual([f for f, _ in self.codes(rows)], ["transaction_id"])

    def test_missing_transaction_id(self) -> None:
        errors = self.codes([good_row(transaction_id="")])
        self.assertIn(("transaction_id", "transaction_id is required by this tool."), errors)

    def test_value_without_currency_and_bad_value(self) -> None:
        self.assertIn("currency", [f for f, _ in self.codes([good_row(conversion_value="10")])])
        self.assertIn(
            "conversion_value", [f for f, _ in self.codes([good_row(conversion_value="abc", currency="USD")])]
        )

    def test_bad_consent_value(self) -> None:
        self.assertIn("consent_ad_user_data", [f for f, _ in self.codes([good_row(consent_ad_user_data="MAYBE")])])

    def test_denied_consent_drops_row(self) -> None:
        result = conversions.prepare_rows(
            [good_row(consent_ad_user_data="DENIED"), good_row(transaction_id="t-2")], NOW
        )
        self.assertEqual([d["row"] for d in result["dropped"]], [1])
        self.assertEqual(result["dropped"][0]["reason"], "ad_user_data consent is DENIED; not sent")
        self.assertEqual([n for n, _ in result["events"]], [2])

    def test_default_consent_denied_drops_rows_without_consent(self) -> None:
        rows = [good_row(consent_ad_user_data="", consent_ad_personalization="")]
        result = conversions.prepare_rows(rows, NOW, "DENIED")
        self.assertEqual(len(result["dropped"]), 1)
        self.assertEqual(result["events"], [])

    def test_old_gclid_warning(self) -> None:
        rows = [good_row(event_time="2026-08-01T10:00:00Z")]
        self.assertIn("event_time", [f for f, _ in self.codes(rows, "warnings")])

    def test_old_identifier_only_warning(self) -> None:
        rows = [good_row(gclid="", email="ada@example.com", event_time="2026-09-01T10:00:00Z")]
        msgs = [m for f, m in self.codes(rows, "warnings") if f == "event_time"]
        self.assertTrue(msgs and "identifier-only" in msgs[0])

    def test_young_rows_have_no_age_warning(self) -> None:
        self.assertEqual([f for f, _ in self.codes([good_row()], "warnings")], [])

    def test_missing_consent_warns_without_stating_a_legal_rule(self) -> None:
        rows = [good_row(consent_ad_user_data="", consent_ad_personalization="")]
        warnings = conversions.prepare_rows(rows, NOW)["warnings"]
        message = next(w["message"] for w in warnings if w["field"] == "consent")
        self.assertEqual(
            message,
            "1 row(s) have no ad_user_data consent. Google may not use them for ads; see "
            "https://developers.google.com/data-manager/api/reference/rest/v1/Consent. "
            "Add consent_ad_user_data, or pass --default-consent.",
        )
        self.assertNotIn("EEA", message)
        self.assertEqual(conversions.prepare_rows(rows, NOW, "GRANTED")["warnings"], [])
        self.assertFalse(hasattr(conversions, "CONSENT_NOTE"))

    def test_partial_address_warns(self) -> None:
        self.assertIn("address", [f for f, _ in self.codes([good_row(first_name="Ada")], "warnings")])

    def test_lint_cli_exit_codes(self) -> None:
        code, out = run_main(["lint", "--input", str(FIXTURES / "conversions.csv")])
        self.assertEqual(code, 2)
        self.assertEqual(out["dropped"][0]["row"], 4)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "rows.jsonl"
            path.write_text(json.dumps(good_row()) + "\n", encoding="utf-8")
            code, out = run_main(["lint", "--input", str(path)])
            self.assertEqual((code, out["ok"]), (0, True))
            path.write_text(json.dumps(good_row(event_time="2099-01-01T00:00:00Z")) + "\n", encoding="utf-8")
            self.assertEqual(run_main(["lint", "--input", str(path)])[0], 2)


class MoneyTests(unittest.TestCase):
    def event_for(self, **overrides: Any) -> dict[str, Any]:
        result = conversions.prepare_rows([good_row(**overrides)], NOW)
        return {"events": result["events"], "errors": result["errors"]}

    def test_money_matrix(self) -> None:
        cases = [
            ("value only", {"conversion_value": "10"}, "currency"),
            ("currency only", {"currency": "EUR"}, "conversion_value"),
            ("both absent", {}, None),
            ("zero with currency", {"conversion_value": "0", "currency": "EUR"}, None),
            ("NaN", {"conversion_value": "NaN", "currency": "EUR"}, "conversion_value"),
            ("inf", {"conversion_value": "inf", "currency": "EUR"}, "conversion_value"),
            ("true", {"conversion_value": True, "currency": "EUR"}, "conversion_value"),
            ("negative", {"conversion_value": "-1", "currency": "EUR"}, "conversion_value"),
            ("thousands separator", {"conversion_value": "1,000", "currency": "EUR"}, "conversion_value"),
            ("lowercase currency", {"conversion_value": "5", "currency": "usd"}, None),
            ("short currency", {"conversion_value": "5", "currency": "US"}, "currency"),
        ]
        for name, overrides, error_field in cases:
            with self.subTest(name):
                out = self.event_for(**overrides)
                if error_field:
                    self.assertEqual([e["field"] for e in out["errors"]], [error_field])
                    self.assertEqual(out["events"], [])
                else:
                    self.assertEqual(out["errors"], [])
                    self.assertEqual(len(out["events"]), 1)

    def test_money_fields_in_the_event(self) -> None:
        neither = self.event_for()["events"][0][1]
        self.assertNotIn("conversionValue", neither)
        self.assertNotIn("currency", neither)
        zero = self.event_for(conversion_value="0", currency="EUR")["events"][0][1]
        self.assertEqual((zero["conversionValue"], zero["currency"]), (0.0, "EUR"))
        self.assertIsInstance(zero["conversionValue"], float)
        lower = self.event_for(conversion_value="5", currency="usd")["events"][0][1]
        self.assertEqual(lower["currency"], "USD")

    def test_json_true_is_rejected_from_a_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "rows.json"
            path.write_text(json.dumps([good_row(conversion_value=True, currency="EUR")]), encoding="utf-8")
            rows, errors = conversions.load_rows(path)
            self.assertEqual(errors, [])
            result = conversions.prepare_rows(rows, NOW)
            self.assertEqual([e["field"] for e in result["errors"]], ["conversion_value"])


class InputTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def write(self, name: str, text: str) -> Path:
        path = self.root / name
        path.write_text(text, encoding="utf-8")
        return path

    def test_duplicate_headers_after_normalising(self) -> None:
        path = self.write("rows.csv", "Email,email ,event_time\na@example.com,b@example.com,2026-11-20T10:00:00Z\n")
        rows, errors = conversions.load_rows(path)
        self.assertEqual(rows, [])
        self.assertEqual(
            errors,
            [{"row": 1, "field": "email", "message": "duplicate column 'email' after trimming and lower-casing"}],
        )

    def test_empty_header_name(self) -> None:
        _, errors = conversions.load_rows(self.write("rows.csv", "event_time,,gclid\n1,2,3\n"))
        self.assertEqual(errors[0]["message"], "empty column name")

    def test_row_with_surplus_cells(self) -> None:
        path = self.write("rows.csv", "event_time,gclid\n2026-11-20T10:00:00Z,g1\n2026-11-20T10:00:00Z,g2,extra\n")
        rows, errors = conversions.load_rows(path)
        self.assertEqual(len(rows), 1)
        self.assertEqual([e["row"] for e in errors], [2])

    def test_short_rows_fill_with_empty_values(self) -> None:
        rows, errors = conversions.load_rows(self.write("rows.csv", "event_time,gclid\n2026-11-20T10:00:00Z\n"))
        self.assertEqual((errors, rows), ([], [{"event_time": "2026-11-20T10:00:00Z", "gclid": ""}]))

    def test_quoted_newline_survives(self) -> None:
        path = self.write("rows.csv", 'event_time,note,gclid\n2026-11-20T10:00:00Z,"line one\nline two",g1\n')
        rows, errors = conversions.load_rows(path)
        self.assertEqual(errors, [])
        self.assertEqual(rows[0]["note"], "line one\nline two")
        self.assertEqual(rows[0]["gclid"], "g1")

    def test_json_non_object_element(self) -> None:
        _, errors = conversions.load_rows(self.write("rows.json", json.dumps([good_row(), 7])))
        self.assertEqual([(e["row"], e["field"]) for e in errors], [(2, "")])

    def test_json_duplicate_key(self) -> None:
        _, errors = conversions.load_rows(self.write("rows.json", '[{"gclid": "a", "gclid": "b"}]'))
        self.assertEqual(len(errors), 1)
        self.assertIsNone(errors[0]["row"])
        self.assertIn("'gclid'", errors[0]["message"])

    def test_json_keys_colliding_after_normalising(self) -> None:
        _, errors = conversions.load_rows(self.write("rows.json", '[{"Gclid": "a", "gclid ": "b"}]'))
        self.assertEqual([(e["row"], e["field"]) for e in errors], [(1, "gclid")])

    def test_json_keys_are_normalised(self) -> None:
        rows, errors = conversions.load_rows(self.write("rows.json", '[{" GCLID ": "a"}]'))
        self.assertEqual((errors, rows), ([], [{"gclid": "a"}]))

    def test_jsonl_bad_line_carries_its_row_number(self) -> None:
        text = json.dumps(good_row()) + "\n\nnot json\n" + json.dumps(good_row(transaction_id="t-2")) + "\n"
        rows, errors = conversions.load_rows(self.write("rows.jsonl", text))
        self.assertEqual(len(rows), 2)
        self.assertEqual([e["row"] for e in errors], [2])

    def test_structural_errors_stop_the_command_with_exit_2(self) -> None:
        path = self.write("rows.csv", "gclid,GCLID\na,b\n")
        for command in ("lint", "build", "upload"):
            with self.subTest(command):
                extra = (
                    [] if command == "lint" else ["--operating-account", "1234567890", "--conversion-action-id", "5"]
                )
                with mock.patch.object(gads, "load_config", return_value={}):
                    code, out = run_main([command, "--input", str(path), *extra])
                self.assertEqual(code, 2)
                self.assertFalse(out["ok"])
                self.assertEqual(len(out["errors"]), 1)

    def test_lint_reads_the_input_once(self) -> None:
        path = self.write("rows.jsonl", json.dumps(good_row()) + "\n")
        real = Path.read_text
        calls: list[Path] = []

        def counting(self: Path, *args: Any, **kwargs: Any) -> str:
            if self == path:
                calls.append(self)
            return real(self, *args, **kwargs)

        with mock.patch.object(Path, "read_text", counting):
            code, out = run_main(["lint", "--input", str(path)])
        self.assertEqual((code, out["rows_checked"]), (0, 1))
        self.assertEqual(len(calls), 1)


class ConsentTests(unittest.TestCase):
    def test_personalisation_denied_alone_is_sent_and_warns_about_user_data(self) -> None:
        rows = [good_row(consent_ad_user_data="", consent_ad_personalization="DENIED")]
        result = conversions.prepare_rows(rows, NOW)
        self.assertEqual([n for n, _ in result["events"]], [1])
        self.assertEqual(result["events"][0][1]["consent"], {"adPersonalization": "CONSENT_DENIED"})
        warning = next(w for w in result["warnings"] if w["field"] == "consent")
        self.assertEqual((warning["row"], warning["rows"]), (None, [1]))
        self.assertIn("1 row(s) have no ad_user_data consent.", warning["message"])

    def test_user_data_denied_is_absent_from_every_request(self) -> None:
        rows = [good_row(consent_ad_user_data="DENIED"), good_row(transaction_id="t-2")]
        result = conversions.prepare_rows(rows, NOW)
        reqs = conversions.build_requests(
            result["events"],
            operating_account="1234567890",
            login_account="1234567890",
            conversion_action_id="5",
            validate_only=True,
        )
        sent = [e["transactionId"] for r in reqs for e in r["body"]["events"]]
        self.assertEqual(sent, ["t-2"])

    def test_default_denied_with_row_user_data_granted_is_sent(self) -> None:
        rows = [good_row(consent_ad_user_data="GRANTED", consent_ad_personalization="")]
        result = conversions.prepare_rows(rows, NOW, "DENIED")
        self.assertEqual([n for n, _ in result["events"]], [1])
        self.assertEqual(result["events"][0][1]["consent"], {"adUserData": "CONSENT_GRANTED"})
        self.assertEqual(result["dropped"], [])

    def test_explicit_unspecified_counts_as_unspecified(self) -> None:
        result = conversions.prepare_rows([good_row(consent_ad_user_data="UNSPECIFIED")], NOW, "GRANTED")
        self.assertEqual(result["consent"]["ad_user_data"]["unspecified"], 1)
        self.assertTrue(any(w["field"] == "consent" for w in result["warnings"]))

    def test_summary_counts(self) -> None:
        rows = [
            good_row(transaction_id="a"),
            good_row(transaction_id="b", consent_ad_user_data="DENIED"),
            good_row(transaction_id="c", consent_ad_user_data="", consent_ad_personalization=""),
            good_row(transaction_id="d", consent_ad_user_data="UNSPECIFIED"),
        ]
        result = conversions.prepare_rows(rows, NOW)
        self.assertEqual(
            result["consent"],
            {"ad_user_data": {"granted": 1, "denied": 1, "unspecified": 2}, "dropped": 1},
        )


class EventSourceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def test_six_values_are_accepted(self) -> None:
        for source in write_guard.EVENT_SOURCES:
            with self.subTest(source):
                result = conversions.prepare_rows([good_row()], NOW, event_source=source)
                self.assertEqual(result["events"][0][1]["eventSource"], source)

    def test_row_value_overrides_the_flag(self) -> None:
        result = conversions.prepare_rows([good_row(event_source=" in_store ")], NOW, event_source="APP")
        self.assertEqual(result["events"][0][1]["eventSource"], "IN_STORE")

    def test_invalid_row_value_is_refused_even_with_a_valid_flag(self) -> None:
        result = conversions.prepare_rows([good_row(event_source="CRM")], NOW, event_source="APP")
        self.assertEqual(result["events"], [])
        self.assertEqual(
            result["errors"],
            [
                {
                    "row": 1,
                    "field": "event_source",
                    "message": "event_source 'CRM' is not one of WEB, APP, IN_STORE, PHONE, MESSAGE, OTHER.",
                }
            ],
        )

    def test_invalid_flag_value_is_an_argument_error(self) -> None:
        path = self.root / "rows.jsonl"
        path.write_text(json.dumps(good_row()) + "\n", encoding="utf-8")
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as caught:
            conversions.main(["lint", "--input", str(path), "--event-source", "CRM"])
        self.assertEqual(caught.exception.code, 2)

    def test_identical_across_lint_build_and_upload(self) -> None:
        path = self.root / "rows.jsonl"
        path.write_text(json.dumps(good_row()) + "\n", encoding="utf-8")
        flags = ["--event-source", "IN_STORE"]
        accounts = ["--operating-account", "1234567890", "--conversion-action-id", "5"]
        self.assertEqual(run_main(["lint", "--input", str(path), *flags])[0], 0)
        code, built = run_main(["build", "--input", str(path), *accounts, *flags])
        self.assertEqual(code, 0)
        self.assertEqual([e["eventSource"] for e in built["requests"][0]["events"]], ["IN_STORE"])
        http = FakeHttp()
        env = {"XDG_STATE_HOME": str(self.root / "state"), "HOME": str(self.root)}
        with (
            mock.patch.dict(os.environ, env),
            mock.patch.object(gads, "load_config", return_value={}),
            mock.patch.object(gads, "credential_fingerprint", return_value="fingerprint-1"),
            mock.patch.object(gads, "mint_access_token", return_value="token-placeholder"),
            mock.patch("urllib.request.urlopen", http),
        ):
            code, out = run_main(
                ["upload", "--input", str(path), *accounts, *flags, "--ledger", str(self.root / "ledger.jsonl")]
            )
        self.assertEqual(code, 0)
        self.assertEqual([e["eventSource"] for e in http.requests[0]["body"]["events"]], ["IN_STORE"])


class IdTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "rows.jsonl"
        self.path.write_text(json.dumps(good_row()) + "\n", encoding="utf-8")

    def build(self, operating: str, action: str = "5", *extra: str) -> tuple[int, dict]:
        return run_main(
            [
                "build",
                "--input",
                str(self.path),
                "--operating-account",
                operating,
                "--conversion-action-id",
                action,
                *extra,
            ]
        )

    def test_dashed_operating_account_is_accepted_and_normalised(self) -> None:
        code, out = self.build("123-456-7890", "5", "--login-account", "000-000-0000")
        self.assertEqual(code, 0)
        dest = out["requests"][0]["destinations"][0]
        self.assertEqual(dest["operatingAccount"]["accountId"], "1234567890")
        self.assertEqual(dest["loginAccount"]["accountId"], "0000000000")

    def test_login_account_defaults_to_the_operating_account(self) -> None:
        _, out = self.build("1234567890")
        self.assertEqual(out["requests"][0]["destinations"][0]["loginAccount"]["accountId"], "1234567890")

    def test_bad_account_ids_are_refused_with_the_flag_name(self) -> None:
        for value in ("12345678901", "１２３４５６７８９０", "abcdefghij", "", "123-456-789"):
            with self.subTest(value):
                code, out = self.build(value)
                self.assertEqual(code, 2)
                self.assertTrue(out["error"].startswith("--operating-account: "))
        code, out = self.build("1234567890", "5", "--login-account", "12345")
        self.assertEqual(code, 2)
        self.assertTrue(out["error"].startswith("--login-account: "))

    def test_bad_conversion_action_ids_are_refused(self) -> None:
        for value in ("0", "customers/1234567890/conversionActions/5", "", "-5", "5a"):
            with self.subTest(value):
                code, out = self.build("1234567890", value)
                self.assertEqual(code, 2)
                self.assertTrue(out["error"].startswith("--conversion-action-id: "))


class PhoneTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.path = self.root / "rows.jsonl"
        self.path.write_text(json.dumps(good_row(phone="07700 900123")) + "\n", encoding="utf-8")
        env = mock.patch.dict(os.environ, {"HOME": str(self.root)})
        env.start()
        self.addCleanup(env.stop)
        for key in [k for k in os.environ if k.startswith("GOOGLE_ADS_")]:
            del os.environ[key]

    def build(self, *extra: str) -> tuple[int, dict]:
        return run_main(
            [
                "build",
                "--input",
                str(self.path),
                "--operating-account",
                "1234567890",
                "--conversion-action-id",
                "5",
                *extra,
            ]
        )

    def phone_ids(self, out: dict) -> list[dict]:
        event = out["requests"][0]["events"][0]
        return [i for i in event["userData"]["userIdentifiers"] if "phoneNumber" in i] if "userData" in event else []

    def test_country_code_flag_hashes_the_national_number(self) -> None:
        code, out = self.build("--country-code", "44")
        self.assertEqual(code, 0)
        self.assertEqual(self.phone_ids(out), [{"phoneNumber": sha("+447700900123")}])

    def test_without_a_country_code_the_phone_is_skipped_with_an_explanation(self) -> None:
        code, out = self.build()
        self.assertEqual(code, 0)
        self.assertEqual(self.phone_ids(out), [])
        phone = next(w for w in out["warnings"] if w["field"] == "phone")
        self.assertEqual(
            phone["message"],
            "phone was skipped: no country code is set and it has no leading +. "
            "Write it with + and the country code (for example +44 20 7946 0958), "
            "or set --country-code or GOOGLE_ADS_PHONE_COUNTRY_CODE.",
        )

    def test_a_number_that_breaks_the_country_rules_is_explained(self) -> None:
        self.path.write_text(json.dumps(good_row(phone="079460958")) + "\n", encoding="utf-8")
        _, out = self.build("--country-code", "44")
        phone = next(w for w in out["warnings"] if w["field"] == "phone")
        self.assertIn("phone was skipped: it does not fit the rules for country code 44.", phone["message"])

    def test_environment_variable_supplies_the_country_code(self) -> None:
        with mock.patch.dict(os.environ, {"GOOGLE_ADS_PHONE_COUNTRY_CODE": "44"}):
            code, out = self.build()
        self.assertEqual(code, 0)
        self.assertEqual(self.phone_ids(out), [{"phoneNumber": sha("+447700900123")}])

    def test_a_bad_country_code_is_a_validation_error(self) -> None:
        code, out = self.build("--country-code", "abc")
        self.assertEqual(code, 2)
        self.assertIn("country calling code", out["error"])

    def test_lint_and_build_without_config_never_touch_the_default_config(self) -> None:
        unreadable = self.root / "missing" / ".google-ads.yaml"
        with (
            mock.patch.object(gads, "DEFAULT_CONFIG_PATH", unreadable),
            mock.patch.object(gads, "load_config", side_effect=AssertionError("config must not be read")),
        ):
            self.assertEqual(run_main(["lint", "--input", str(self.path)])[0], 0)
            self.assertEqual(self.build()[0], 0)


class UploadCase(unittest.TestCase):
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
        self.sleeps: list[float] = []
        self.mint = mock.Mock(side_effect=lambda cfg, force=False: "token-2" if force else "token-1")
        patches = [
            mock.patch.object(gads, "load_config", return_value={}),
            mock.patch.object(gads, "credential_fingerprint", return_value="fingerprint-1"),
            mock.patch.object(gads, "mint_access_token", self.mint),
            mock.patch("urllib.request.urlopen", self.http),
            mock.patch.object(conversions.time, "sleep", side_effect=self.sleeps.append),
        ]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)
        self.ledger = self.root / "ledger.jsonl"
        self.input = self.root / "rows.jsonl"
        self.write_rows(3)
        self.base = [
            "--operating-account", "1234567890", "--conversion-action-id", "555", "--ledger", str(self.ledger),
        ]  # fmt: skip

    def write_rows(self, count: int, path: Path | None = None, **overrides: str) -> None:
        rows = [good_row(transaction_id=f"t-{i}", **overrides) for i in range(count)]
        (path or self.input).write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")

    def dry(self, *extra: str, path: Path | None = None) -> tuple[int, dict]:
        return run_main(["upload", "--input", str(path or self.input), *self.base, *extra])

    def send(self, confirm: str | None, *extra: str, path: Path | None = None) -> tuple[int, dict]:
        args = ["upload", "--input", str(path or self.input), *self.base, "--send"]
        if confirm is not None:
            args += ["--confirm", confirm]
        return run_main([*args, *extra])

    def approved(self, *extra: str, path: Path | None = None) -> str:
        self.http.script = []
        code, out = self.dry(*extra, path=path)
        self.assertEqual(code, 0, out)
        return out["checksum"]

    def audit(self) -> list[dict]:
        path = gads.audit_log_path()
        if not path.exists():
            return []
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]

    def ledger_records(self) -> list[dict]:
        return conversions.ledger_read(self.ledger)


class WriteContractTests(UploadCase):
    def checksum_of_unapproved_plan(self, path: Path | None = None) -> str:
        with mock.patch.dict(os.environ, {"XDG_STATE_HOME": str(self.root / "elsewhere")}):
            checksum = self.approved(path=path)
        self.http.requests.clear()
        return checksum

    def test_send_without_a_dry_run_is_refused_with_zero_requests(self) -> None:
        code, out = self.send(self.checksum_of_unapproved_plan())
        self.assertEqual((code, out["ok"], out["error"]), (2, False, write_guard.M_NO_VALIDATION))
        self.assertEqual(self.http.requests, [])
        self.assertEqual(self.audit()[-1]["outcome"], "refused_no_validation")
        self.assertIsNone(self.audit()[-1]["validate_only"])
        self.assertIs(self.audit()[-1]["sent"], False)

    def test_missing_and_wrong_confirm_are_refused(self) -> None:
        checksum = self.approved()
        before = len(self.http.requests)
        code, out = self.send(None)
        self.assertEqual((code, out["error"]), (2, write_guard.M_NO_CONFIRM))
        code, out = self.send("b" * 64)
        self.assertEqual((code, out["error"]), (2, write_guard.M_MISMATCH))
        self.assertNotIn(checksum, json.dumps(out))
        self.assertEqual(len(self.http.requests), before)
        self.assertEqual([r["outcome"] for r in self.audit()[-2:]], ["refused_no_confirm", "refused_checksum_mismatch"])

    def test_dry_run_then_send_validates_every_chunk_then_goes_live_once(self) -> None:
        checksum = self.approved()
        self.assertEqual([r["body"]["validateOnly"] for r in self.http.requests], [True])
        self.http.script = [{}, {"requestId": "req-1"}]
        code, out = self.send(checksum)
        self.assertEqual((code, out["outcome"], out["ok"]), (0, "accepted", True))
        self.assertEqual([r["body"]["validateOnly"] for r in self.http.requests], [True, True, False])
        self.assertIn("Run conversions.py status --last in a few minutes.", out["next"])
        count = len(self.http.requests)
        code, out = self.send(checksum)
        self.assertEqual((code, out["error"]), (2, write_guard.M_REPLAY))
        self.assertEqual(len(self.http.requests), count)
        outcomes = [r["outcome"] for r in self.audit()]
        self.assertEqual(outcomes, ["validated", "send_started", "accepted", "refused_replay"])
        accepted = self.audit()[2]
        self.assertTrue(accepted["sent"])
        self.assertEqual(accepted["result_counts"], {"submitted": 3, "succeeded": 3, "failed": 0})

    def test_dry_run_output_shape(self) -> None:
        code, out = self.dry()
        self.assertEqual(code, 0)
        self.assertEqual(out["mode"], "validate_only")
        self.assertEqual(out["rows_ready"], 3)
        self.assertEqual(len(out["checksum"]), 64)
        self.assertEqual(
            out["next"],
            "Review the summary. To send it once, on this machine, within 24 hours: "
            f"add --send --confirm {out['checksum']}.",
        )
        self.assertFalse(self.ledger.exists())
        self.assertEqual(self.http.live, [])

    def test_a_late_validation_failure_means_no_live_request_on_either_path(self) -> None:
        big = self.root / "big.jsonl"
        self.write_rows(4001, big)
        self.http.script = [{}, {}, http_error(400, {"error": {"message": "bad", "details": [{"x": 1}]}})]
        code, out = self.dry(path=big)
        self.assertEqual(code, 3)
        self.assertEqual(self.http.live, [])
        self.assertEqual(out["chunks"][2]["error"]["details"], [{"x": 1}])
        self.assertEqual(self.audit()[-1]["outcome"], "error")
        checksum = self.approved(path=big)
        self.http.requests.clear()
        self.http.script = [{}, {}, http_error(400)]
        code, out = self.send(checksum, path=big)
        self.assertEqual(code, 3)
        self.assertEqual(self.http.live, [])
        self.assertEqual(len(self.http.requests), 3)
        self.assertFalse(self.ledger.exists())

    def test_checksum_is_stable_and_sensitive_to_every_input(self) -> None:
        national = self.root / "national.jsonl"
        self.write_rows(3, national, phone="07700 900123")
        baseline = self.approved("--country-code", "44", path=national)
        self.assertEqual(self.approved("--country-code", "44", path=national), baseline)
        variants = {
            "country code": ("--country-code", "1"),
            "event source": ("--country-code", "44", "--event-source", "APP"),
            "default consent": ("--country-code", "44", "--default-consent", "GRANTED"),
            "operating account": ("--country-code", "44", "--operating-account", "0000000000"),
            "conversion action": ("--country-code", "44", "--conversion-action-id", "556"),
        }
        seen = {baseline}
        for name, extra in variants.items():
            with self.subTest(name):
                checksum = self.approved(*extra, path=national)
                self.assertNotIn(checksum, seen)
                seen.add(checksum)
        changed = self.root / "changed.jsonl"
        self.write_rows(3, changed, phone="07700 900124")
        with self.subTest("changed row"):
            self.assertNotIn(self.approved("--country-code", "44", path=changed), seen)

    def test_dry_run_checksum_is_what_send_accepts(self) -> None:
        checksum = self.approved("--event-source", "MESSAGE")
        self.http.script = [{}, {"requestId": "req-1"}]
        code, out = self.send(checksum, "--event-source", "MESSAGE")
        self.assertEqual((code, out["outcome"]), (0, "accepted"))
        self.assertEqual({e["eventSource"] for e in self.http.live[0]["body"]["events"]}, {"MESSAGE"})

    def test_send_with_changed_options_is_a_mismatch_before_any_request(self) -> None:
        checksum = self.approved()
        before = len(self.http.requests)
        code, out = self.send(checksum, "--event-source", "APP")
        self.assertEqual((code, out["error"]), (2, write_guard.M_MISMATCH))
        self.assertEqual(len(self.http.requests), before)

    def test_changed_credential_is_a_context_mismatch(self) -> None:
        checksum = self.approved()
        with mock.patch.object(gads, "credential_fingerprint", return_value="fingerprint-2"):
            code, out = self.send(checksum)
        self.assertEqual((code, out["error"]), (2, write_guard.M_CONTEXT))
        self.assertEqual(self.http.live, [])

    def test_unwritable_audit_log_refuses_before_any_live_request(self) -> None:
        checksum = self.approved()
        count = len(self.http.requests)
        blocker = self.root / "blocked"
        blocker.write_text("file, not a directory", encoding="utf-8")
        with mock.patch.dict(os.environ, {"GOOGLE_ADS_AUDIT_LOG": str(blocker / "audit.jsonl")}):
            code, out = self.send(checksum)
        self.assertEqual(code, 2)
        self.assertTrue(out["error"].startswith("Live write refused: the audit log could not be written"))
        self.assertEqual(len(self.http.requests), count + 1)
        self.assertEqual(self.http.live, [])

    def test_approval_that_cannot_be_saved_blocks_the_dry_run(self) -> None:
        with mock.patch.object(write_guard, "record_validation", side_effect=write_guard.PrivateFileError("denied")):
            code, out = self.dry()
        self.assertEqual(code, 2)
        self.assertTrue(
            out["error"].startswith("The dry run passed, but its approval could not be saved (denied), so this upload")
        )
        self.assertIn("run the dry run again.", out["error"])
        self.assertNotIn("checksum", out)

    def test_abbreviated_flags_are_errors(self) -> None:
        for flag in ("--s", "--sen", "--conf"):
            with self.subTest(flag):
                argv = ["upload", "--input", str(self.input), *self.base, flag]
                if flag == "--conf":
                    argv.append("x")
                with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as caught:
                    conversions.main(argv)
                self.assertEqual(caught.exception.code, 2)
        self.assertEqual(self.http.requests, [])

    def test_ledger_is_private_from_creation(self) -> None:
        checksum = self.approved()
        self.send(checksum)
        self.assertEqual(stat.S_IMODE(self.ledger.stat().st_mode), 0o600)

    def test_loose_existing_ledger_is_tightened(self) -> None:
        self.ledger.write_text("", encoding="utf-8")
        self.ledger.chmod(0o644)
        with contextlib.redirect_stderr(io.StringIO()):
            conversions.ledger_append(self.ledger, {"chunk": 0})
        self.assertEqual(stat.S_IMODE(self.ledger.stat().st_mode), 0o600)


class SendOutcomeTests(UploadCase):
    def big(self) -> Path:
        path = self.root / "big.jsonl"
        self.write_rows(4001, path)
        return path

    def test_503_on_a_live_chunk_is_unknown_and_stops_the_run(self) -> None:
        path = self.big()
        checksum = self.approved(path=path)
        self.http.requests.clear()
        self.http.script = [{}, {}, {}, http_error(503)]
        code, out = self.send(checksum, path=path)
        self.assertEqual(code, 7)
        self.assertEqual(len(self.http.live), 1)
        self.assertEqual(out["outcome"], "unknown")
        self.assertEqual(out["chunks"][0]["outcome"], "unknown")
        self.assertEqual(len(out["chunks"]), 1)
        self.assertEqual(out["not_sent_rows"], [[2001, 4000], [4001, 4001]])
        self.assertIn("The outcome of chunk 0 is unknown: it may have been ingested. ", out["next"])
        self.assertIn("Do not re-run the whole file", out["next"])
        self.assertEqual([r["outcome"] for r in self.ledger_records()], ["send_started", "unknown"])
        self.assertEqual(self.audit()[-1]["outcome"], "unknown")
        self.assertTrue(self.audit()[-1]["sent"])

    def test_timeout_on_a_live_chunk_is_unknown_and_never_retried(self) -> None:
        checksum = self.approved()
        self.http.requests.clear()
        self.http.script = [{}, TimeoutError("timed out")]
        code, out = self.send(checksum)
        self.assertEqual((code, out["outcome"]), (7, "unknown"))
        self.assertEqual(len(self.http.live), 1)
        self.assertEqual(self.sleeps, [])

    def test_undecodable_success_body_is_unknown(self) -> None:
        checksum = self.approved()
        self.http.requests.clear()
        self.http.script = [{}, b"<html>not json</html>"]
        code, out = self.send(checksum)
        self.assertEqual((code, out["outcome"]), (7, "unknown"))
        self.assertEqual(len(self.http.live), 1)

    def test_status_after_an_unknown_attempt_makes_no_request_and_exits_7(self) -> None:
        checksum = self.approved()
        self.http.script = [{}, TimeoutError("timed out")]
        self.send(checksum)
        count = len(self.http.requests)
        code, out = run_main(["status", "--last", "--ledger", str(self.ledger)])
        self.assertEqual(code, 7)
        self.assertEqual(len(self.http.requests), count)
        self.assertEqual(out["attempt"]["outcome"], "unknown")
        self.assertIn("has no request id", out["message"])

    def test_partial_run_exits_6_and_warns_against_a_full_rerun(self) -> None:
        path = self.big()
        checksum = self.approved(path=path)
        self.http.requests.clear()
        self.http.script = [{}, {}, {}, {"requestId": "req-1"}, http_error(400, {"error": {"message": "bad"}})]
        code, out = self.send(checksum, path=path)
        self.assertEqual((code, out["outcome"], out["ok"]), (6, "partial_failure", False))
        self.assertEqual(out["not_sent_rows"], [[4001, 4001]])
        self.assertEqual([c["outcome"] for c in out["chunks"]], ["accepted", "error"])
        self.assertEqual(out["chunks"][0]["request_id"], "req-1")
        self.assertEqual(out["chunks"][1]["http_status"], 400)
        self.assertIn("Rows 1-2000 were accepted. Do not re-run the whole file", out["next"])
        self.assertIn("overwrite the recorded value", out["next"])
        records = [(r["chunk"], r["outcome"]) for r in self.ledger_records()]
        self.assertEqual(records, [(0, "send_started"), (0, "accepted"), (1, "send_started"), (1, "error")])
        accepted = self.ledger_records()[1]
        self.assertEqual(accepted["request_id"], "req-1")
        self.assertEqual(accepted["checksum_prefix"], checksum[:12])
        self.assertEqual(accepted["mode"], "send")
        last = self.audit()[-1]
        self.assertEqual(last["outcome"], "partial_failure")
        self.assertEqual(last["result_counts"], {"submitted": 4000, "succeeded": 2000, "failed": 2000})

    def test_first_chunk_error_exits_by_its_class(self) -> None:
        checksum = self.approved()
        self.http.script = [{}, http_error(400, {"error": {"message": "bad"}})]
        code, out = self.send(checksum)
        self.assertEqual((code, out["outcome"]), (3, "error"))
        self.assertEqual(self.audit()[-1]["result_counts"], {"submitted": 3, "succeeded": 0, "failed": 3})

    def test_401_on_a_live_chunk_refreshes_once_and_retries_once(self) -> None:
        checksum = self.approved()
        self.http.requests.clear()
        self.http.script = [{}, http_error(401), {"requestId": "req-2"}]
        code, out = self.send(checksum)
        self.assertEqual((code, out["outcome"]), (0, "accepted"))
        self.assertEqual(len(self.http.live), 2)
        self.assertEqual([r["authorization"] for r in self.http.live], ["Bearer token-1", "Bearer token-2"])
        forced = [c for c in self.mint.call_args_list if c.kwargs.get("force")]
        self.assertEqual(len(forced), 1)
        self.assertEqual(out["chunks"][0]["request_id"], "req-2")

    def test_failed_token_refresh_on_a_live_chunk_is_an_auth_error(self) -> None:
        checksum = self.approved()
        self.http.script = [{}, http_error(401)]

        def failing(cfg: dict, force: bool = False) -> str:
            if force:
                raise gads.ConfigError("refused")
            return "token-1"

        self.mint.side_effect = failing
        code, out = self.send(checksum)
        self.assertEqual((code, out["outcome"]), (5, "error"))
        self.assertEqual(len(self.http.live), 1)

    def test_429_on_a_live_chunk_is_retried_within_bounds(self) -> None:
        checksum = self.approved()
        self.http.requests.clear()
        self.http.script = [{}, http_error(429), {"requestId": "req-3"}]
        code, out = self.send(checksum)
        self.assertEqual((code, out["outcome"]), (0, "accepted"))
        self.assertEqual(len(self.http.live), 2)

    def test_ledger_failure_before_a_chunk_sends_nothing_for_it(self) -> None:
        checksum = self.approved()
        self.http.requests.clear()
        with mock.patch.object(conversions, "ledger_append", side_effect=write_guard.PrivateFileError("no ledger")):
            code, out = self.send(checksum)
        self.assertEqual(code, 2)
        self.assertEqual(self.http.live, [])
        self.assertEqual(out["outcome"], "error")
        self.assertEqual(out["local_log_error"], "no ledger")
        self.assertEqual(out["not_sent_rows"], [[1, 3]])
        self.assertFalse(self.audit()[-1]["sent"])

    def test_ledger_failure_after_a_send_keeps_the_chunk_outcome(self) -> None:
        checksum = self.approved()
        real = conversions.ledger_append
        calls: list[str] = []

        def flaky(path: Path, record: dict) -> None:
            calls.append(record["outcome"])
            if record["outcome"] != "send_started":
                raise OSError("disk full")
            real(path, record)

        self.http.script = [{}, {"requestId": "req-1"}]
        with mock.patch.object(conversions, "ledger_append", flaky):
            code, out = self.send(checksum)
        self.assertEqual(calls, ["send_started", "accepted"])
        self.assertEqual(out["chunks"][0]["outcome"], "accepted")
        self.assertEqual(out["local_log_error"], "disk full")
        self.assertEqual(out["outcome"], "accepted")

    def test_interrupt_during_a_send_is_recorded_unknown_and_exits_7(self) -> None:
        checksum = self.approved()
        self.http.script = [{}, KeyboardInterrupt()]
        code, out = self.send(checksum)
        self.assertEqual((code, out["outcome"]), (7, "unknown"))
        self.assertEqual([r["outcome"] for r in self.ledger_records()], ["send_started", "unknown"])
        self.assertEqual(self.audit()[-1]["outcome"], "unknown")
        self.assertTrue(self.audit()[-1]["sent"])


class ErrorSurfaceTests(UploadCase):
    def test_missing_scope_403_shows_the_rescope_hint(self) -> None:
        payload = {"error": {"code": 403, "message": "Request had insufficient authentication scopes."}}
        self.http.script = [http_error(403, payload)]
        code, out = self.dry()
        self.assertEqual(code, 5)
        self.assertEqual(out["chunks"][0]["message"], conversions.RESCOPE_MESSAGE)
        self.assertEqual(out["message"], conversions.RESCOPE_MESSAGE)
        self.assertEqual(out["chunks"][0]["error"]["code"], 403)

    def test_missing_scope_on_a_live_chunk_shows_the_hint(self) -> None:
        checksum = self.approved()
        payload = {"error": {"code": 403, "message": "Request had insufficient authentication scopes."}}
        self.http.script = [{}, http_error(403, payload)]
        code, out = self.send(checksum)
        self.assertEqual(code, 5)
        self.assertEqual(out["chunks"][0]["message"], conversions.RESCOPE_MESSAGE)

    def test_retry_after_is_a_floor_for_the_delay(self) -> None:
        self.http.script = [http_error(429, retry_after=30), {}]
        code, _ = self.dry()
        self.assertEqual(code, 0)
        self.assertEqual(len(self.sleeps), 1)
        self.assertGreaterEqual(self.sleeps[0], 30)

    def test_validate_retries_429_then_503_then_succeeds(self) -> None:
        self.http.script = [http_error(429), http_error(503), {}]
        code, _ = self.dry()
        self.assertEqual((code, len(self.http.requests)), (0, 3))

    def test_quota_after_retries_exits_4(self) -> None:
        self.http.script = [http_error(429) for _ in range(conversions.MAX_ATTEMPTS)]
        code, _ = self.dry()
        self.assertEqual(code, 4)
        self.assertEqual(len(self.http.requests), conversions.MAX_ATTEMPTS)

    def test_api_400_exits_3_and_surfaces_details(self) -> None:
        payload = {"error": {"code": 400, "status": "INVALID_ARGUMENT", "message": "bad", "details": [{"x": 1}]}}
        self.http.script = [http_error(400, payload)]
        code, out = self.dry()
        self.assertEqual(code, 3)
        self.assertEqual(out["chunks"][0]["error"]["details"], [{"x": 1}])
        self.assertEqual(out["chunks"][0]["message"], "Data Manager API returned HTTP 400.")

    def test_dry_run_5xx_and_network_errors_exit_3(self) -> None:
        failures = (("5xx", lambda: http_error(500)), ("timeout", lambda: TimeoutError("timed out")))
        for name, make in failures:
            with self.subTest(name):
                self.http.script = [make() for _ in range(conversions.MAX_ATTEMPTS)]
                code, out = self.dry()
                self.assertEqual(code, 3)
                self.assertFalse(out["ok"])
        self.assertEqual(self.audit()[-1]["outcome"], "error")

    def test_local_errors_never_reach_the_network(self) -> None:
        self.input.write_text(json.dumps(good_row(gclid="")) + "\n", encoding="utf-8")
        code, _ = self.dry()
        self.assertEqual(code, 2)
        self.assertEqual(self.http.requests, [])

    def test_build_prints_without_network(self) -> None:
        code, out = run_main(["build", "--input", str(self.input), *self.base])
        self.assertEqual(code, 0)
        self.assertEqual(self.http.requests, [])
        self.assertEqual(len(out["requests"][0]["events"]), 3)


class StatusTests(UploadCase):
    def seed(self, **overrides: Any) -> None:
        record = {
            "ts": "2026-11-29T10:00:00+00:00",
            "chunk": 0,
            "row_ids": [5, 7, 8, 12],
            "operating_account": "1234567890",
            "outcome": "accepted",
            "request_id": "req-9",
            "checksum_prefix": "abcdef123456",
        }
        record.update(overrides)
        conversions.ledger_append(self.ledger, record)

    def respond(self, status: str, **extra: Any) -> None:
        self.http.script = [
            {
                "requestStatusPerDestination": [
                    {"requestStatus": status, "eventsIngestionStatus": {"recordCount": "4"}, **extra}
                ]
            }
        ]

    def test_status_maps_record_indices_to_input_rows(self) -> None:
        self.seed()
        self.respond(
            "PARTIAL_SUCCESS",
            errorInfo={
                "errorCounts": [
                    {"reason": "PROCESSING_ERROR_REASON_INVALID_GCLID", "recordCount": "2", "recordIndices": [1, 3]}
                ]
            },
        )
        code, out = run_main(["status", "--last", "--ledger", str(self.ledger)])
        self.assertEqual(code, 6)
        self.assertIn("requestId=req-9", self.http.requests[0]["url"])
        self.assertEqual(self.http.requests[0]["method"], "GET")
        destination = out["destinations"][0]
        self.assertEqual(destination["errors"][0]["input_rows"], [7, 12])
        self.assertEqual(destination["request_status"], "PARTIAL_SUCCESS")
        self.assertEqual(destination["records_submitted"], "4")
        self.assertNotIn("events_ingested", destination)

    def test_exit_codes_follow_the_destination_status(self) -> None:
        self.seed()
        expected = {
            "FAILED": 3,
            "PARTIAL_SUCCESS": 6,
            "SUCCESS": 0,
            "PROCESSING": 0,
            "REQUEST_STATUS_UNKNOWN": 7,
        }
        for status, code in expected.items():
            with self.subTest(status):
                self.respond(status)
                got, out = run_main(["status", "--request-id", "req-9", "--ledger", str(self.ledger)])
                self.assertEqual(got, code)
                if status == "PROCESSING":
                    self.assertEqual(out["note"], "PROCESSING: run status again later.")

    def test_no_destination_status_is_unknown(self) -> None:
        self.seed()
        self.http.script = [{}]
        self.assertEqual(run_main(["status", "--last", "--ledger", str(self.ledger)])[0], 7)

    def test_newest_record_is_an_intent_without_outcome(self) -> None:
        self.seed()
        self.seed(outcome="send_started", request_id=None, chunk=1, ts="2026-11-29T11:00:00+00:00")
        code, out = run_main(["status", "--last", "--ledger", str(self.ledger)])
        self.assertEqual(code, 7)
        self.assertEqual(self.http.requests, [])
        self.assertEqual(
            out["attempt"], {"ts": "2026-11-29T11:00:00+00:00", "chunk": 1, "rows": [5, 12], "outcome": "unknown"}
        )
        self.assertEqual(
            out["message"],
            "The newest upload attempt has no request id, so Google cannot be asked about it. Its outcome is "
            "unknown: check the conversion action in Google Ads before sending anything again.",
        )

    def test_a_rejected_newest_attempt_never_falls_back_to_an_older_request(self) -> None:
        self.seed()
        self.seed(outcome="error", request_id=None, chunk=1, http_status=400)
        code, out = run_main(["status", "--last", "--ledger", str(self.ledger)])
        self.assertEqual((code, out["attempt"]["outcome"]), (7, "error"))
        self.assertEqual(self.http.requests, [])

    def test_operating_account_scopes_the_newest_record(self) -> None:
        self.seed(request_id="req-A", operating_account="1234567890")
        self.seed(outcome="send_started", request_id=None, operating_account="0000000000")
        self.respond("SUCCESS")
        code, _ = run_main(["status", "--last", "--operating-account", "123-456-7890", "--ledger", str(self.ledger)])
        self.assertEqual(code, 0)
        self.assertIn("requestId=req-A", self.http.requests[0]["url"])
        self.assertEqual(run_main(["status", "--last", "--ledger", str(self.ledger)])[0], 7)

    def test_empty_ledger_is_a_validation_error(self) -> None:
        code, out = run_main(["status", "--last", "--ledger", str(self.ledger)])
        self.assertEqual(code, 2)
        self.assertIn("No upload attempt", out["error"])

    def test_unmatched_request_id_notes_the_missing_mapping(self) -> None:
        self.respond("SUCCESS")
        code, out = run_main(["status", "--request-id", "req-x", "--ledger", str(self.ledger)])
        self.assertEqual(code, 0)
        self.assertIn("Request not in the ledger", out["note"])


class IdentifierTypeTests(unittest.TestCase):
    def prepare(self, rows: list[dict[str, Any]]) -> dict[str, Any]:
        return conversions.prepare_rows(rows, NOW, "GRANTED")

    def test_non_text_identifiers_are_row_errors(self) -> None:
        bad = (1.2e21, True, False, [1], ["a"], {"a": 1}, 1.5)
        for field in ("transaction_id", "gclid", "gbraid", "wbraid"):
            for value in bad:
                with self.subTest(field=field, value=repr(value)):
                    rows = [good_row(transaction_id="t-1"), good_row(transaction_id="t-2")]
                    rows.append(good_row(transaction_id="t-3"))
                    rows[2][field] = value
                    result = self.prepare(rows)
                    messages = [e["message"] for e in result["errors"] if e["row"] == 3 and e["field"] == field]
                    self.assertEqual(messages, [f"{field} must be text; found {type(value).__name__}."])
                    self.assertEqual([n for n, _ in result["events"]], [1, 2])

    def test_integer_identifiers_are_converted(self) -> None:
        result = self.prepare([good_row(transaction_id=12345, gclid=678)])
        self.assertEqual(result["errors"], [])
        event = result["events"][0][1]
        self.assertEqual(event["transactionId"], "12345")
        self.assertEqual(event["adIdentifiers"], {"gclid": "678"})

    def test_null_and_blank_identifiers_stay_absent(self) -> None:
        result = self.prepare([good_row(gclid=None, gbraid="  ", wbraid="")])
        self.assertEqual([e for e in result["errors"] if e["field"] != "identifier"], [])
        self.assertEqual([e["field"] for e in result["errors"]], ["identifier"])


class NetworkErrorTests(UploadCase):
    def big(self) -> Path:
        path = self.root / "big.jsonl"
        self.write_rows(4001, path)
        return path

    def test_tls_and_value_errors_on_a_live_chunk_are_unknown(self) -> None:
        errors = (
            ("ssl", lambda: ssl.SSLError("handshake")),
            ("ssl eof", lambda: ssl.SSLEOFError("eof")),
            ("value", lambda: ValueError("odd")),
            ("os", lambda: OSError("reset")),
        )
        for name, make in errors:
            with self.subTest(name):
                path = self.big()
                checksum = self.approved(path=path)
                self.http.requests.clear()
                self.http.script = [{}, {}, {}, make()]
                code, out = self.send(checksum, path=path)
                self.assertEqual((code, out["outcome"]), (7, "unknown"))
                self.assertEqual(len(self.http.live), 1)
                self.assertEqual(out["chunks"][0]["outcome"], "unknown")
                self.assertEqual(out["not_sent_rows"], [[2001, 4000], [4001, 4001]])
                self.assertEqual(self.ledger_records()[-1]["outcome"], "unknown")
                self.ledger.unlink()

    def test_tls_error_in_the_dry_run_is_a_network_failure(self) -> None:
        self.http.script = [ssl.SSLError("handshake") for _ in range(conversions.MAX_ATTEMPTS)]
        code, out = self.dry()
        self.assertEqual((code, out["ok"]), (3, False))


class UnexpectedFailureTests(UploadCase):
    def big(self) -> Path:
        path = self.root / "big.jsonl"
        self.write_rows(4001, path)
        return path

    def assert_unknown_stop(self, code: int, out: dict, live: int = 1) -> None:
        self.assertEqual((code, out["outcome"]), (7, "unknown"))
        self.assertEqual(len(self.http.live), live)
        self.assertEqual(out["chunks"][0]["outcome"], "unknown")
        self.assertEqual(out["not_sent_rows"], [[2001, 4000], [4001, 4001]])
        self.assertEqual(self.audit()[-1]["outcome"], "unknown")
        self.assertTrue(self.audit()[-1]["sent"])

    def start(self) -> tuple[Path, str]:
        path = self.big()
        checksum = self.approved(path=path)
        self.http.requests.clear()
        return path, checksum

    def test_odd_response_values_are_ignored(self) -> None:
        odd = ({"requestId": "req-1", "fieldWarnings": "x"}, {"requestId": "req-1", "fieldWarnings": {"a": 1}})
        for body in odd:
            with self.subTest(body=body):
                checksum = self.approved()
                self.http.requests.clear()
                self.http.script = [{}, body]
                code, out = self.send(checksum)
                self.assertEqual((code, out["outcome"]), (0, "accepted"))
                self.assertEqual(out["chunks"][0]["request_id"], "req-1")
                self.assertNotIn("field_warnings", out["chunks"][0])
                self.ledger.unlink()

    def test_unexpected_error_after_the_send_started_is_unknown(self) -> None:
        path, checksum = self.start()
        with mock.patch.object(conversions, "classify_http_error", side_effect=RuntimeError("boom")):
            self.http.script = [{}, {}, {}, http_error(400)]
            code, out = self.send(checksum, path=path)
        self.assert_unknown_stop(code, out)

    def test_unexpected_error_from_the_transport_layer_is_unknown(self) -> None:
        path, checksum = self.start()
        real = conversions.call_api

        def failing(cfg: dict, method: str, url: str, body: dict, **kwargs: Any) -> dict:
            if body.get("validateOnly") is False:
                raise RuntimeError("boom")
            return real(cfg, method, url, body, **kwargs)

        self.http.script = [{}, {}, {}]
        with mock.patch.object(conversions, "call_api", failing):
            code, out = self.send(checksum, path=path)
        self.assert_unknown_stop(code, out, live=0)

    def test_unexpected_error_writing_the_chunk_record_is_unknown(self) -> None:
        path, checksum = self.start()
        real = conversions.ledger_append

        def flaky(target: Path, record: dict) -> None:
            if record["outcome"] != "send_started":
                raise RuntimeError("boom")
            real(target, record)

        self.http.script = [{}, {}, {}, {"requestId": "req-1"}]
        with mock.patch.object(conversions, "ledger_append", flaky):
            code, out = self.send(checksum, path=path)
        self.assert_unknown_stop(code, out)

    def test_interrupt_after_the_send_started_is_unknown_and_exits_7(self) -> None:
        path, checksum = self.start()
        self.http.script = [{}, {}, {}, KeyboardInterrupt()]
        code, out = self.send(checksum, path=path)
        self.assert_unknown_stop(code, out)
        self.assertEqual([r["outcome"] for r in self.ledger_records()], ["send_started", "unknown"])


class StatusLoginAccountTests(UploadCase):
    def seed(self) -> None:
        record = {
            "ts": "2026-11-29T10:00:00+00:00",
            "chunk": 0,
            "row_ids": [5, 7],
            "operating_account": "1234567890",
            "outcome": "accepted",
            "request_id": "req-9",
            "checksum_prefix": "abcdef123456",
        }
        conversions.ledger_append(self.ledger, record)

    def respond(self, status: str) -> None:
        self.http.script = [{"requestStatusPerDestination": [{"requestStatus": status}]}]

    def test_status_validates_the_login_account(self) -> None:
        self.seed()
        self.respond("SUCCESS")
        code, out = run_main(["status", "--last", "--login-account", "12345", "--ledger", str(self.ledger)])
        self.assertEqual(code, 2)
        self.assertTrue(out["error"].startswith("--login-account: "))
        self.assertEqual(self.http.requests, [])

    def test_status_accepts_a_good_or_blank_login_account(self) -> None:
        self.seed()
        for value in ("000-000-0000", "0000000000", "  ", ""):
            with self.subTest(value):
                self.respond("SUCCESS")
                code, _ = run_main(["status", "--last", "--login-account", value, "--ledger", str(self.ledger)])
                self.assertEqual(code, 0)


class IngestGuardTests(UploadCase):
    def call(self, url: str, body: Any, method: str = "POST", **kwargs: Any) -> Any:
        return conversions.call_api({}, method, url, body, retry_server_errors=False, retry_network=False, **kwargs)

    def test_a_live_body_is_refused_outside_the_guarded_path(self) -> None:
        bodies = ({"validateOnly": False}, {}, {"validateOnly": "true"}, {"validateOnly": 1}, None)
        urls = (
            conversions.INGEST_URL,
            "https://example.com/v1/events:ingest?x=1",
            "https://example.com/v1/other/events:ingest",
        )
        for url in urls:
            for body in bodies:
                for send in (False, True):
                    with self.subTest(url=url, body=body, send=send):
                        with self.assertRaises(conversions.ExitError) as caught:
                            self.call(url, body, send=send)
                        self.assertEqual(caught.exception.code, 2)
                        self.assertEqual(
                            caught.exception.message, "refused: a live send must go through the guarded upload path."
                        )
        self.assertEqual(self.http.requests, [])
        self.mint.assert_not_called()

    def test_validate_only_bodies_and_other_urls_are_unaffected(self) -> None:
        self.http.script = [{}, {}, {}]
        self.call(conversions.INGEST_URL, {"validateOnly": True})
        self.call(f"{conversions.API_BASE}/requestStatus:retrieve?requestId=r", None, method="GET")
        self.call("https://example.com/v1/other", {"validateOnly": True})
        self.assertEqual(len(self.http.requests), 3)

    def test_the_guarded_send_still_goes_through(self) -> None:
        checksum = self.approved()
        self.http.script = [{}, {"requestId": "req-1"}]
        code, out = self.send(checksum)
        self.assertEqual((code, out["outcome"]), (0, "accepted"))
        with self.assertRaises(conversions.ExitError):
            self.call(conversions.INGEST_URL, {"validateOnly": False}, send=True)


class UnknownWithoutRequestIdTests(UploadCase):
    def test_a_200_without_a_usable_request_id_is_unknown(self) -> None:
        bodies = ({}, {"requestId": ""}, {"requestId": None}, {"requestId": 123}, {"requestId": ["a"]})
        for body in bodies:
            with self.subTest(body=body):
                checksum = self.approved()
                self.http.requests.clear()
                self.http.script = [{}, body]
                code, out = self.send(checksum)
                self.assertEqual((code, out["outcome"]), (7, "unknown"))
                self.assertEqual(out["chunks"][0]["outcome"], "unknown")
                self.assertEqual(
                    out["chunks"][0]["message"],
                    "The request was answered without a request id, so its outcome cannot be checked.",
                )
                self.assertEqual(self.audit()[-1]["outcome"], "unknown")
                self.assertEqual([r["outcome"] for r in self.ledger_records()], ["send_started", "unknown"])
                self.ledger.unlink()


class UserDataTypeTests(unittest.TestCase):
    def prepare(self, row: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
        return conversions.prepare_rows([row], NOW, "GRANTED", **kwargs)

    def identifiers(self, result: dict[str, Any]) -> list[dict[str, Any]]:
        event = result["events"][0][1]
        return event["userData"]["userIdentifiers"] if "userData" in event else []

    def test_non_text_user_data_is_never_hashed(self) -> None:
        bad = (["a@example.com"], {"a": 1}, True, False, 1.5)
        for field in ("email", "first_name", "last_name", "postal_code", "country", "phone"):
            for value in bad:
                with self.subTest(field=field, value=repr(value)):
                    result = self.prepare(good_row(**{field: value}), country_code="44")
                    messages = [w["message"] for w in result["warnings"] if w["field"] == field]
                    self.assertEqual(messages, [f"{field} must be text; found {type(value).__name__}."])
                    self.assertEqual(self.identifiers(result), [])

    def test_an_integer_is_refused_for_email_names_and_country(self) -> None:
        for field in ("email", "first_name", "last_name", "country"):
            with self.subTest(field=field):
                result = self.prepare(good_row(**{field: 12345}))
                messages = [w["message"] for w in result["warnings"] if w["field"] == field]
                self.assertEqual(messages, [f"{field} must be text; found int."])
                self.assertEqual(self.identifiers(result), [])

    def test_integer_phone_and_postal_code_are_accepted(self) -> None:
        result = self.prepare(good_row(phone=447700900123), country_code="44")
        self.assertEqual([w for w in result["warnings"] if w["field"] == "phone"], [])
        self.assertEqual(self.identifiers(result), [{"phoneNumber": sha("+447700900123")}])
        full = good_row(first_name="Ann", last_name="Lee", country="gb", postal_code=12345)
        result = self.prepare(full)
        self.assertEqual(result["warnings"], [])
        address = self.identifiers(result)[0]["address"]
        self.assertEqual(address["postalCode"], "12345")

    def test_a_row_is_refused_only_when_nothing_usable_remains(self) -> None:
        row = good_row(email=["a@example.com"])
        del row["gclid"]
        result = self.prepare(row)
        self.assertEqual([e["field"] for e in result["errors"]], ["identifier"])
        self.assertEqual(result["events"], [])
        row = good_row(email=["a@example.com"], phone="+442079460958")
        del row["gclid"]
        result = self.prepare(row)
        self.assertEqual(result["errors"], [])
        self.assertEqual(self.identifiers(result), [{"phoneNumber": sha("+442079460958")}])

    def test_null_and_blank_stay_absent(self) -> None:
        result = self.prepare(good_row(email=None, phone="  ", first_name="", country=None))
        self.assertEqual(result["warnings"], [])
        self.assertEqual(result["errors"], [])


class IngestGuardSpellingTests(UploadCase):
    def call(self, method: str, url: str, body: Any, **kwargs: Any) -> Any:
        return conversions.call_api({}, method, url, body, retry_server_errors=False, retry_network=False, **kwargs)

    def test_any_non_get_without_validate_only_is_refused(self) -> None:
        urls = (
            f"{conversions.API_BASE}/events:INGEST",
            f"{conversions.API_BASE}/audienceMembers:remove",
            f"{conversions.API_BASE}/events%3Aingest",
            f"{conversions.API_BASE}/events:ingest",
        )
        for url in urls:
            for body in ({}, {"validateOnly": False}, None):
                with self.subTest(url=url, body=body):
                    with self.assertRaises(conversions.ExitError) as caught:
                        self.call("POST", url, body)
                    self.assertEqual(caught.exception.code, 2)
                    self.assertEqual(caught.exception.message, conversions.LIVE_SEND_REFUSAL)
        self.assertEqual(self.http.requests, [])
        self.mint.assert_not_called()

    def test_percent_encoding_is_refused_even_with_validate_only(self) -> None:
        for method in ("GET", "POST"):
            with self.subTest(method=method):
                with self.assertRaises(conversions.ExitError):
                    self.call(method, f"{conversions.API_BASE}/events%3Aingest", {"validateOnly": True})
        self.assertEqual(self.http.requests, [])
        self.mint.assert_not_called()

    def test_validate_only_and_get_requests_are_sent(self) -> None:
        self.http.script = [{}, {}]
        self.call("POST", f"{conversions.API_BASE}/events:ingest", {"validateOnly": True})
        self.call("GET", f"{conversions.API_BASE}/requestStatus:retrieve?requestId=r", None)
        self.assertEqual([r["method"] for r in self.http.requests], ["POST", "GET"])


if __name__ == "__main__":
    unittest.main()
