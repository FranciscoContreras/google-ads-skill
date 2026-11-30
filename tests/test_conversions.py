"""Tests for conversions.py (Data Manager API offline conversion uploads). Offline, mocked HTTP."""

from __future__ import annotations

import contextlib
import io
import json
import sys
import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path
from unittest import mock

if sys.version_info < (3, 11):  # noqa: UP036
    sys.exit("google-ads-skill needs Python 3.11+.")

TESTS_DIR = Path(__file__).resolve().parent
SCRIPTS_DIR = TESTS_DIR.parent / "skills" / "google-ads" / "scripts"
FIXTURES = TESTS_DIR / "fixtures"
sys.path.insert(0, str(SCRIPTS_DIR))

import conversions  # noqa: E402
import gads  # noqa: E402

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
    import hashlib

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
        self.assertEqual(gads.normalize_phone_e164("(555) 010-0100"), "+15550100100")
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
        events = conversions.prepare_rows(rows, NOW)["events"]
        ids = events[0][1]["userData"]["userIdentifiers"]
        self.assertEqual(ids[0], {"emailAddress": sha("ada.lovelace@example.com")})
        self.assertEqual(ids[1], {"phoneNumber": sha("+15550100100")})
        self.assertEqual(
            ids[2]["address"],
            {"givenName": sha("ada"), "familyName": sha("lovelace"), "regionCode": "US", "postalCode": "93940"},
        )


class BuildTests(unittest.TestCase):
    def fixture_result(self) -> dict:
        return conversions.prepare_rows(conversions.load_rows(FIXTURES / "conversions.csv"), NOW)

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
        self.assertEqual(first["consent"], {"adUserData": "CONSENT_GRANTED", "adPersonalization": "CONSENT_GRANTED"})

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
        self.assertIn("transaction_id", [f for f, _ in self.codes([good_row(transaction_id="")])])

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

    def test_missing_consent_warns_and_names_eea(self) -> None:
        rows = [good_row(consent_ad_user_data="", consent_ad_personalization="")]
        warnings = conversions.prepare_rows(rows, NOW)["warnings"]
        self.assertTrue(any(w["field"] == "consent" and "EEA and UK" in w["message"] for w in warnings))
        self.assertEqual(conversions.prepare_rows(rows, NOW, "GRANTED")["warnings"], [])

    def test_partial_address_warns(self) -> None:
        self.assertIn("address", [f for f, _ in self.codes([good_row(first_name="Ada")], "warnings")])

    def test_lint_cli_exit_codes(self) -> None:
        code, out = run_main(["lint", "--input", str(FIXTURES / "conversions.csv")])
        self.assertEqual(code, 2)  # denied row was dropped and reported
        self.assertEqual(out["dropped"][0]["row"], 4)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "rows.jsonl"
            path.write_text(json.dumps(good_row()) + "\n", encoding="utf-8")
            code, out = run_main(["lint", "--input", str(path)])
            self.assertEqual((code, out["ok"]), (0, True))
            path.write_text(json.dumps(good_row(event_time="2099-01-01T00:00:00Z")) + "\n", encoding="utf-8")
            self.assertEqual(run_main(["lint", "--input", str(path)])[0], 2)


class TransportTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ledger = Path(self.tmp.name) / "ledger.jsonl"
        self.input = Path(self.tmp.name) / "rows.jsonl"
        rows = [good_row(transaction_id=f"t-{i}") for i in range(3)]
        self.input.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
        self.patches = [
            mock.patch.object(gads, "load_config", return_value={}),
            mock.patch.object(gads, "mint_access_token", return_value="token-placeholder"),
            mock.patch.object(conversions.time, "sleep"),
        ]
        for p in self.patches:
            p.start()
            self.addCleanup(p.stop)
        self.base = [
            "--operating-account", "1234567890", "--conversion-action-id", "555", "--ledger", str(self.ledger),
        ]  # fmt: skip

    def test_upload_without_send_is_validate_only_and_writes_no_ledger(self) -> None:
        with mock.patch.object(conversions, "_send", return_value={}) as send:
            code, out = run_main(["upload", "--input", str(self.input), *self.base])
        self.assertEqual(code, 0)
        self.assertIs(send.call_args.args[3]["validateOnly"], True)
        self.assertEqual(out["mode"], "validate_only")
        self.assertFalse(self.ledger.exists())

    def test_send_flag_flips_validate_only_and_writes_ledger(self) -> None:
        with mock.patch.object(conversions, "_send", return_value={"requestId": "req-1"}) as send:
            code, out = run_main(["upload", "--input", str(self.input), "--send", *self.base])
        self.assertEqual(code, 0)
        self.assertIs(send.call_args.args[3]["validateOnly"], False)
        self.assertTrue(send.call_args.args[2] == "token-placeholder")
        self.assertEqual(out["chunks"][0]["request_id"], "req-1")
        record = json.loads(self.ledger.read_text(encoding="utf-8").splitlines()[0])
        self.assertEqual(record["request_id"], "req-1")
        self.assertEqual(record["row_ids"], [1, 2, 3])
        self.assertEqual((record["chunk"], record["outcome"]), (0, "accepted"))

    def test_status_maps_record_indices_to_input_rows(self) -> None:
        conversions.ledger_append(
            self.ledger,
            {"request_id": "req-9", "chunk": 0, "row_ids": [5, 7, 8, 12], "outcome": "accepted", "ts": "t"},
        )
        response = {
            "requestStatusPerDestination": [
                {
                    "requestStatus": "PARTIAL_SUCCESS",
                    "eventsIngestionStatus": {"recordCount": "2"},
                    "errorInfo": {
                        "errorCounts": [
                            {
                                "reason": "PROCESSING_ERROR_REASON_INVALID_GCLID",
                                "recordCount": "2",
                                "recordIndices": [1, 3],
                            }
                        ]
                    },
                }
            ]
        }
        with mock.patch.object(conversions, "_send", return_value=response) as send:
            code, out = run_main(["status", "--last", "--ledger", str(self.ledger)])
        self.assertEqual(code, 0)
        self.assertIn("requestId=req-9", send.call_args.args[1])
        self.assertEqual(send.call_args.args[0], "GET")
        error = out["destinations"][0]["errors"][0]
        self.assertEqual(error["input_rows"], [7, 12])
        self.assertEqual(out["destinations"][0]["request_status"], "PARTIAL_SUCCESS")

    def test_send_timeout_is_written_as_unknown_and_not_retried(self) -> None:
        with mock.patch.object(conversions, "_send", side_effect=conversions.DmNetworkError("timed out")) as send:
            code, out = run_main(["upload", "--input", str(self.input), "--send", *self.base])
        self.assertEqual(code, 3)
        self.assertEqual(send.call_count, 1)
        self.assertEqual(out["chunks"][0]["outcome"], "unknown")
        self.assertIn("status", out["chunks"][0]["next"])
        record = json.loads(self.ledger.read_text(encoding="utf-8").splitlines()[0])
        self.assertEqual(record["outcome"], "unknown")

    def test_validate_retries_429_then_succeeds(self) -> None:
        side = [conversions.DmHttpError(429, {}), conversions.DmHttpError(503, {}), {}]
        with mock.patch.object(conversions, "_send", side_effect=side) as send:
            code, _ = run_main(["upload", "--input", str(self.input), *self.base])
        self.assertEqual((code, send.call_count), (0, 3))

    def test_quota_after_retries_exits_4(self) -> None:
        with mock.patch.object(conversions, "_send", side_effect=conversions.DmHttpError(429, {})) as send:
            code, _ = run_main(["upload", "--input", str(self.input), *self.base])
        self.assertEqual(code, 4)
        self.assertEqual(send.call_count, conversions.MAX_ATTEMPTS)

    def test_api_400_exits_3_and_surfaces_details(self) -> None:
        payload = {"error": {"code": 400, "status": "INVALID_ARGUMENT", "message": "bad", "details": [{"x": 1}]}}
        with mock.patch.object(conversions, "_send", side_effect=conversions.DmHttpError(400, payload)):
            code, out = run_main(["upload", "--input", str(self.input), *self.base])
        self.assertEqual(code, 3)
        self.assertEqual(out["chunks"][0]["error"]["details"], [{"x": 1}])

    def test_missing_scope_exits_5_with_rerun_hint(self) -> None:
        payload = {"error": {"code": 403, "message": "Request had insufficient authentication scopes."}}
        with mock.patch.object(conversions, "_send", side_effect=conversions.DmHttpError(403, payload)):
            code, _ = run_main(["upload", "--input", str(self.input), *self.base])
        self.assertEqual(code, 5)
        exc = conversions.classify_http_error(conversions.DmHttpError(403, payload))
        self.assertIn("rerun `gads.py auth`", exc.message)

    def test_send_5xx_is_not_retried(self) -> None:
        with mock.patch.object(conversions, "_send", side_effect=conversions.DmHttpError(503, {})) as send:
            code, out = run_main(["upload", "--input", str(self.input), "--send", *self.base])
        self.assertEqual((code, send.call_count), (3, 1))
        self.assertEqual(out["chunks"][0]["outcome"], "unknown")

    def test_local_errors_never_reach_the_network(self) -> None:
        self.input.write_text(json.dumps(good_row(gclid="")) + "\n", encoding="utf-8")
        with mock.patch.object(conversions, "_send") as send:
            code, _ = run_main(["upload", "--input", str(self.input), *self.base])
        self.assertEqual(code, 2)
        send.assert_not_called()

    def test_build_prints_without_network(self) -> None:
        with mock.patch.object(conversions, "_send") as send:
            code, out = run_main(["build", "--input", str(self.input), *self.base])
        self.assertEqual(code, 0)
        send.assert_not_called()
        self.assertEqual(len(out["requests"][0]["events"]), 3)

    def test_account_ids_must_be_digits(self) -> None:
        code, _ = run_main(
            ["build", "--input", str(self.input), "--operating-account", "123-456-7890", "--conversion-action-id", "5"]
        )
        self.assertEqual(code, 2)


if __name__ == "__main__":
    unittest.main()
