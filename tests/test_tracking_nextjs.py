"""Tests for the Next.js tracking templates: phone table parity, structure, and execution of the shipped TypeScript."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

if sys.version_info < (3, 11):  # noqa: UP036
    sys.exit("google-ads-skill needs Python 3.11+.")

TESTS_DIR = Path(__file__).resolve().parent
ROOT = TESTS_DIR.parent
sys.path.insert(0, str(ROOT / "skills" / "google-ads" / "scripts"))

import gads  # noqa: E402

TRACKING = ROOT / "skills" / "google-ads" / "assets" / "tracking"
NEXTJS = TRACKING / "nextjs"
GTAG_TS = NEXTJS / "lib" / "gtag.ts"
CLICK_IDS_TS = NEXTJS / "lib" / "click-ids.ts"
LEAD_FORM = NEXTJS / "components" / "LeadForm.tsx"
LAYOUT = NEXTJS / "app" / "layout.tsx"
ROUTE = NEXTJS / "app" / "api" / "leads" / "route.ts"
HTML = TRACKING / "landing-page.html"
FIXTURE = TESTS_DIR / "fixtures" / "phone_cases.json"

S1_RULES = json.loads(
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

EXTRA_CASES = [
    {"input": "+44 (0)20 7946 0958", "country_code": None, "expected": ""},
    {"input": "4930123456", "country_code": "49", "expected": ""},
    {"input": "39054412345", "country_code": "39", "expected": ""},
    {"input": "447911123456", "country_code": "44", "expected": "+447911123456"},
    {"input": "9123456789", "country_code": "91", "expected": "+919123456789"},
    {"input": "12025550123", "country_code": "1", "expected": "+12025550123"},
    {"input": "020 7946 0958", "country_code": "", "expected": ""},
    {"input": "020 7946 0958", "country_code": None, "expected": ""},
    {"input": "+55 011 91234-5678", "country_code": None, "expected": ""},
    {"input": "+1 (0)202 555 0123", "country_code": None, "expected": ""},
    {"input": "+1 202 555 0123 5", "country_code": None, "expected": ""},
    {"input": "+52 01 55 1234 5678", "country_code": None, "expected": ""},
    {"input": "+44 7700 9001234", "country_code": None, "expected": ""},
    {"input": "0055 011 91234 5678", "country_code": "34", "expected": ""},
    {"input": "+44 7700 900123", "country_code": None, "expected": "+447700900123"},
    {"input": "+39 06 1234 5678", "country_code": None, "expected": "+390612345678"},
    {"input": "+7 912 345 6789", "country_code": None, "expected": "+79123456789"},
    {"input": "0044 20 7946 0958", "country_code": "44", "expected": "+442079460958"},
]

DRIVER = r"""
import fs from 'node:fs';

const input = JSON.parse(fs.readFileSync(0, 'utf8'));
const RealDate = Date;
const clock = { now: '2026-01-01T00:00:00.000Z' };

class FakeDate extends RealDate {
  constructor(...args) {
    if (args.length) super(...args);
    else super(clock.now);
  }
  static now() {
    return new RealDate(clock.now).getTime();
  }
}

function define(name, value) {
  Object.defineProperty(globalThis, name, { value, configurable: true, writable: true });
}

define('Date', FakeDate);

const jar = new Map();
let writes = [];

function setCookie(text) {
  writes.push(text);
  const parts = text.split(';').map((part) => part.trim());
  const at = parts[0].indexOf('=');
  const name = parts[0].slice(0, at);
  const value = parts[0].slice(at + 1);
  const maxAge = parts.find((part) => part.toLowerCase().startsWith('max-age='));
  if (maxAge && Number(maxAge.split('=')[1]) <= 0) jar.delete(name);
  else jar.set(name, value);
}

function loadJar(text) {
  jar.clear();
  writes = [];
  for (const pair of (text || '').split('; ')) {
    if (!pair) continue;
    const at = pair.indexOf('=');
    jar.set(pair.slice(0, at), pair.slice(at + 1));
  }
}

const documentStub = {
  get cookie() {
    return [...jar].map(([key, value]) => `${key}=${value}`).join('; ');
  },
  set cookie(value) {
    setCookie(value);
  },
};

