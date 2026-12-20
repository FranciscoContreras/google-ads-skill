"""Tests for the landing-page tracking template, run by executing its shipped scripts."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import unittest
from pathlib import Path
from urllib.parse import unquote

if sys.version_info < (3, 11):  # noqa: UP036
    sys.exit("google-ads-skill needs Python 3.11+.")

TESTS_DIR = Path(__file__).resolve().parent
ROOT = TESTS_DIR.parent
sys.path.insert(0, str(ROOT / "skills" / "google-ads" / "scripts"))

TEMPLATE = ROOT / "skills" / "google-ads" / "assets" / "tracking" / "landing-page.html"
HARNESS = TESTS_DIR / "js" / "landing_page_harness.cjs"
FIXTURE = TESTS_DIR / "fixtures" / "phone_cases.json"

S1_RULES_JSON = (
    '{"1": {"trunk": "", "idd": "", "nsn_min": 10, "nsn_max": 10, "reject_leading_zero": true}, '
    '"31": {"trunk": "0", "idd": "00", "nsn_min": 9, "nsn_max": 9, "reject_leading_zero": true}, '
    '"33": {"trunk": "0", "idd": "00", "nsn_min": 9, "nsn_max": 9, "reject_leading_zero": true}, '
    '"34": {"trunk": "", "idd": "00", "nsn_min": 9, "nsn_max": 9, "reject_leading_zero": true}, '
    '"39": {"trunk": "", "idd": "00", "nsn_min": 6, "nsn_max": 12, "reject_leading_zero": false}, '
    '"44": {"trunk": "0", "idd": "00", "nsn_min": 9, "nsn_max": 10, "reject_leading_zero": true}, '
    '"49": {"trunk": "0", "idd": "00", "nsn_min": 5, "nsn_max": 13, "reject_leading_zero": true}, '
    '"52": {"trunk": "", "idd": "00", "nsn_min": 10, "nsn_max": 10, "reject_leading_zero": true}, '
    '"55": {"trunk": "", "idd": "", "nsn_min": 10, "nsn_max": 11, "reject_leading_zero": true}, '
    '"61": {"trunk": "0", "idd": "", "nsn_min": 9, "nsn_max": 9, "reject_leading_zero": true}, '
    '"81": {"trunk": "0", "idd": "", "nsn_min": 9, "nsn_max": 10, "reject_leading_zero": true}, '
    '"91": {"trunk": "0", "idd": "00", "nsn_min": 10, "nsn_max": 10, "reject_leading_zero": true}}'
)

EXTRA_PHONE_CASES = [
    ("+44 (0)20 7946 0958", None, ""),
    ("4930123456", "49", ""),
    ("39054412345", "39", ""),
    ("447911123456", "44", "+447911123456"),
    ("9123456789", "91", "+919123456789"),
    ("12025550123", "1", "+12025550123"),
    ("020 7946 0958", "", ""),
    ("020 7946 0958", None, ""),
    ("+55 011 91234-5678", None, ""),
    ("+1 (0)202 555 0123", None, ""),
    ("+1 202 555 0123 5", None, ""),
    ("+52 01 55 1234 5678", None, ""),
    ("+44 7700 9001234", None, ""),
    ("0055 011 91234 5678", "34", ""),
    ("+44 7700 900123", None, "+447700900123"),
    ("+39 06 1234 5678", None, "+390612345678"),
    ("+7 912 345 6789", None, "+79123456789"),
    ("0044 20 7946 0958", "44", "+442079460958"),
]

SIGNALS = ("ad_storage", "analytics_storage", "ad_user_data", "ad_personalization")
CLICK_COOKIES = ("gclid", "gbraid", "wbraid", "click_captured_at")
SUCCESS = "Thanks. We will be in touch."
FAILURE = "Something went wrong. Please try again or call us."
PAGE_URL = "https://www.example.com/lp"
T1 = "2026-03-01T10:00:00.000Z"
T2 = "2026-03-01T11:00:00.000Z"
T3 = "2026-03-01T12:00:00.000Z"
FIELDS = {"name": "Ada Example", "email": "Ada.Example@Example.com", "phone": "(202) 555-0123"}
NODE_MISSING = "node is not on PATH"


def extract_rules(html: str) -> dict:
    marker = "const PHONE_RULES ="
    start = html.index(marker) + len(marker)
    while html[start].isspace():
        start += 1
    value, _ = json.JSONDecoder().raw_decode(html, start)
    return value


def consent_json(**overrides: str) -> str:
    state = dict.fromkeys(SIGNALS, "granted")
    state.update(overrides)
    return json.dumps(state)


def stored(**overrides: str) -> dict[str, str]:
    return {"consent_state": consent_json(**overrides)}


def denied_all() -> dict[str, str]:
    return {"consent_state": json.dumps(dict.fromkeys(SIGNALS, "denied"))}


def page(url: str = PAGE_URL, now: str = T1) -> dict:
    return {"url": url, "now": now}


def submit(page_index: int = 0, status: int = 201, **kwargs) -> dict:
    step = {"type": "submit", "page": page_index, "fields": dict(FIELDS), "status": status}
    step.update(kwargs)
    return step


def ok_lead(page_index: int = 0, lead_id: object = "L-1") -> dict:
    return submit(page_index, 201, json={"ok": True, "id": lead_id})


def consent_step(page_index: int, value: bool) -> dict:
    return {"type": "consent", "page": page_index, "choice": dict.fromkeys(SIGNALS, value)}


def run_harness(scenario: dict) -> dict:
    proc = subprocess.run(
        ["node", str(HARNESS)],
        input=json.dumps(scenario),
        capture_output=True,
        text=True,
        timeout=60,
    )
    if proc.returncode != 0:
        raise AssertionError(f"harness failed ({proc.returncode}): {proc.stderr}")
    return json.loads(proc.stdout)


def click_cookie_writes(result: dict) -> list[dict]:
    return [w for w in result["cookie_writes"] if w["name"] in CLICK_COOKIES and w["value"] and (w["max_age"] or 0) > 0]


def events(result: dict, page_index: int = 0, kind: str | None = None) -> list[list]:
    entries = result["pages"][page_index]["data_layer"]
    if kind is None:
        return entries
    return [e for e in entries if e[0] == kind]


def conversions(result: dict, page_index: int = 0) -> list[list]:
    return [e for e in events(result, page_index, "event") if e[1] == "conversion"]


def user_data_calls(result: dict, page_index: int = 0) -> list[list]:
    return [e for e in events(result, page_index, "set") if e[1] == "user_data"]


def body_of(result: dict, page_index: int = 0, call: int = 0) -> dict:
    return result["pages"][page_index]["fetch_calls"][call]["body"]


class PhoneRuleParityTests(unittest.TestCase):
    def test_literal_matches_the_shared_table(self) -> None:
        got = extract_rules(TEMPLATE.read_text(encoding="utf-8"))
        want = json.loads(S1_RULES_JSON)
        self.assertEqual(list(got.items()), list(want.items()))

    def test_literal_matches_gads(self) -> None:
        import gads

        got = extract_rules(TEMPLATE.read_text(encoding="utf-8"))
        self.assertEqual(got, gads.PHONE_RULES)

    def test_country_code_setting_ships_empty(self) -> None:
        html = TEMPLATE.read_text(encoding="utf-8")
        self.assertIn("const PHONE_COUNTRY_CODE = '';", html)


@unittest.skipUnless(shutil.which("node"), NODE_MISSING)
class PhoneNormalisationTests(unittest.TestCase):
    def test_fixture_and_extra_cases(self) -> None:
        cases = [(c["input"], c["country_code"], c["expected"]) for c in json.loads(FIXTURE.read_text("utf-8"))]
        cases += EXTRA_PHONE_CASES
        result = run_harness({"pages": [page()], "to_e164": [[i, cc] for i, cc, _ in cases]})
        mismatches = [
            f"toE164({i!r}, {cc!r}) gave {got!r}, expected {want!r}"
            for (i, cc, want), got in zip(cases, result["to_e164"], strict=True)
            if got != want
        ]
        self.assertEqual(mismatches, [], "\n".join(mismatches))

    def test_template_setting_reads_national_numbers(self) -> None:
        result = run_harness(
            {
                "pages": [page()],
                "replacements": [["const PHONE_COUNTRY_CODE = '';", "const PHONE_COUNTRY_CODE = '44';"]],
                "local_storage": stored(),
                "steps": [submit(0, 201, json={"id": "L-1"}, fields={**FIELDS, "phone": "020 7946 0958"})],
            }
        )
        data = user_data_calls(result)
        self.assertEqual(len(data), 1)
        self.assertEqual(data[0][2]["phone_number"], "+442079460958")


@unittest.skipUnless(shutil.which("node"), NODE_MISSING)
class SubmissionTests(unittest.TestCase):
    def test_malformed_cookie_does_not_block_the_lead(self) -> None:
        result = run_harness(
            {
                "cookie": "gclid=%; click_captured_at=%E0%A4%A",
                "local_storage": stored(),
                "pages": [page()],
                "steps": [ok_lead()],
            }
        )
        p = result["pages"][0]
        self.assertEqual(len(p["fetch_calls"]), 1)
        self.assertEqual(p["status_text"], SUCCESS)
        self.assertEqual(p["uncaught"], [])
        self.assertNotIn("gclid", body_of(result))

    def test_storage_that_throws_does_not_block_the_lead(self) -> None:
        result = run_harness(
            {
                "storage_throws": True,
                "pages": [page(PAGE_URL + "?gclid=AAA")],
                "steps": [ok_lead()],
            }
        )
        p = result["pages"][0]
        self.assertEqual(len(p["fetch_calls"]), 1)
        self.assertEqual(p["status_text"], SUCCESS)
        self.assertEqual(p["uncaught"], [])
        self.assertEqual(body_of(result)["gclid"], "AAA")
        self.assertEqual(body_of(result)["consent_ad_user_data"], "UNSPECIFIED")

    def test_missing_google_tag_does_not_block_the_lead(self) -> None:
        result = run_harness(
            {
                "skip_scripts_containing": ["gtag('consent', 'default'", "gtag('js'"],
                "pages": [page(PAGE_URL + "?gclid=AAA")],
                "steps": [ok_lead()],
            }
        )
        p = result["pages"][0]
        body = body_of(result)
        self.assertEqual(len(p["fetch_calls"]), 1)
        self.assertEqual(p["status_text"], SUCCESS)
        self.assertEqual(p["uncaught"], [])
        self.assertEqual(body["consent_ad_user_data"], "UNSPECIFIED")
        self.assertEqual(body["consent_ad_personalization"], "UNSPECIFIED")
        self.assertEqual(body["landing_page_url"], "")
        self.assertNotIn("gclid", body)
        self.assertEqual(p["data_layer"], [])

    def test_throwing_gtag_does_not_change_the_outcome(self) -> None:
        result = run_harness(
            {
                "local_storage": stored(),
                "pages": [page()],
                "steps": [submit(0, 201, json={"id": "L-1"}, gtag_throws=True)],
            }
        )
        p = result["pages"][0]
        self.assertEqual(p["status_text"], SUCCESS)
        self.assertEqual(p["uncaught"], [])
        self.assertTrue(p["submit_disabled"])

    def test_unconfirmed_leads_fire_nothing_and_can_be_retried(self) -> None:
        responses = {
            "null id": {"status": 201, "json": {"id": None}},
            "empty id": {"status": 201, "json": {"id": ""}},
            "blank id": {"status": 201, "json": {"id": "   "}},
            "object id": {"status": 201, "json": {"id": {}}},
            "missing id": {"status": 201, "json": {}},
            "boolean id": {"status": 201, "json": {"id": True}},
            "array body": {"status": 201, "json": [1]},
            "non-json body": {"status": 201, "text": "created"},
            "server error": {"status": 500, "json": {"id": "L-1"}},
            "network failure": {"reject": True},
        }
        for label, response in responses.items():
            with self.subTest(label):
                result = run_harness(
                    {
                        "local_storage": stored(),
                        "pages": [page()],
                        "steps": [submit(0, **response), submit(0, **response)],
                    }
                )
                p = result["pages"][0]
                self.assertEqual(conversions(result), [])
                self.assertEqual(user_data_calls(result), [])
                self.assertEqual(p["status_text"], FAILURE)
                self.assertFalse(p["submit_disabled"])
                self.assertEqual(len(p["fetch_calls"]), 2)
                self.assertEqual(p["uncaught"], [])

    def test_zero_and_numeric_ids_are_valid(self) -> None:
        for lead_id, expected in ((0, "0"), (42, "42")):
            with self.subTest(lead_id):
                result = run_harness({"local_storage": stored(), "pages": [page()], "steps": [ok_lead(0, lead_id)]})
                found = conversions(result)
                self.assertEqual(len(found), 1)
                self.assertEqual(found[0][2], {"send_to": "AW-XXXXXXXXXX/LABEL", "transaction_id": expected})
                self.assertEqual(result["pages"][0]["status_text"], SUCCESS)

    def test_conversion_order_after_a_valid_id(self) -> None:
        result = run_harness({"local_storage": stored(), "pages": [page()], "steps": [ok_lead()]})
        tail = [e[:2] for e in events(result)[-3:]]
        self.assertEqual(tail, [["set", "user_data"], ["event", "conversion"], ["event", "generate_lead"]])
        self.assertEqual(user_data_calls(result)[0][2]["email"], "ada.example@example.com")

    def test_done_form_cannot_be_submitted_again(self) -> None:
        result = run_harness({"pages": [page()], "steps": [ok_lead(), ok_lead()]})
        p = result["pages"][0]
        self.assertEqual(len(p["fetch_calls"]), 1)
        self.assertEqual(p["status_text"], SUCCESS)
        self.assertTrue(p["submit_disabled"])
        self.assertEqual(p["uncaught"], [])
        self.assertTrue(all(step["default_prevented"] for step in result["steps"]))


@unittest.skipUnless(shutil.which("node"), NODE_MISSING)
class ConsentTests(unittest.TestCase):
    def test_no_choice_keeps_the_click_id_in_memory_only(self) -> None:
        result = run_harness({"pages": [page(PAGE_URL + "?gclid=AAA")], "steps": [ok_lead()]})
        body = body_of(result)
        self.assertEqual(click_cookie_writes(result), [])
        self.assertEqual(body["gclid"], "AAA")
        self.assertEqual(body["click_captured_at"], T1)
        self.assertEqual(body["consent_ad_user_data"], "UNSPECIFIED")
        self.assertEqual(body["consent_ad_personalization"], "UNSPECIFIED")
        self.assertEqual(user_data_calls(result), [])

    def test_denied_consent_sends_denied_and_clears_cookies_at_load(self) -> None:
        result = run_harness(
            {
                "cookie": "gclid=OLD; gbraid=OLD2; click_captured_at=2026-01-01T00%3A00%3A00.000Z",
                "local_storage": denied_all(),
                "pages": [page(PAGE_URL + "?gclid=AAA")],
                "steps": [ok_lead()],
            }
        )
        body = body_of(result)
        self.assertEqual(click_cookie_writes(result), [])
        self.assertEqual(result["cookie_jar"], {})
        self.assertEqual(body["gclid"], "AAA")
        self.assertEqual(body["click_captured_at"], T1)
        self.assertEqual(body["consent_ad_user_data"], "DENIED")
        self.assertEqual(body["consent_ad_personalization"], "DENIED")
        self.assertEqual(user_data_calls(result), [])

    def test_user_data_follows_ad_user_data_not_ad_storage(self) -> None:
        result = run_harness(
            {
                "local_storage": stored(ad_storage="denied", analytics_storage="denied", ad_personalization="denied"),
                "pages": [page(PAGE_URL + "?gclid=AAA")],
                "steps": [ok_lead()],
            }
        )
        calls = user_data_calls(result)
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][2]["email"], "ada.example@example.com")
        self.assertEqual(click_cookie_writes(result), [])
        self.assertEqual(body_of(result)["consent_ad_user_data"], "GRANTED")
        self.assertEqual(body_of(result)["consent_ad_personalization"], "DENIED")

    def test_stored_choice_is_applied_before_the_tag(self) -> None:
        result = run_harness(
            {
                "local_storage": {"consent_state": json.dumps({"ad_storage": "granted", "ad_user_data": "bogus"})},
                "pages": [page()],
            }
        )
        entries = events(result)
        self.assertEqual(entries[0][:2], ["consent", "default"])
        self.assertEqual(entries[1], ["consent", "update", {"ad_storage": "granted"}])

    def test_unreadable_stored_choices_read_as_unspecified(self) -> None:
        for label, value in (
            ("malformed", "{nope"),
            ("array", "[1]"),
            ("words", '{"ad_storage": "yes"}'),
            ("old key", "x"),
        ):
            with self.subTest(label):
                result = run_harness(
                    {"local_storage": {"consent_state": value}, "pages": [page()], "steps": [ok_lead()]}
                )
                body = body_of(result)
                self.assertEqual(body["consent_ad_user_data"], "UNSPECIFIED")
                self.assertEqual(result["pages"][0]["uncaught"], [])
                self.assertEqual(len(events(result, 0, "consent")), 1)

    def test_old_consent_key_is_ignored(self) -> None:
        result = run_harness({"local_storage": {"consent_choice": "granted"}, "pages": [page()], "steps": [ok_lead()]})
        self.assertEqual(body_of(result)["consent_ad_user_data"], "UNSPECIFIED")

    def test_granting_mid_visit_writes_cookies_and_withdrawing_clears_them(self) -> None:
        result = run_harness(
            {
                "pages": [page(PAGE_URL + "?gclid=AAA")],
                "steps": [consent_step(0, True)],
            }
        )
        self.assertEqual(result["cookie_jar"]["gclid"], "AAA")
        self.assertEqual(unquote(result["cookie_jar"]["click_captured_at"]), T1)
        self.assertEqual(events(result, 0, "consent")[-1][1], "update")
        self.assertEqual(events(result, 0, "consent")[-1][2], dict.fromkeys(SIGNALS, "granted"))

        withdrawn = run_harness(
            {
                "pages": [page(PAGE_URL + "?gclid=AAA")],
                "steps": [consent_step(0, True), consent_step(0, False)],
            }
        )
        for name in CLICK_COOKIES:
            self.assertNotIn(name, withdrawn["cookie_jar"])

    def test_apply_consent_treats_anything_but_true_as_denied(self) -> None:
        result = run_harness(
            {
                "pages": [page()],
                "steps": [{"type": "consent", "page": 0, "choice": {"ad_storage": True, "ad_user_data": "true"}}],
            }
        )
        self.assertEqual(
            events(result, 0, "consent")[-1][2],
            {
                "ad_storage": "granted",
                "analytics_storage": "denied",
                "ad_user_data": "denied",
                "ad_personalization": "denied",
            },
        )

    def test_withdrawal_in_another_tab_is_seen_at_submit(self) -> None:
        result = run_harness(
            {
                "local_storage": stored(),
                "pages": [page(), page()],
                "steps": [consent_step(1, False), ok_lead(0)],
            }
        )
        body = body_of(result, 0)
        self.assertEqual(body["consent_ad_user_data"], "DENIED")
        self.assertEqual(body["consent_ad_personalization"], "DENIED")
        self.assertEqual(user_data_calls(result, 0), [])


@unittest.skipUnless(shutil.which("node"), NODE_MISSING)
class AttributionTests(unittest.TestCase):
    def test_same_click_in_a_second_page_keeps_the_first_timestamp(self) -> None:
        url = PAGE_URL + "?gclid=AAA"
        result = run_harness(
            {
                "local_storage": stored(),
                "pages": [page(url, T1), page(url, T2)],
                "steps": [ok_lead(0), ok_lead(1)],
            }
        )
        self.assertEqual(body_of(result, 0)["click_captured_at"], T1)
        self.assertEqual(body_of(result, 1)["click_captured_at"], T1)

    def test_two_tabs_keep_their_own_click(self) -> None:
        result = run_harness(
            {
                "local_storage": stored(),
                "pages": [page(PAGE_URL + "?gclid=AAA", T1), page(PAGE_URL + "?gclid=BBB", T2)],
                "steps": [ok_lead(0), ok_lead(1)],
            }
        )
        first, second = body_of(result, 0), body_of(result, 1)
        self.assertEqual((first["gclid"], first["click_captured_at"]), ("AAA", T1))
        self.assertEqual((second["gclid"], second["click_captured_at"]), ("BBB", T2))

    def test_older_tab_does_not_overwrite_a_newer_click(self) -> None:
        result = run_harness(
            {
                "pages": [page(PAGE_URL + "?gclid=AAA", T1), page(PAGE_URL + "?gclid=BBB", T2)],
                "steps": [consent_step(1, True), {**consent_step(0, True), "now": T3}],
            }
        )
        self.assertEqual(result["cookie_jar"]["gclid"], "BBB")
        self.assertEqual(unquote(result["cookie_jar"]["click_captured_at"]), T2)

    def test_granted_visitor_gets_the_click_back_from_cookies(self) -> None:
        result = run_harness(
            {
                "cookie": "gclid=OLD; click_captured_at=2026-02-01T00%3A00%3A00.000Z",
                "local_storage": stored(),
                "pages": [page()],
                "steps": [ok_lead()],
            }
        )
        body = body_of(result)
        self.assertEqual(body["gclid"], "OLD")
        self.assertEqual(body["click_captured_at"], "2026-02-01T00:00:00.000Z")
        self.assertNotIn("gbraid", body)

    def test_new_click_replaces_the_stored_set(self) -> None:
        result = run_harness(
            {
                "cookie": "gclid=OLD; gbraid=OLDB; click_captured_at=2026-02-01T00%3A00%3A00.000Z",
                "local_storage": stored(),
                "pages": [page(PAGE_URL + "?gclid=NEW")],
            }
        )
        self.assertEqual(result["cookie_jar"]["gclid"], "NEW")
        self.assertNotIn("gbraid", result["cookie_jar"])

    def test_unreadable_stored_timestamp_does_not_block_a_new_click(self) -> None:
        result = run_harness(
            {
                "cookie": "gclid=OLD; click_captured_at=zzzz",
                "local_storage": stored(),
                "pages": [page(PAGE_URL + "?gclid=NEW")],
                "steps": [ok_lead()],
            }
        )
        self.assertEqual(result["cookie_jar"]["gclid"], "NEW")
        self.assertEqual(unquote(result["cookie_jar"]["click_captured_at"]), T1)
        self.assertEqual(body_of(result)["click_captured_at"], T1)

        from_cookies = run_harness(
            {
                "cookie": "gclid=OLD; click_captured_at=zzzz",
                "local_storage": stored(),
                "pages": [page()],
                "steps": [ok_lead()],
            }
        )
        self.assertEqual(body_of(from_cookies)["gclid"], "OLD")
        self.assertNotIn("click_captured_at", body_of(from_cookies))

    def test_future_stored_timestamp_does_not_block_a_new_click(self) -> None:
        future = "gclid=OLD; click_captured_at=2099-01-01T00%3A00%3A00.000Z"
        result = run_harness(
            {
                "cookie": future,
                "local_storage": stored(),
                "pages": [page(PAGE_URL + "?gclid=NEW")],
                "steps": [ok_lead()],
            }
        )
        self.assertEqual(result["cookie_jar"]["gclid"], "NEW")
        self.assertEqual(unquote(result["cookie_jar"]["click_captured_at"]), T1)
        self.assertEqual(body_of(result)["click_captured_at"], T1)

        same_click = run_harness(
            {
                "cookie": "gclid=NEW; click_captured_at=2099-01-01T00%3A00%3A00.000Z",
                "local_storage": stored(),
                "pages": [page(PAGE_URL + "?gclid=NEW")],
                "steps": [ok_lead()],
            }
        )
        self.assertEqual(body_of(same_click)["click_captured_at"], T1)
        self.assertEqual(unquote(same_click["cookie_jar"]["click_captured_at"]), T1)

        from_cookies = run_harness(
            {"cookie": future, "local_storage": stored(), "pages": [page()], "steps": [ok_lead()]}
        )
        self.assertNotIn("click_captured_at", body_of(from_cookies))

    def test_landing_page_url_keeps_only_attribution_parameters(self) -> None:
        noisy = (
            "https://www.example.com/lp/a?utm_source=g&fbclid=x&email=a%40b.example"
            "&utm_campaign=c&gclid=G1&gad_source=1#top"
        )
        quiet = "https://www.example.com/lp/a?fbclid=x&email=a%40b.example#top"
        result = run_harness(
            {
                "pages": [page(noisy), page(quiet)],
                "steps": [ok_lead(0), ok_lead(1)],
            }
        )
        self.assertEqual(
            body_of(result, 0)["landing_page_url"],
            "https://www.example.com/lp/a?utm_source=g&utm_campaign=c&gclid=G1&gad_source=1",
        )
        self.assertEqual(body_of(result, 1)["landing_page_url"], "https://www.example.com/lp/a")

    def test_national_phone_without_a_country_code_is_sent_raw_and_not_enhanced(self) -> None:
        result = run_harness(
            {
                "local_storage": stored(),
                "pages": [page()],
                "steps": [submit(0, 201, json={"id": "L-1"}, fields={**FIELDS, "phone": "020 7946 0958"})],
            }
        )
        self.assertEqual(body_of(result)["phone"], "020 7946 0958")
        calls = user_data_calls(result)
        self.assertEqual(len(calls), 1)
        self.assertNotIn("phone_number", calls[0][2])

    def test_international_phone_is_enhanced(self) -> None:
        result = run_harness(
            {
                "local_storage": stored(),
                "pages": [page()],
                "steps": [submit(0, 201, json={"id": "L-1"}, fields={**FIELDS, "phone": "+44 7700 900123"})],
            }
        )
        self.assertEqual(user_data_calls(result)[0][2]["phone_number"], "+447700900123")

    def test_hidden_inputs_hold_the_snapshot_after_load(self) -> None:
        result = run_harness({"pages": [page(PAGE_URL + "?gclid=AAA")]})
        self.assertEqual(
            result["pages"][0]["hidden_inputs"],
            {"gclid": "AAA", "gbraid": "", "wbraid": "", "click_captured_at": T1},
        )


@unittest.skipUnless(shutil.which("node"), NODE_MISSING)
class CallTrackingTests(unittest.TestCase):
    def test_tap_to_call_is_off_as_shipped(self) -> None:
        result = run_harness({"pages": [page()], "steps": [{"type": "click_tel", "page": 0}]})
        self.assertEqual(conversions(result), [])
        self.assertEqual(result["pages"][0]["uncaught"], [])

    def test_tap_to_call_fires_when_switched_on(self) -> None:
        result = run_harness(
            {
                "pages": [page()],
                "replacements": [["var CALL_CLICK_TRACKING = false;", "var CALL_CLICK_TRACKING = true;"]],
                "steps": [{"type": "click_tel", "page": 0}],
            }
        )
        found = conversions(result)
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0][2], {"send_to": "AW-XXXXXXXXXX/CALL_CLICK_LABEL"})

    def test_forwarding_number_is_off_as_shipped_and_on_when_switched(self) -> None:
        off = run_harness({"pages": [page()]})
        self.assertEqual([e for e in events(off) if e[0] == "config" and len(e) > 2], [])
        on = run_harness(
            {
                "pages": [page()],
                "replacements": [["var CALL_TRACKING = false;", "var CALL_TRACKING = true;"]],
            }
        )
        configs = [e for e in events(on) if e[0] == "config" and len(e) > 2]
        self.assertEqual(
            configs, [["config", "AW-XXXXXXXXXX/CALL_LABEL", {"phone_conversion_number": "(555) 010-0100"}]]
        )


if __name__ == "__main__":
    unittest.main()
