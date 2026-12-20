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
sys.path.insert(0, str(TESTS_DIR))

from test_tracking_nextjs import strip_flags  # noqa: E402

NEXTJS = ROOT / "skills" / "google-ads" / "assets" / "tracking" / "nextjs"
FORWARDER_TS = NEXTJS / "lib" / "lead-forwarder.ts"
ROUTE = NEXTJS / "app" / "api" / "leads" / "route.ts"

URL = "https://hooks.example.com/lead"
SECRET = "placeholder-secret-0123456789"
LEAD = {"name": "Ann Example", "email": "ann@example.com", "phone": "+12025550123", "gclid": "PLACEHOLDER_CLICK"}
LEAK_BODY = "upstream-body-marker-7781"

DRIVER = r"""
import fs from 'node:fs';

const input = JSON.parse(fs.readFileSync(0, 'utf8'));
const { forwardLead } = await import('./lead-forwarder.mts');

function recorder(respond) {
  const calls = [];
  const impl = async (url, init) => {
    calls.push({
      url,
      method: init.method,
      headers: init.headers,
      redirect: init.redirect,
      hasSignal: Boolean(init.signal),
      body: init.body,
    });
    return respond(init);
  };
  return { calls, impl };
}

function reply(status, text) {
  return () => ({ status, ok: status >= 200 && status < 300, text: async () => text });
}

function replyWithLength(length) {
  return () => ({
    status: 200,
    ok: true,
    headers: new Headers({ 'content-length': String(length) }),
    text: async () => {
      throw new Error('body must not be read');
    },
  });
}

function replyStreamed(chunkSize, chunkCount, state) {
  return () => ({
    status: 200,
    ok: true,
    headers: new Headers(),
    text: async () => {
      throw new Error('text must not be used when a reader exists');
    },
    body: {
      getReader() {
        let sent = 0;
        return {
          read: async () => {
            if (sent >= chunkCount) return { done: true, value: undefined };
            sent += 1;
            state.chunksRead = sent;
            return { done: false, value: new Uint8Array(chunkSize).fill(32) };
          },
          cancel: async () => {
            state.cancelled = true;
          },
        };
      },
    },
  });
}

async function attempt(env, respond, timeoutMs) {
  const rec = recorder(respond);
  try {
    const value = await forwardLead(input.lead, env, rec.impl, timeoutMs);
    return { value, threw: false, message: '', calls: rec.calls };
  } catch (error) {
    return { value: null, threw: true, message: String(error && error.message), calls: rec.calls };
  }
}

const good = { LEAD_WEBHOOK_URL: input.url, LEAD_WEBHOOK_SECRET: input.secret };
const ok = reply(200, JSON.stringify({ id: ' L-1 ' }));
const out = {};

out.unset = await attempt({}, ok);
out.blank = await attempt({ LEAD_WEBHOOK_URL: '   ', LEAD_WEBHOOK_SECRET: input.secret }, ok);
out.http = await attempt({ ...good, LEAD_WEBHOOK_URL: 'http://hooks.example.com/lead' }, ok);
out.credentials = await attempt({ ...good, LEAD_WEBHOOK_URL: 'https://user:pass@example.com/lead' }, ok);
out.unparsable = await attempt({ ...good, LEAD_WEBHOOK_URL: 'not a url' }, ok);
out.noSecret = await attempt({ LEAD_WEBHOOK_URL: input.url }, ok);
out.blankSecret = await attempt({ ...good, LEAD_WEBHOOK_SECRET: '                ' }, ok);
out.shortSecret = await attempt({ ...good, LEAD_WEBHOOK_SECRET: 'short' }, ok);
out.success = await attempt(good, ok);
out.status500 = await attempt(good, reply(500, input.leak));
out.status502 = await attempt(good, reply(502, input.leak));
out.noId = await attempt(good, reply(200, JSON.stringify({ ok: true, note: input.leak })));
out.blankId = await attempt(good, reply(200, JSON.stringify({ id: '  ' })));
out.numericId = await attempt(good, reply(200, JSON.stringify({ id: 7 })));
out.nullBody = await attempt(good, reply(200, 'null'));
out.notJson = await attempt(good, reply(200, input.leak));
out.newlineSecret = await attempt({ ...good, LEAD_WEBHOOK_SECRET: 'abcdefgh\nijklmnopqrstuvwxyz' }, ok);
out.spaceSecret = await attempt({ ...good, LEAD_WEBHOOK_SECRET: 'a' + ' '.repeat(15) }, ok);
out.bigLength = await attempt(good, replyWithLength(65537));
out.bigStreamState = {};
out.bigStream = await attempt(good, replyStreamed(40000, 3, out.bigStreamState));
out.okStream = await attempt(good, replyStreamed(10, 2, {}));
out.bigText = await attempt(good, reply(200, JSON.stringify({ id: 'x', pad: '\u00e9'.repeat(33000) })));
out.longId = await attempt(good, reply(200, JSON.stringify({ id: 'a'.repeat(201) })));
out.maxId = await attempt(good, reply(200, JSON.stringify({ id: 'a'.repeat(200) })));
out.newlineId = await attempt(good, reply(200, JSON.stringify({ id: 'a\nb' })));
out.delId = await attempt(good, reply(200, JSON.stringify({ id: 'a\u007fb' })));
out.rejects = await attempt(good, () => {
  throw new Error(`network down ${input.secret} ${input.leak}`);
});
out.timeout = await attempt(
  good,
  (init) =>
    new Promise((_, reject) => {
      init.signal.addEventListener('abort', () => reject(new Error(`aborted ${input.secret}`)));
    }),
  50,
);

process.stdout.write(JSON.stringify(out));
"""