function memoryStorage(throws) {
  const map = new Map();
  const fail = () => {
    throw new Error('storage blocked');
  };
  return {
    getItem: (key) => (throws ? fail() : map.has(key) ? map.get(key) : null),
    setItem: (key, value) => (throws ? fail() : map.set(key, String(value))),
  };
}

let counter = 0;
async function openDocument(url, now) {
  counter += 1;
  const mod = await import(`./click-ids.mts?doc=${counter}`);
  return { mod, location: new URL(url), now };
}

function enter(page) {
  clock.now = page.now;
  define('window', { location: page.location });
  define('document', documentStub);
  define('location', page.location);
}

function clickWrites() {
  const names = ['gclid', 'gbraid', 'wbraid', 'click_captured_at'];
  return writes.filter((text) => {
    const first = text.split(';')[0];
    const name = first.split('=')[0];
    const value = first.slice(first.indexOf('=') + 1);
    const maxAge = /max-age=(-?\d+)/.exec(text);
    return names.includes(name) && value !== '' && maxAge && Number(maxAge[1]) > 0;
  });
}

const gtagMod = await import('./gtag.mts');
const out = {};

out.phone = input.cases.map((item) => gtagMod.toE164(item.input, item.country_code));

function runTrack(options) {
  const calls = [];
  define('sessionStorage', memoryStorage(options.storageThrows));
  const record = options.throwing
    ? () => {
        throw new Error('tag failure');
      }
    : (...args) => calls.push(JSON.parse(JSON.stringify(args)));
  define('window', options.noGtag ? {} : { gtag: record });
  let threw = false;
  try {
    for (let i = 0; i < (options.times || 1); i += 1) {
      gtagMod.trackConfirmedLead('L-1', ' Ann@Example.com ', '(202) 555-0123', options.granted);
    }
  } catch {
    threw = true;
  }
  return { calls, threw };
}

out.trackDenied = runTrack({ granted: false });
out.trackGranted = runTrack({ granted: true });
out.trackTwice = runTrack({ granted: true, times: 2 });
out.trackThrowing = runTrack({ granted: true, throwing: true });
out.trackNoGtag = runTrack({ granted: true, noGtag: true });
out.trackStorageThrows = runTrack({ granted: true, storageThrows: true });

{
  const calls = [];
  define('window', { gtag: (...args) => calls.push(args) });
  gtagMod.trackCallClick();
  out.callClickCalls = calls.length;
}

{
  loadJar('');
  const page = await openDocument('https://www.example.com/lp/a?gclid=AAA&utm_source=g', '2026-01-01T10:00:00.000Z');
  enter(page);
  const snapshot = page.mod.captureAttribution(false);
  out.denied = { snapshot, writes: clickWrites(), allWrites: writes.length };
}

{
  loadJar('');
  const first = await openDocument('https://www.example.com/lp/a?gclid=AAA', '2026-01-01T10:00:00.000Z');
  const second = await openDocument('https://www.example.com/lp/a?gclid=BBB', '2026-01-01T11:00:00.000Z');
  enter(first);
  const firstSnapshot = first.mod.captureAttribution(false);
  enter(second);
  const secondSnapshot = second.mod.captureAttribution(false);
  enter(first);
  const firstAgain = first.mod.captureAttribution(false);
  out.twoDocs = { firstSnapshot, secondSnapshot, firstAgain };
}

{
  loadJar('gclid=%; click_captured_at=%E0%A4%A');
  const page = await openDocument('https://www.example.com/lp/a', '2026-01-01T10:00:00.000Z');
  enter(page);
  let threw = false;
  let snapshot = null;
  try {
    snapshot = page.mod.captureAttribution(true);
  } catch {
    threw = true;
  }
  out.malformed = { threw, snapshot };
}

{
  loadJar('');
  const first = await openDocument('https://www.example.com/lp/a?gclid=AAA', '2026-01-01T10:00:00.000Z');
  const second = await openDocument('https://www.example.com/lp/a?gclid=BBB', '2026-01-01T11:00:00.000Z');
  enter(first);
  first.mod.captureAttribution(false);
  enter(second);
  second.mod.captureAttribution(false);
  second.mod.persistAttribution();
  enter(first);
  clock.now = '2026-01-01T12:00:00.000Z';
  first.mod.persistAttribution();
  out.olderTab = { jar: Object.fromEntries(jar) };
}