class SourceTests(unittest.TestCase):
    def test_forwarder_has_no_console_and_no_next_import(self) -> None:
        source = FORWARDER_TS.read_text(encoding="utf-8")
        self.assertNotRegex(source, r"console\.")
        self.assertNotRegex(source, r"from 'next")

    def test_route_save_lead_forwards_and_still_throws(self) -> None:
        source = ROUTE.read_text(encoding="utf-8")
        stub = re.search(r"async function saveLead[\s\S]*?\n}\n", source)
        self.assertIsNotNone(stub)
        self.assertIn("forwardLead(", stub.group(0))
        self.assertIn("throw new Error", stub.group(0))
        self.assertIn("set LEAD_WEBHOOK_URL", stub.group(0))
        self.assertNotIn(".slice(", source)

    def test_route_imports_the_forwarder(self) -> None:
        source = ROUTE.read_text(encoding="utf-8")
        self.assertRegex(source, r"import \{ forwardLead \} from '@/lib/lead-forwarder';")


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
        payload = {"lead": LEAD, "url": URL, "secret": SECRET, "leak": LEAK_BODY}
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            (work / "lead-forwarder.mts").write_text(FORWARDER_TS.read_text(encoding="utf-8"), encoding="utf-8")
            (work / "driver.mjs").write_text(DRIVER, encoding="utf-8")
            run = subprocess.run(
                [node, *flags, str(work / "driver.mjs")],
                input=json.dumps(payload),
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

    def test_not_configured_returns_null_without_a_call(self) -> None:
        for key in ("unset", "blank"):
            with self.subTest(key=key):
                got = self.result[key]
                self.assertFalse(got["threw"])
                self.assertIsNone(got["value"])
                self.assertEqual(got["calls"], [])

    def test_bad_url_throws_without_a_call(self) -> None:
        for key in ("http", "credentials", "unparsable"):
            with self.subTest(key=key):
                got = self.result[key]
                self.assertTrue(got["threw"])
                self.assertEqual(got["calls"], [])
                self.assertNotIn(SECRET, got["message"])

    def test_bad_secret_throws_without_a_call(self) -> None:
        for key in ("noSecret", "blankSecret", "shortSecret"):
            with self.subTest(key=key):
                got = self.result[key]
                self.assertTrue(got["threw"])
                self.assertEqual(got["calls"], [])

    def test_success_returns_trimmed_id_and_sends_the_contract_request(self) -> None:
        got = self.result["success"]
        self.assertFalse(got["threw"])
        self.assertEqual(got["value"], {"id": "L-1"})
        self.assertEqual(len(got["calls"]), 1)
        call = got["calls"][0]
        self.assertEqual(call["url"], URL)
        self.assertEqual(call["method"], "POST")
        self.assertEqual(call["headers"]["Authorization"], f"Bearer {SECRET}")
        self.assertEqual(call["headers"]["Content-Type"], "application/json")
        self.assertEqual(call["redirect"], "error")
        self.assertTrue(call["hasSignal"])
        self.assertEqual(json.loads(call["body"]), LEAD)

    def test_failures_throw_without_leaking(self) -> None:
        for key in ("status500", "status502", "noId", "blankId", "numericId", "nullBody", "notJson", "rejects"):
            with self.subTest(key=key):
                got = self.result[key]
                self.assertTrue(got["threw"])
                self.assertIsNone(got["value"])
                self.assertEqual(len(got["calls"]), 1)
                for secret_text in (SECRET, LEAK_BODY, *[str(v) for v in LEAD.values()]):
                    self.assertNotIn(secret_text, got["message"])

    def test_status_is_named_in_the_message(self) -> None:
        self.assertEqual(self.result["status502"]["message"], "lead webhook answered 502")

    def test_unsafe_header_secrets_throw_without_a_call(self) -> None:
        for key in ("newlineSecret", "spaceSecret"):
            with self.subTest(key=key):
                got = self.result[key]
                self.assertTrue(got["threw"])
                self.assertEqual(got["calls"], [])
                self.assertEqual(
                    got["message"], "lead webhook secret must be at least 16 visible characters with no spaces"
                )

    def test_a_response_over_the_limit_is_refused(self) -> None:
        for key in ("bigLength", "bigStream", "bigText"):
            with self.subTest(key=key):
                got = self.result[key]
                self.assertTrue(got["threw"])
                self.assertEqual(got["message"], "lead webhook answer is too large")

    def test_a_streamed_body_is_cut_off_once_the_limit_is_passed(self) -> None:
        self.assertEqual(self.result["bigStreamState"]["chunksRead"], 2)
        self.assertTrue(self.result["bigStreamState"]["cancelled"])

    def test_a_small_streamed_body_is_read_through_the_reader_but_is_not_json(self) -> None:
        got = self.result["okStream"]
        self.assertTrue(got["threw"])
        self.assertEqual(got["message"], "lead webhook answered with a body that is not JSON")

    def test_the_lead_id_must_be_short_and_printable(self) -> None:
        for key in ("longId", "newlineId", "delId"):
            with self.subTest(key=key):
                got = self.result[key]
                self.assertTrue(got["threw"])
                self.assertEqual(got["message"], "lead webhook answered without a lead id")
        self.assertEqual(self.result["maxId"]["value"], {"id": "a" * 200})

    def test_timeout_throws(self) -> None:
        got = self.result["timeout"]
        self.assertTrue(got["threw"])
        self.assertEqual(len(got["calls"]), 1)
        self.assertNotIn(SECRET, got["message"])


if __name__ == "__main__":
    unittest.main()