{
  loadJar('gclid=OLD; click_captured_at=zzzz');
  const page = await openDocument('https://www.example.com/lp/a?gclid=NEW', '2026-01-01T10:00:00.000Z');
  enter(page);
  const snapshot = page.mod.captureAttribution(true);
  out.garbageStamp = { snapshot, jar: Object.fromEntries(jar) };
}

{
  loadJar('gclid=OLD; click_captured_at=zzzz');
  const page = await openDocument('https://www.example.com/lp/a', '2026-01-01T10:00:00.000Z');
  enter(page);
  out.garbageFromCookies = { snapshot: page.mod.captureAttribution(true) };
}

{
  loadJar('gclid=OLD; click_captured_at=2099-01-01T00%3A00%3A00.000Z');
  const page = await openDocument('https://www.example.com/lp/a?gclid=NEW', '2026-01-01T10:00:00.000Z');
  enter(page);
  const snapshot = page.mod.captureAttribution(true);
  out.futureStamp = { snapshot, jar: Object.fromEntries(jar) };
}

{
  loadJar('gclid=NEW; click_captured_at=2099-01-01T00%3A00%3A00.000Z');
  const page = await openDocument('https://www.example.com/lp/a?gclid=NEW', '2026-01-01T10:00:00.000Z');
  enter(page);
  const snapshot = page.mod.captureAttribution(true);
  out.futureSameClick = { snapshot, jar: Object.fromEntries(jar) };
}

{
  loadJar('gclid=OLD; click_captured_at=2099-01-01T00%3A00%3A00.000Z');
  const page = await openDocument('https://www.example.com/lp/a', '2026-01-01T10:00:00.000Z');
  enter(page);
  out.futureFromCookies = { snapshot: page.mod.captureAttribution(true) };
}

{
  loadJar('');
  const page = await openDocument('https://www.example.com/lp/a?gclid=AAA', '2026-01-01T10:00:00.000Z');
  enter(page);
  page.mod.captureAttribution(false);
  const before = writes.length;
  page.mod.persistAttribution();
  out.persistAfterDeny = { before, jar: Object.fromEntries(jar), cookieLines: writes.slice(before) };
}

{
  loadJar('');
  const first = await openDocument('https://www.example.com/lp/a?gclid=AAA', '2026-01-01T10:00:00.000Z');
  enter(first);
  first.mod.captureAttribution(true);
  const second = await openDocument('https://www.example.com/lp/a?gclid=AAA', '2026-01-01T12:00:00.000Z');
  enter(second);
  out.sameIds = { snapshot: second.mod.captureAttribution(true) };
}

{
  loadJar('gclid=OLD; click_captured_at=2025-12-01T00%3A00%3A00.000Z');
  const page = await openDocument('https://www.example.com/lp/a', '2026-01-01T10:00:00.000Z');
  enter(page);
  out.fromCookies = { snapshot: page.mod.captureAttribution(true) };
}

{
  loadJar('gclid=OLD; click_captured_at=2025-12-01T00%3A00%3A00.000Z');
  const page = await openDocument('https://www.example.com/lp/a', '2026-01-01T10:00:00.000Z');
  enter(page);
  out.cookiesBlocked = { snapshot: page.mod.captureAttribution(false) };
}

{
  loadJar('');
  const page = await openDocument('https://www.example.com/lp/a?gclid=AAA', '2026-01-01T10:00:00.000Z');
  enter(page);
  page.mod.captureAttribution(true);
  out.granted = { writes: [...writes], jar: Object.fromEntries(jar) };
  page.mod.clearClickIdCookies();
  out.cleared = { jar: Object.fromEntries(jar) };
}

{
  const page = await openDocument('https://www.example.com/', '2026-01-01T10:00:00.000Z');
  const clean = page.mod.cleanLandingPageUrl;
  out.clean = [
    clean('https://www.example.com/lp/a?utm_source=g&fbclid=x&email=a%40b.example&utm_campaign=c&gclid=G1&gad_source=1#top'),
    clean('https://www.example.com/lp/a?fbclid=x#top'),
    clean('not a url'),
  ];
}

process.stdout.write(JSON.stringify(out));
"""


def extract_rules(source: str) -> dict:
    marker = "const PHONE_RULES ="
    start = source.index(marker) + len(marker)
    while source[start].isspace():
        start += 1
    value, _ = json.JSONDecoder().raw_decode(source, start)
    return value


def strip_flags() -> list[str] | None:
    node = shutil.which("node")
    if node is None:
        return None
    with tempfile.TemporaryDirectory() as tmp:
        probe = Path(tmp) / "probe.mts"
        probe.write_text("const value: number = 1;\nconsole.log(value);\n", encoding="utf-8")
        for flags in ([], ["--experimental-strip-types"]):
            result = subprocess.run([node, *flags, str(probe)], capture_output=True, text=True, timeout=60, cwd=tmp)
            if result.returncode == 0 and result.stdout.strip() == "1":
                return flags
    return None


class ParityTests(unittest.TestCase):
    def setUp(self) -> None:
        self.source = GTAG_TS.read_text(encoding="utf-8")

    def test_rules_equal_gads(self) -> None:
        self.assertEqual(extract_rules(self.source), gads.PHONE_RULES)

    def test_rules_equal_spec_table(self) -> None:
        self.assertEqual(extract_rules(self.source), S1_RULES)

    def test_rules_equal_html_template(self) -> None:
        self.assertEqual(extract_rules(self.source), extract_rules(HTML.read_text(encoding="utf-8")))

    def test_settings_are_declared_empty(self) -> None:
        for name in ("PHONE_COUNTRY_CODE", "CALL_CONVERSION", "PHONE_CONVERSION_NUMBER", "CALL_CLICK_CONVERSION"):
            pattern = rf"export const {name}(?::\s*string)?\s*=\s*'';"
            self.assertRegex(self.source, pattern, f"gtag.ts must declare {name} as an empty string")


class StructureTests(unittest.TestCase):
    def read(self, path: Path) -> str:
        return path.read_text(encoding="utf-8")

    def test_form_posts_and_waits_for_hydration(self) -> None:
        source = self.read(LEAD_FORM)
        self.assertRegex(source, r'<form[^>]*method="post"', 'LeadForm.tsx <form must carry method="post"')
        button = re.search(r"<button[^>]*disabled=\{([^}]*)\}", source)
        self.assertIsNotNone(button, "LeadForm.tsx submit button needs a disabled expression")
        self.assertIn("!hydrated", button.group(1), "the submit button's disabled expression must contain !hydrated")

    def test_form_drops_old_patterns(self) -> None:
        source = self.read(LEAD_FORM)
        self.assertNotRegex(source, r"useRef<ClickIds>", "LeadForm.tsx must not keep a ClickIds ref")
        self.assertNotIn("window.location.href", source, "LeadForm.tsx must not send window.location.href")
        self.assertNotRegex(source, r"<input[^>]*type=\"hidden\"", "LeadForm.tsx must have no hidden input")
        self.assertNotRegex(source, r"<input[^>]*hidden", "LeadForm.tsx must have no hidden input")

    def test_layout(self) -> None:
        source = self.read(LAYOUT)
        self.assertIn("CONSENT_STORAGE_KEY", source, "layout.tsx must read the consent key through CONSENT_STORAGE_KEY")
        self.assertIn("<AttributionCapture", source, "layout.tsx must render <AttributionCapture")
        self.assertNotIn("consent_choice", source, "layout.tsx must not use the old consent_choice key")

    def test_no_legacy_strings_under_nextjs(self) -> None:
        for path in sorted(NEXTJS.rglob("*")):
            if not path.is_file():
                continue
            source = path.read_text(encoding="utf-8")
            self.assertNotIn("consent_choice", source, f"{path.name} still mentions consent_choice")
            self.assertNotIn("'+1'", source, f"{path.name} still contains the quoted '+1' default")

    def test_route(self) -> None:
        source = self.read(ROUTE)
        self.assertNotRegex(
            source, r"str\(body\.(gclid|gbraid|wbraid)", "route.ts must not truncate click ids with str()"
        )
        self.assertNotRegex(source, r"\.slice\(", "route.ts must not truncate anything with .slice(")
        self.assertIn("dropped_fields", source, "route.ts must record dropped_fields")
        stub = re.search(r"async function saveLead[\s\S]*?\n}\n", source)
        self.assertIsNotNone(stub, "route.ts must still define saveLead")
        self.assertIn("throw new Error", stub.group(0), "saveLead must still throw until it is connected")

    def test_consent_module_has_no_top_level_browser_access(self) -> None:
        source = self.read(NEXTJS / "lib" / "consent.ts")
        self.assertNotRegex(source, r"(?m)^(const|let|var)\b[^\n]*\b(window|document|localStorage|sessionStorage)\b")
        self.assertIn("export const CONSENT_STORAGE_KEY = 'consent_state'", source)


class ExecutionTests(unittest.TestCase):
    result: dict = {}
    skip_reason = ""

    @classmethod
    def setUpClass(cls) -> None:
        node = shutil.which("node")
        if node is None:
            cls.skip_reason = "node is not on PATH"
            return
        flags = strip_flags()
        if flags is None:
            cls.skip_reason = "node cannot strip TypeScript types"
            return
        cases = json.loads(FIXTURE.read_text(encoding="utf-8")) + EXTRA_CASES
        cls.cases = cases
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            (work / "gtag.mts").write_text(GTAG_TS.read_text(encoding="utf-8"), encoding="utf-8")
            (work / "click-ids.mts").write_text(CLICK_IDS_TS.read_text(encoding="utf-8"), encoding="utf-8")
            (work / "driver.mjs").write_text(DRIVER, encoding="utf-8")
            run = subprocess.run(
                [node, *flags, str(work / "driver.mjs")],
                input=json.dumps({"cases": cases}),
                capture_output=True,
                text=True,
                timeout=60,
                cwd=tmp,
            )
        if run.returncode != 0:
            raise RuntimeError(f"driver failed: {run.stderr[-2000:]}")
        cls.result = json.loads(run.stdout)

    def setUp(self) -> None:
        if self.skip_reason:
            self.skipTest(self.skip_reason)

    def test_fixture_cases(self) -> None:
        failures = []
        for case, got in zip(self.cases, self.result["phone"], strict=True):
            if got != case["expected"]:
                failures.append(
                    f"toE164({case['input']!r}, {case['country_code']!r}) -> {got!r}, want {case['expected']!r}"
                )
        self.assertEqual(failures, [], "\n".join(failures))

    def test_user_data_only_when_granted(self) -> None:
        denied = self.result["trackDenied"]
        self.assertFalse(denied["threw"])
        self.assertEqual([c[0] for c in denied["calls"]], ["event", "event"])
        self.assertNotIn("set", [c[0] for c in denied["calls"]], "user_data was set without ad_user_data granted")
        self.assertEqual(denied["calls"][0][1], "conversion")
        self.assertEqual(denied["calls"][0][2]["transaction_id"], "L-1")
        self.assertEqual(denied["calls"][1], ["event", "generate_lead"])

    def test_set_comes_before_conversion_when_granted(self) -> None:
        calls = self.result["trackGranted"]["calls"]
        self.assertEqual([c[0] for c in calls], ["set", "event", "event"])
        self.assertEqual(calls[0], ["set", "user_data", {"email": "ann@example.com"}])
        self.assertEqual(calls[1][1], "conversion")
        self.assertEqual(calls[2], ["event", "generate_lead"])

    def test_same_lead_fires_once(self) -> None:
        self.assertEqual(len(self.result["trackTwice"]["calls"]), 3)

    def test_failures_never_throw(self) -> None:
        for key in ("trackThrowing", "trackNoGtag", "trackStorageThrows"):
            self.assertFalse(self.result[key]["threw"], f"{key} threw")
        self.assertEqual(len(self.result["trackStorageThrows"]["calls"]), 3)
        self.assertEqual(self.result["trackNoGtag"]["calls"], [])

    def test_call_click_is_off_by_default(self) -> None:
        self.assertEqual(self.result["callClickCalls"], 0)

    def test_denied_consent_writes_no_cookie_and_keeps_ids(self) -> None:
        denied = self.result["denied"]
        self.assertEqual(denied["snapshot"]["clickIds"], {"gclid": "AAA"})
        self.assertEqual(denied["snapshot"]["clickCapturedAt"], "2026-01-01T10:00:00.000Z")
        self.assertEqual(denied["allWrites"], 0)
        self.assertEqual(denied["snapshot"]["landingPageUrl"], "https://www.example.com/lp/a?gclid=AAA&utm_source=g")

    def test_two_documents_keep_their_own_ids(self) -> None:
        docs = self.result["twoDocs"]
        self.assertEqual(docs["firstSnapshot"]["clickIds"], {"gclid": "AAA"})
        self.assertEqual(docs["secondSnapshot"]["clickIds"], {"gclid": "BBB"})
        self.assertEqual(docs["firstAgain"]["clickIds"], {"gclid": "AAA"})
        self.assertEqual(docs["firstAgain"]["clickCapturedAt"], "2026-01-01T10:00:00.000Z")
        self.assertEqual(docs["secondSnapshot"]["clickCapturedAt"], "2026-01-01T11:00:00.000Z")

    def test_malformed_cookie_does_not_throw(self) -> None:
        malformed = self.result["malformed"]
        self.assertFalse(malformed["threw"])
        self.assertEqual(malformed["snapshot"]["clickIds"], {})
        self.assertEqual(malformed["snapshot"]["clickCapturedAt"], "")

    def test_older_tab_does_not_overwrite_newer_click(self) -> None:
        jar = self.result["olderTab"]["jar"]
        self.assertEqual(jar["gclid"], "BBB")
        self.assertEqual(jar["click_captured_at"], "2026-01-01T11%3A00%3A00.000Z")

    def test_unreadable_stored_timestamp_does_not_block_a_new_click(self) -> None:
        jar = self.result["garbageStamp"]["jar"]
        self.assertEqual(jar["gclid"], "NEW")
        self.assertEqual(jar["click_captured_at"], "2026-01-01T10%3A00%3A00.000Z")
        self.assertEqual(self.result["garbageStamp"]["snapshot"]["clickCapturedAt"], "2026-01-01T10:00:00.000Z")
        self.assertEqual(self.result["garbageFromCookies"]["snapshot"]["clickCapturedAt"], "")

    def test_future_stored_timestamp_does_not_block_a_new_click(self) -> None:
        now = "2026-01-01T10:00:00.000Z"
        future = self.result["futureStamp"]
        self.assertEqual(future["jar"]["gclid"], "NEW")
        self.assertEqual(future["jar"]["click_captured_at"], "2026-01-01T10%3A00%3A00.000Z")
        self.assertEqual(future["snapshot"]["clickCapturedAt"], now)
        same = self.result["futureSameClick"]
        self.assertEqual(same["snapshot"]["clickCapturedAt"], now)
        self.assertEqual(same["jar"]["click_captured_at"], "2026-01-01T10%3A00%3A00.000Z")
        self.assertEqual(self.result["futureFromCookies"]["snapshot"]["clickCapturedAt"], "")

    def test_persist_after_denied_capture_writes_cookies(self) -> None:
        after = self.result["persistAfterDeny"]
        self.assertEqual(after["before"], 0)
        self.assertEqual(after["jar"]["gclid"], "AAA")

    def test_same_ids_keep_stored_timestamp(self) -> None:
        self.assertEqual(self.result["sameIds"]["snapshot"]["clickCapturedAt"], "2026-01-01T10:00:00.000Z")

    def test_cookies_are_read_only_when_allowed(self) -> None:
        allowed = self.result["fromCookies"]["snapshot"]
        self.assertEqual(allowed["clickIds"], {"gclid": "OLD"})
        self.assertEqual(allowed["clickCapturedAt"], "2025-12-01T00:00:00.000Z")
        blocked = self.result["cookiesBlocked"]["snapshot"]
        self.assertEqual(blocked["clickIds"], {})
        self.assertEqual(blocked["clickCapturedAt"], "")

    def test_cookie_attributes_and_clearing(self) -> None:
        lines = self.result["granted"]["writes"]
        gclid = next(line for line in lines if line.startswith("gclid="))
        self.assertIn("max-age=7776000", gclid)
        self.assertIn("path=/", gclid)
        self.assertIn("SameSite=Lax", gclid)
        self.assertIn("Secure", gclid)
        self.assertEqual(self.result["granted"]["jar"]["gclid"], "AAA")
        self.assertEqual(self.result["cleared"]["jar"], {})

    def test_landing_page_url_is_cleaned(self) -> None:
        clean = self.result["clean"]
        self.assertEqual(clean[0], "https://www.example.com/lp/a?utm_source=g&utm_campaign=c&gclid=G1&gad_source=1")
        self.assertEqual(clean[1], "https://www.example.com/lp/a")
        self.assertEqual(clean[2], "")


if __name__ == "__main__":
    unittest.main()
