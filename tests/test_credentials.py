from __future__ import annotations

import contextlib
import io
import json
import os
import stat
import sys
import tempfile
import time
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

if sys.version_info < (3, 11):  # noqa: UP036
    sys.exit(f"google-ads-skill needs Python 3.11+ (found {sys.version_info[0]}.{sys.version_info[1]}).")

TESTS_DIR = Path(__file__).resolve().parent
SCRIPTS_DIR = TESTS_DIR.parent / "skills" / "google-ads" / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import gads  # noqa: E402

CID = "1234567890"
CFG_A = {"client_id": "client-a", "client_secret": "secret-a", "refresh_token": "refresh-a"}
CFG_B = {"client_id": "client-b", "client_secret": "secret-b", "refresh_token": "refresh-a"}
CFG_A_ROTATED = {"client_id": "client-a", "client_secret": "secret-a", "refresh_token": "refresh-b"}


class FakeTokenResponse:
    def __init__(self, token: str) -> None:
        self._raw = json.dumps({"access_token": token, "expires_in": 3600}).encode()

    def __enter__(self) -> FakeTokenResponse:
        return self

    def __exit__(self, *_a: object) -> None:
        return None

    def read(self) -> bytes:
        return self._raw


class UnreadableAdc:
    def exists(self) -> bool:
        raise AssertionError("the ADC file must not be opened")

    def read_text(self, *_a: Any, **_k: Any) -> str:
        raise AssertionError("the ADC file must not be read")

    def __str__(self) -> str:
        return "unreadable-adc"


class CredentialBase(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        env = {k: v for k, v in os.environ.items() if not k.startswith("GOOGLE_ADS_")}
        env.update(
            HOME=str(self.tmp / "home"),
            XDG_CACHE_HOME=str(self.tmp / "cache"),
            XDG_STATE_HOME=str(self.tmp / "state"),
            GOOGLE_ADS_CONFIGURATION_FILE_PATH=str(self.tmp / "none.yaml"),
            GOOGLE_APPLICATION_CREDENTIALS=str(self.tmp / "adc.json"),
        )
        for key in [k for k in env if k.startswith("GOOGLE_ADS_") and k != "GOOGLE_ADS_CONFIGURATION_FILE_PATH"]:
            del env[key]
        patcher = mock.patch.dict(os.environ, env, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.cache = self.tmp / "cache"
        patches = [
            mock.patch.object(gads, "TOKEN_CACHE", self.cache / "oauth_token.json"),
            mock.patch.object(gads, "QUERY_CACHE_DIR", self.cache / "queries"),
            mock.patch.object(gads, "VERSION_CACHE", self.cache / "api_version.json"),
            mock.patch.object(gads, "RATE_STATE_FILE", self.cache / "rate.json"),
            mock.patch.object(gads, "ADC_PATH", self.tmp / "adc.json"),
            mock.patch.object(gads, "acquire_rate_slot", lambda *_a, **_k: 0.0),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def write_token_cache(self, payload: Any) -> None:
        gads.TOKEN_CACHE.parent.mkdir(parents=True, exist_ok=True)
        gads.TOKEN_CACHE.write_text(payload if isinstance(payload, str) else json.dumps(payload), encoding="utf-8")

    def mint(self, cfg: dict[str, str], *, force: bool = False, token: str = "minted") -> tuple[str, list[Any]]:
        calls: list[Any] = []

        def fake_urlopen(req: Any, timeout: float = 0) -> Any:
            calls.append(req.full_url)
            return FakeTokenResponse(token)

        with mock.patch.object(gads.urllib.request, "urlopen", fake_urlopen):
            return gads.mint_access_token(cfg, force=force), calls


class TokenCacheTests(CredentialBase):
    def valid_entry(self, cfg: dict[str, str], **overrides: Any) -> dict[str, Any]:
        entry = {
            "fingerprint": gads.credential_fingerprint(cfg),
            "access_token": "cached",
            "expires_at": time.time() + 3000,
        }
        entry.update(overrides)
        return entry

    def test_same_credential_hits_the_cache(self) -> None:
        self.write_token_cache(self.valid_entry(CFG_A))
        token, calls = self.mint(CFG_A)
        self.assertEqual((token, calls), ("cached", []))

    def test_other_client_id_misses(self) -> None:
        self.write_token_cache(self.valid_entry(CFG_A))
        token, calls = self.mint(CFG_B)
        self.assertEqual(token, "minted")
        self.assertEqual(len(calls), 1)

    def test_rotated_refresh_token_misses(self) -> None:
        self.write_token_cache(self.valid_entry(CFG_A))
        token, calls = self.mint(CFG_A_ROTATED)
        self.assertEqual(token, "minted")
        self.assertEqual(len(calls), 1)

    def test_unkeyed_old_file_misses(self) -> None:
        self.write_token_cache({"access_token": "old", "expires_at": time.time() + 3000})
        token, calls = self.mint(CFG_A)
        self.assertEqual(token, "minted")
        self.assertEqual(len(calls), 1)

    def test_bad_cache_contents_miss(self) -> None:
        bad = [
            "{not json",
            "[]",
            "null",
            self.valid_entry(CFG_A, access_token=""),
            self.valid_entry(CFG_A, access_token=None),
            self.valid_entry(CFG_A, expires_at="9999999999"),
            self.valid_entry(CFG_A, expires_at=True),
            self.valid_entry(CFG_A, expires_at=time.time() + 60),
            self.valid_entry(CFG_A, fingerprint=None),
        ]
        for payload in bad:
            with self.subTest(payload=payload):
                self.write_token_cache(payload)
                token, calls = self.mint(CFG_A)
                self.assertEqual(token, "minted")
                self.assertEqual(len(calls), 1)

    def test_force_mints_even_with_a_valid_hit(self) -> None:
        self.write_token_cache(self.valid_entry(CFG_A))
        token, calls = self.mint(CFG_A, force=True, token="forced")
        self.assertEqual(token, "forced")
        self.assertEqual(len(calls), 1)
        stored = json.loads(gads.TOKEN_CACHE.read_text(encoding="utf-8"))
        self.assertEqual(set(stored), {"fingerprint", "access_token", "expires_at"})
        self.assertEqual(stored["fingerprint"], gads.credential_fingerprint(CFG_A))

    def test_resolution_error_raises_before_any_cache_is_read(self) -> None:
        self.write_token_cache(self.valid_entry(CFG_A))
        with self.assertRaises(gads.ConfigError):
            gads.mint_access_token({"client_id": "x", "refresh_token": "y"})

    def test_oauth_error_body_is_redacted(self) -> None:
        import email.message
        import urllib.error

        body = b'{"error": "bad", "detail": "ya29.SECRETTOKENVALUE for jane@example.com"}'
        err = urllib.error.HTTPError("https://example.invalid", 400, "bad", email.message.Message(), io.BytesIO(body))
        with (
            mock.patch.object(gads.urllib.request, "urlopen", side_effect=err),
            self.assertRaises(gads.ConfigError) as ctx,
        ):
            gads.mint_access_token(CFG_A)
        self.assertNotIn("SECRETTOKENVALUE", str(ctx.exception))
        self.assertNotIn("jane@example.com", str(ctx.exception))

    def test_fingerprint_is_a_digest_of_client_id_and_refresh_token(self) -> None:
        fingerprint = gads.credential_fingerprint(CFG_A)
        self.assertEqual(len(fingerprint), 64)
        self.assertEqual(fingerprint, gads.credential_fingerprint({**CFG_A, "client_secret": "other"}))
        self.assertNotEqual(fingerprint, gads.credential_fingerprint(CFG_A_ROTATED))


class ResolutionTests(CredentialBase):
    def test_complete_config_is_dedicated(self) -> None:
        creds, source = gads.oauth_credentials(CFG_A)
        self.assertEqual((creds, source), (CFG_A, "dedicated_oauth_client"))

    def test_partial_environment_with_no_file_names_the_missing_key_and_skips_adc(self) -> None:
        env = {"GOOGLE_ADS_CLIENT_ID": "client-a", "GOOGLE_ADS_REFRESH_TOKEN": "refresh-a"}
        with (
            mock.patch.dict(os.environ, env),
            mock.patch.object(gads, "ADC_PATH", UnreadableAdc()),
        ):
            cfg = gads.load_config(self.tmp / "missing.yaml")
            with self.assertRaises(gads.ConfigError) as ctx:
                gads.oauth_credentials(cfg)
        message = str(ctx.exception)
        self.assertIn("client_secret not set", message)
        self.assertIn("found client_id, refresh_token", message)
        self.assertNotIn("client-a", message)
        self.assertNotIn("refresh-a", message)

    def test_partial_config_in_a_file_is_the_same_error(self) -> None:
        path = self.tmp / "partial.yaml"
        path.write_text("client_id: client-a\nrefresh_token: refresh-a\n", encoding="utf-8")
        path.chmod(0o600)
        with mock.patch.object(gads, "ADC_PATH", UnreadableAdc()):
            cfg = gads.load_config(path)
            with self.assertRaises(gads.ConfigError) as ctx:
                gads.oauth_credentials(cfg)
        self.assertIn("client_secret not set", str(ctx.exception))

    def test_nothing_set_uses_adc(self) -> None:
        adc = {"client_id": "adc-client", "client_secret": "adc-secret", "refresh_token": "adc-refresh"}
        (self.tmp / "adc.json").write_text(json.dumps(adc), encoding="utf-8")
        creds, source = gads.oauth_credentials({})
        self.assertEqual((creds, source), (adc, "gcloud_adc"))

    def test_adc_missing_keys_are_named(self) -> None:
        (self.tmp / "adc.json").write_text(json.dumps({"client_id": "adc-client"}), encoding="utf-8")
        with self.assertRaises(gads.ConfigError) as ctx:
            gads.oauth_credentials({})
        self.assertIn("client_secret", str(ctx.exception))
        self.assertIn("refresh_token", str(ctx.exception))

    def test_no_adc_file_is_an_error(self) -> None:
        with self.assertRaises(gads.ConfigError):
            gads.oauth_credentials({})

    def test_environment_is_ignored_when_a_file_exists(self) -> None:
        path = self.tmp / "file.yaml"
        path.write_text("login_customer_id: 123-456-7890\n", encoding="utf-8")
        path.chmod(0o600)
        env = {
            "GOOGLE_ADS_CLIENT_ID": "env-client",
            "GOOGLE_ADS_CLIENT_SECRET": "env-secret",
            "GOOGLE_ADS_REFRESH_TOKEN": "env-refresh",
        }
        with mock.patch.dict(os.environ, env):
            cfg = gads.load_config(path)
        self.assertNotIn("client_id", cfg)
        self.assertEqual(cfg["login_customer_id"], CID)

    def test_complete_environment_with_no_file(self) -> None:
        env = {
            "GOOGLE_ADS_CLIENT_ID": "env-client",
            "GOOGLE_ADS_CLIENT_SECRET": "env-secret",
            "GOOGLE_ADS_REFRESH_TOKEN": "env-refresh",
            "GOOGLE_ADS_LOGIN_CUSTOMER_ID": "123-456-7890",
        }
        with mock.patch.dict(os.environ, env):
            cfg = gads.load_config(self.tmp / "missing.yaml")
        self.assertEqual(cfg["login_customer_id"], CID)
        self.assertEqual(gads.oauth_credentials(cfg)[1], "dedicated_oauth_client")

    def test_nothing_set_and_no_file_keeps_the_existing_error(self) -> None:
        with self.assertRaises(gads.ConfigError) as ctx:
            gads.load_config(self.tmp / "missing.yaml")
        self.assertIn("No credential file found", str(ctx.exception))

    def test_invalid_customer_ids_in_config_are_rejected(self) -> None:
        for key in ("login_customer_id", "linked_customer_id"):
            path = self.tmp / f"{key}.yaml"
            path.write_text(f"{key}: 12-34\n", encoding="utf-8")
            path.chmod(0o600)
            with self.subTest(key=key), self.assertRaises(gads.ConfigError) as ctx:
                gads.load_config(path)
            self.assertIn(f"{key} in {path}", str(ctx.exception))

    def test_invalid_login_customer_id_in_environment_names_the_environment(self) -> None:
        env = {
            "GOOGLE_ADS_CLIENT_ID": "c",
            "GOOGLE_ADS_CLIENT_SECRET": "s",
            "GOOGLE_ADS_REFRESH_TOKEN": "r",
            "GOOGLE_ADS_LOGIN_CUSTOMER_ID": "12-34",
        }
        with mock.patch.dict(os.environ, env), self.assertRaises(gads.ConfigError) as ctx:
            gads.load_config(self.tmp / "missing.yaml")
        self.assertIn("login_customer_id in the environment", str(ctx.exception))


class QueryCacheTests(CredentialBase):
    def run_query(self, cfg: dict[str, str], query: str, login: str | None = None) -> list[dict[str, Any]]:
        self.calls += 1
        number = self.calls
        with mock.patch.object(gads, "api_call", return_value=[{"results": [{"call": number}]}]):
            return gads.search_stream(cfg, "v26", CID, query, login_customer_id=login, cache_ttl=3600)

    def setUp(self) -> None:
        super().setUp()
        self.calls = 0

    def test_variations_get_their_own_cache_entries_and_never_cross(self) -> None:
        base = self.run_query(CFG_A, "SELECT 1")
        other_credential = self.run_query(CFG_B, "SELECT 1")
        other_login = self.run_query(CFG_A, "SELECT 1", login="0000000000")
        spaced = self.run_query(CFG_A, "SELECT 'a  b'")
        single = self.run_query(CFG_A, "SELECT 'a b'")
        self.assertEqual([r[0]["call"] for r in (base, other_credential, other_login, spaced, single)], [1, 2, 3, 4, 5])
        self.assertEqual(len(list(gads.QUERY_CACHE_DIR.glob("*.json"))), 5)
        self.assertEqual(self.run_query(CFG_A, "SELECT 1")[0]["call"], 1)
        self.assertEqual(self.run_query(CFG_B, "SELECT 1")[0]["call"], 2)
        self.assertEqual(self.run_query(CFG_A, "SELECT 1", login="0000000000")[0]["call"], 3)

    def test_login_from_config_counts_as_the_effective_login(self) -> None:
        explicit = self.run_query(CFG_A, "SELECT 1", login="0000000000")
        from_config = self.run_query({**CFG_A, "login_customer_id": "0000000000"}, "SELECT 1")
        self.assertEqual(explicit, from_config)
        self.assertEqual(len(list(gads.QUERY_CACHE_DIR.glob("*.json"))), 1)

    def test_cache_file_name_is_a_digest_with_no_credential_text(self) -> None:
        self.run_query(CFG_A, "SELECT 1")
        (entry,) = gads.QUERY_CACHE_DIR.glob("*.json")
        self.assertRegex(entry.name, r"^[0-9a-f]{64}\.json$")

    def test_missing_credentials_raise_before_the_cache(self) -> None:
        with self.assertRaises(gads.ConfigError):
            gads.search_stream({}, "v26", CID, "SELECT 1", cache_ttl=3600)


class PrivateFileTests(CredentialBase):
    @contextlib.contextmanager
    def open_umask(self) -> Any:
        previous = os.umask(0)
        try:
            yield
        finally:
            os.umask(previous)

    def test_token_cache_is_private_from_creation(self) -> None:
        with self.open_umask():
            self.mint(CFG_A)
        self.assertEqual(stat.S_IMODE(os.stat(gads.TOKEN_CACHE).st_mode), 0o600)

    def test_new_cache_directory_is_0700(self) -> None:
        with self.open_umask():
            self.mint(CFG_A)
        self.assertEqual(stat.S_IMODE(os.stat(gads.TOKEN_CACHE.parent).st_mode), 0o700)

    def test_existing_parent_keeps_its_mode(self) -> None:
        gads.TOKEN_CACHE.parent.mkdir(parents=True)
        gads.TOKEN_CACHE.parent.chmod(0o755)
        with self.open_umask():
            self.mint(CFG_A)
        self.assertEqual(stat.S_IMODE(os.stat(gads.TOKEN_CACHE.parent).st_mode), 0o755)

    def test_wrappers_delegate_to_the_shared_helpers(self) -> None:
        target = self.tmp / "wrapped" / "data.json"
        gads._write_private_json(target, {"a": 1})
        self.assertEqual(json.loads(target.read_text(encoding="utf-8")), {"a": 1})
        self.assertEqual(stat.S_IMODE(os.stat(target).st_mode), 0o600)


class ConfigWriteTests(CredentialBase):
    def make_repo(self, name: str) -> Path:
        repo = self.tmp / name
        (repo / ".git").mkdir(parents=True)
        return repo

    def test_symlink_inside_a_git_tree_is_blocked(self) -> None:
        repo = self.make_repo("repo")
        real = self.tmp / "outside" / "real.yaml"
        real.parent.mkdir()
        link = repo / "config.yaml"
        link.symlink_to(real)
        with self.assertRaises(gads.ConfigError) as ctx:
            gads.write_config_values(link, {"refresh_token": "abc"})
        self.assertIn("SECURITY BLOCK", str(ctx.exception))
        self.assertFalse(real.exists())

    def test_symlink_pointing_into_a_git_tree_is_blocked(self) -> None:
        repo = self.make_repo("repo2")
        target = repo / "real.yaml"
        link = self.tmp / "links" / "config.yaml"
        link.parent.mkdir()
        link.symlink_to(target)
        with self.assertRaises(gads.ConfigError) as ctx:
            gads.write_config_values(link, {"refresh_token": "abc"})
        self.assertIn("SECURITY BLOCK", str(ctx.exception))
        self.assertFalse(target.exists())

    def test_plain_path_inside_a_git_tree_is_blocked(self) -> None:
        repo = self.make_repo("repo3")
        with self.assertRaises(gads.ConfigError) as ctx:
            gads.write_config_values(repo / "sub" / "config.yaml", {"refresh_token": "abc"})
        self.assertIn("SECURITY BLOCK", str(ctx.exception))

    def test_safe_symlink_writes_the_target_and_keeps_the_link(self) -> None:
        target = self.tmp / "real" / "config.yaml"
        link = self.tmp / "links" / "config.yaml"
        link.parent.mkdir()
        target.parent.mkdir()
        target.write_text("client_id: keep\n", encoding="utf-8")
        target.chmod(0o644)
        link.symlink_to(target)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            gads.write_config_values(link, {"refresh_token": "abc-value"})
        self.assertTrue(link.is_symlink())
        text = target.read_text(encoding="utf-8")
        self.assertIn("refresh_token: abc-value", text)
        self.assertIn("client_id: keep", text)
        self.assertEqual(stat.S_IMODE(os.stat(target).st_mode), 0o600)
        self.assertNotIn("abc-value", out.getvalue())


class AuditHelperTests(CredentialBase):
    def setUp(self) -> None:
        super().setUp()
        gads.AUDIT_LOG_OVERRIDE = None
        self.addCleanup(setattr, gads, "AUDIT_LOG_OVERRIDE", None)

    def test_audit_log_location_precedence(self) -> None:
        self.assertEqual(gads.audit_log_path(), self.tmp / "state" / "google-ads-skill" / "audit.jsonl")
        with mock.patch.dict(os.environ, {"GOOGLE_ADS_AUDIT_LOG": str(self.tmp / "env.jsonl")}):
            self.assertEqual(gads.audit_log_path(), self.tmp / "env.jsonl")
            gads.AUDIT_LOG_OVERRIDE = str(self.tmp / "flag.jsonl")
            self.assertEqual(gads.audit_log_path(), self.tmp / "flag.jsonl")
        gads.AUDIT_LOG_OVERRIDE = None
        with mock.patch.dict(os.environ, {"GOOGLE_ADS_AUDIT_LOG": "   "}):
            self.assertEqual(gads.audit_log_path(), self.tmp / "state" / "google-ads-skill" / "audit.jsonl")

    def test_required_append_to_an_unwritable_path_raises(self) -> None:
        blocker = self.tmp / "blocker"
        blocker.write_text("file", encoding="utf-8")
        gads.AUDIT_LOG_OVERRIDE = str(blocker / "audit.jsonl")
        with self.assertRaises(gads.AuditUnavailable):
            gads.append_audit(gads.build_audit_record("mutate", CID, outcome="validated"), required=True)

    def test_optional_append_to_an_unwritable_path_returns_false_and_prints(self) -> None:
        blocker = self.tmp / "blocker"
        blocker.write_text("file", encoding="utf-8")
        gads.AUDIT_LOG_OVERRIDE = str(blocker / "audit.jsonl")
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            result = gads.append_audit(gads.build_audit_record("mutate", CID, outcome="validated"))
        self.assertIs(result, False)
        self.assertIn("could not write the audit log", stderr.getvalue())

    def test_new_log_is_0600_at_creation(self) -> None:
        log = self.tmp / "logs" / "audit.jsonl"
        gads.AUDIT_LOG_OVERRIDE = str(log)
        previous = os.umask(0)
        try:
            self.assertIs(gads.append_audit(gads.build_audit_record("mutate", CID, outcome="validated")), True)
        finally:
            os.umask(previous)
        self.assertEqual(stat.S_IMODE(os.stat(log).st_mode), 0o600)

    def test_existing_world_readable_log_becomes_0600(self) -> None:
        log = self.tmp / "audit.jsonl"
        log.write_text("", encoding="utf-8")
        log.chmod(0o644)
        gads.AUDIT_LOG_OVERRIDE = str(log)
        with contextlib.redirect_stderr(io.StringIO()):
            gads.append_audit(gads.build_audit_record("mutate", CID, outcome="validated"))
        self.assertEqual(stat.S_IMODE(os.stat(log).st_mode), 0o600)

    def test_unknown_outcome_raises(self) -> None:
        for outcome in ("ok", "applied_with_partial_failure", "nonsense"):
            with self.subTest(outcome=outcome), self.assertRaises(ValueError):
                gads.build_audit_record("mutate", CID, outcome=outcome)

    def test_default_outcome_is_error_and_every_vocabulary_name_is_accepted(self) -> None:
        self.assertEqual(gads.build_audit_record("mutate", CID)["outcome"], "error")
        for outcome in gads.write_guard.AUDIT_OUTCOMES:
            self.assertEqual(gads.build_audit_record("mutate", CID, outcome=outcome)["outcome"], outcome)

    def test_records_carry_sent_and_result_counts(self) -> None:
        self.assertEqual(gads.AUDIT_FIELDS[-2:], ("sent", "result_counts"))
        counts = {"submitted": 3, "succeeded": 2, "failed": 1}
        record = gads.build_audit_record(
            "mutate", CID, validate_only=None, outcome="partial_failure", sent=True, result_counts=counts
        )
        self.assertIs(record["sent"], True)
        self.assertEqual(record["result_counts"], counts)
        self.assertIsNone(record["validate_only"])
        plain = gads.build_audit_record("mutate", CID, outcome="validated")
        self.assertIs(plain["sent"], False)
        self.assertIsNone(plain["result_counts"])
        log = self.tmp / "audit.jsonl"
        gads.AUDIT_LOG_OVERRIDE = str(log)
        gads.append_audit(record)
        stored = json.loads(log.read_text(encoding="utf-8"))
        self.assertEqual(set(stored), set(gads.AUDIT_FIELDS))
        self.assertEqual(stored["result_counts"], counts)

    def test_malformed_result_counts_raise(self) -> None:
        with self.assertRaises(ValueError):
            gads.build_audit_record("mutate", CID, outcome="applied", result_counts={"submitted": 1})


SENTINEL_ID = "sentinel-client-id-0000000000"
SENTINEL_SECRET = "sentinel-client-secret-0000000000"
SENTINEL_REFRESH = "sentinel-refresh-token-0000000000"
SCOPE_NOTE_FRAGMENTS = (
    gads.ADWORDS_SCOPE,
    gads.DATA_MANAGER_SCOPE,
    gads.GSC_SCOPE,
    gads.GA4_SCOPE,
)


class ConfigFixtureBase(CredentialBase):
    def setUp(self) -> None:
        super().setUp()
        patcher = mock.patch.object(gads, "CACHE_DIR", self.cache)
        patcher.start()
        self.addCleanup(patcher.stop)
        gads.AUDIT_LOG_OVERRIDE = None
        self.addCleanup(setattr, gads, "AUDIT_LOG_OVERRIDE", None)
        self.config = self.tmp / "home" / ".google-ads.yaml"

    def write_config(self, text: str | None = None, mode: int = 0o600) -> Path:
        self.config.parent.mkdir(parents=True, exist_ok=True)
        body = (
            text
            if text is not None
            else f"client_id: {SENTINEL_ID}\nclient_secret: {SENTINEL_SECRET}\nrefresh_token: {SENTINEL_REFRESH}\n"
        )
        self.config.write_text(body, encoding="utf-8")
        self.config.chmod(mode)
        return self.config

    def write_adc(self) -> None:
        gads.ADC_PATH.write_text(
            json.dumps({"client_id": SENTINEL_ID, "client_secret": SENTINEL_SECRET, "refresh_token": SENTINEL_REFRESH}),
            encoding="utf-8",
        )

    def run_main(self, *argv: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = gads.main(["--config", str(self.config), *argv])
        return code, out.getvalue(), err.getvalue()

    def tree(self) -> dict[str, bytes | None]:
        return {
            str(p.relative_to(self.tmp)): (p.read_bytes() if p.is_file() else None) for p in sorted(self.tmp.rglob("*"))
        }

    def make_private_dir(self, path: Path, mode: int = 0o700) -> None:
        path.mkdir(parents=True, exist_ok=True)
        path.chmod(mode)


class SetupChecklistTests(ConfigFixtureBase):
    ORDER = [
        "config_location",
        "config_mode",
        "oauth_config",
        "token_cache",
        "apis_and_scopes",
        "locale_phone_country_code",
        "locale_default_geo",
        "locale_default_language",
        "state_dir",
        "approvals_dir",
        "cache_dir",
        "spend_policy",
    ]

    def setup_report(self) -> dict[str, Any]:
        code, out, _err = self.run_main("setup")
        self.assertEqual(code, 0)
        return json.loads(out)

    def by_id(self) -> dict[str, dict[str, str]]:
        return {c["id"]: c for c in self.setup_report()["checks"]}

    def test_checks_come_in_contract_order_with_the_contract_shape(self) -> None:
        self.write_config()
        report = self.setup_report()
        self.assertEqual(report["schema_version"], 1)
        self.assertEqual([c["id"] for c in report["checks"]], self.ORDER)
        for check in report["checks"]:
            self.assertEqual(set(check), {"id", "state", "detail", "remediation"})
            self.assertIn(check["state"], {"pass", "action_required", "unknown", "not_applicable"})

    def test_non_interactive_output_is_byte_identical(self) -> None:
        self.write_config()
        plain = self.run_main("setup")
        flagged = self.run_main("setup", "--non-interactive")
        self.assertEqual(plain, flagged)
        self.assertEqual(plain[0], 0)

    def test_offline_read_only_and_secret_free(self) -> None:
        self.write_config()
        before = self.tree()

        def boom(*_a: Any, **_k: Any) -> Any:
            raise AssertionError("setup must not do this")

        with (
            mock.patch.object(gads.urllib.request, "urlopen", boom),
            mock.patch("subprocess.run", boom),
            mock.patch("subprocess.Popen", boom),
            mock.patch("webbrowser.open", boom),
            mock.patch.object(sys.stdin, "read", boom),
        ):
            code, out, err = self.run_main("setup")
            code_flag, out_flag, err_flag = self.run_main("setup", "--non-interactive")
        self.assertEqual((code, code_flag), (0, 0))
        self.assertEqual(self.tree(), before)
        for text in (out, err, out_flag, err_flag):
            for secret in (SENTINEL_ID, SENTINEL_SECRET, SENTINEL_REFRESH):
                self.assertNotIn(secret, text)

    def test_nothing_is_created_without_any_config(self) -> None:
        before = self.tree()
        self.setup_report()
        self.assertEqual(self.tree(), before)

    def test_config_location_states(self) -> None:
        checks = self.by_id()
        self.assertEqual(checks["config_location"]["state"], "action_required")
        self.assertEqual(
            checks["config_location"]["remediation"],
            "python3 gads.py auth --client-secret-file <downloaded client_secret JSON>",
        )
        self.assertIn(str(self.config), checks["config_location"]["detail"])
        env = {name: "x" for name in gads.OAUTH_ENV_NAMES}
        with mock.patch.dict(os.environ, env):
            self.assertEqual(self.by_id()["config_location"]["state"], "not_applicable")
        self.write_config()
        self.assertEqual(self.by_id()["config_location"]["state"], "pass")

    def test_config_inside_a_git_work_tree_is_action_required(self) -> None:
        repo = self.tmp / "repo"
        (repo / ".git").mkdir(parents=True)
        self.config = repo / ".google-ads.yaml"
        self.write_config()
        entry = self.by_id()["config_location"]
        self.assertEqual(entry["state"], "action_required")
        self.assertEqual(
            entry["remediation"],
            "Move the file outside every Git repository, for example to ~/.google-ads.yaml, and chmod 600 it.",
        )

    def test_config_mode_states(self) -> None:
        self.assertEqual(self.by_id()["config_mode"]["state"], "not_applicable")
        self.write_config(mode=0o644)
        entry = self.by_id()["config_mode"]
        self.assertEqual((entry["state"], entry["remediation"]), ("action_required", f"chmod 600 {self.config}"))
        self.config.chmod(0o600)
        self.assertEqual(self.by_id()["config_mode"]["state"], "pass")

    def test_config_mode_is_not_checked_on_windows(self) -> None:
        self.write_config(mode=0o644)
        with mock.patch.object(gads.os, "name", "nt"):
            entry = gads._setup_config_mode(self.config)
        self.assertEqual(entry["state"], "not_applicable")

    def test_oauth_complete_from_the_config_file_and_the_environment(self) -> None:
        self.write_config()
        self.assertEqual(self.by_id()["oauth_config"]["detail"], "complete, from the config file")
        self.config.unlink()
        env = {
            "GOOGLE_ADS_CLIENT_ID": SENTINEL_ID,
            "GOOGLE_ADS_CLIENT_SECRET": SENTINEL_SECRET,
            "GOOGLE_ADS_REFRESH_TOKEN": SENTINEL_REFRESH,
        }
        with mock.patch.dict(os.environ, env):
            entry = self.by_id()["oauth_config"]
        self.assertEqual((entry["state"], entry["detail"]), ("pass", "complete, from the environment"))

    def test_partial_oauth_names_keys_only_and_fails_the_result(self) -> None:
        self.write_config(f"client_id: {SENTINEL_ID}\nclient_secret: {SENTINEL_SECRET}\n")
        report = self.setup_report()
        entry = {c["id"]: c for c in report["checks"]}["oauth_config"]
        self.assertEqual(entry["state"], "action_required")
        self.assertIn("refresh_token", entry["detail"])
        self.assertIn("client_id", entry["detail"])
        self.assertNotIn(SENTINEL_ID, json.dumps(report))
        self.assertEqual(report["result"], "action_required")

    def test_oauth_from_adc_and_with_nothing(self) -> None:
        self.write_config("login_customer_id: 0000000000\n")
        self.assertEqual(self.by_id()["oauth_config"]["state"], "action_required")
        self.write_adc()
        entry = self.by_id()["oauth_config"]
        self.assertEqual((entry["state"], entry["detail"]), ("pass", "application-default credentials (gcloud)"))

    def test_unreadable_config_names_the_path_not_the_content(self) -> None:
        self.config.mkdir(parents=True)
        entry = self.by_id()["oauth_config"]
        self.assertEqual(entry["state"], "action_required")
        self.assertIn(str(self.config), entry["detail"])

    def test_token_cache_states(self) -> None:
        self.assertEqual(self.by_id()["token_cache"]["state"], "not_applicable")
        self.write_config()
        creds = {"client_id": SENTINEL_ID, "refresh_token": SENTINEL_REFRESH}
        entry = self.by_id()["token_cache"]
        self.assertEqual(entry["state"], "unknown")
        self.assertEqual(entry["remediation"], "None needed.")
        self.assertEqual(
            entry["detail"], "No matching cached access token; the next command mints one, which needs the network."
        )
        self.write_token_cache(
            {"fingerprint": gads._fingerprint(creds), "access_token": "cached", "expires_at": time.time() + 3000}
        )
        entry = self.by_id()["token_cache"]
        self.assertEqual((entry["state"], entry["detail"]), ("pass", "a matching access token is cached"))
        self.write_token_cache(
            {"fingerprint": gads._fingerprint(creds), "access_token": "cached", "expires_at": time.time() + 30}
        )
        self.assertEqual(self.by_id()["token_cache"]["state"], "unknown")
        self.write_token_cache({"fingerprint": "other", "access_token": "cached", "expires_at": time.time() + 3000})
        self.assertEqual(self.by_id()["token_cache"]["state"], "unknown")

    def test_apis_and_scopes_is_always_unknown_and_names_every_scope(self) -> None:
        entry = self.by_id()["apis_and_scopes"]
        self.assertEqual(entry["state"], "unknown")
        for scope in SCOPE_NOTE_FRAGMENTS:
            self.assertIn(scope, entry["detail"])
        self.assertTrue(entry["detail"].startswith("gads.py needs the Google Ads API and the scope "))
        self.assertTrue(entry["remediation"].startswith("Enable those APIs in your Google Cloud project"))

    def test_locale_states(self) -> None:
        checks = self.by_id()
        for name in ("phone_country_code", "default_geo", "default_language"):
            entry = checks[f"locale_{name}"]
            self.assertEqual((entry["state"], entry["detail"]), ("not_applicable", "not set"))
        self.assertTrue(checks["locale_default_geo"]["remediation"].startswith("Needed by keyword-planner. Pass --geo"))
        self.write_config("default_geo: 2276\nphone_country_code: +44\n")
        with mock.patch.dict(os.environ, {"GOOGLE_ADS_DEFAULT_LANGUAGE": "1001"}):
            checks = self.by_id()
        self.assertEqual(checks["locale_default_geo"]["detail"], "2276 (from the config file)")
        self.assertEqual(checks["locale_phone_country_code"]["detail"], "44 (from the config file)")
        self.assertEqual(checks["locale_default_language"]["detail"], "1001 (from the environment)")
        with mock.patch.dict(os.environ, {"GOOGLE_ADS_DEFAULT_GEO": "not-a-geo"}):
            entry = self.by_id()["locale_default_geo"]
        self.assertEqual(entry["state"], "action_required")
        self.assertIn("geoTargetConstant", entry["detail"])

    def test_directory_states(self) -> None:
        for check_id in ("state_dir", "approvals_dir", "cache_dir"):
            entry = self.by_id()[check_id]
            self.assertEqual(
                (entry["state"], entry["detail"]),
                ("not_applicable", "does not exist yet; created with mode 0700 on first use"),
            )
        state = self.tmp / "state" / "google-ads-skill"
        self.make_private_dir(state.parent)
        self.make_private_dir(state)
        self.make_private_dir(self.cache)
        self.make_private_dir(state / "approvals", 0o755)
        checks = self.by_id()
        self.assertEqual(checks["state_dir"]["state"], "pass")
        self.assertEqual(checks["cache_dir"]["state"], "pass")
        self.assertEqual(checks["approvals_dir"]["state"], "action_required")
        self.assertEqual(checks["approvals_dir"]["remediation"], f"chmod 700 {state / 'approvals'}")

    def test_directory_of_another_owner_and_windows(self) -> None:
        self.make_private_dir(self.cache)
        with mock.patch.object(gads, "_path_privacy", lambda _p: (True, False)):
            entry = self.by_id()["cache_dir"]
        self.assertEqual(entry["state"], "action_required")
        self.assertEqual(
            entry["remediation"],
            "The directory belongs to another user; remove it or point XDG_STATE_HOME / XDG_CACHE_HOME elsewhere.",
        )
        with mock.patch.object(gads.os, "name", "nt"):
            self.assertEqual(gads._setup_dir("cache_dir", self.cache)["state"], "not_applicable")

    def test_spend_policy_is_not_applicable(self) -> None:
        entry = self.by_id()["spend_policy"]
        self.assertEqual(entry["state"], "not_applicable")
        self.assertEqual(entry["remediation"], "None in this release.")
        self.assertTrue(entry["detail"].startswith("Spend-policy enforcement does not exist in this release"))

    def test_result_aggregation(self) -> None:
        self.write_config()
        report = self.setup_report()
        self.assertIn("unknown", {c["state"] for c in report["checks"]})
        self.assertEqual(report["result"], "ready")
        self.config.chmod(0o644)
        self.assertEqual(self.setup_report()["result"], "action_required")


class DoctorOfflineTests(ConfigFixtureBase):
    def offline(self) -> dict[str, Any]:
        def boom(*_a: Any, **_k: Any) -> Any:
            raise AssertionError("offline doctor must not use the network")

        with mock.patch.object(gads.urllib.request, "urlopen", boom), mock.patch.object(gads, "api_call", boom):
            code, out, _err = self.run_main("doctor", "--offline")
        self.assertEqual(code, 0)
        return json.loads(out)

    def online(self) -> dict[str, Any]:
        accessible = {"resourceNames": ["customers/1234567890"]}
        with (
            mock.patch.object(gads, "api_call", lambda *_a, **_k: accessible),
            mock.patch.object(gads, "detect_version", lambda *_a, **_k: "v26"),
        ):
            code, out, _err = self.run_main("doctor")
        self.assertEqual(code, 0)
        return json.loads(out)

    def test_offline_report_shape(self) -> None:
        self.write_config("client_id: a\nclient_secret: b\nrefresh_token: c\napi_version: v25\n")
        report = self.offline()
        self.assertEqual(report["mode"], "offline")
        self.assertEqual(report["api_version"], "v25")
        self.assertIs(report["api_version_checked"], False)
        self.assertFalse([k for k in report if k.startswith("accessible_customers")])
        self.assertEqual(report["security_warnings"], [])
        self.assertEqual(report["status"], "HEALTHY")
        self.assertEqual(report["notes"], [gads.ADS_ONLY_NOTE])

    def test_offline_api_version_defaults_to_the_pinned_version(self) -> None:
        self.write_config()
        self.assertEqual(self.offline()["api_version"], gads.DEFAULT_API_VERSION)

    def test_online_report_keeps_its_keys_and_adds_the_new_ones(self) -> None:
        self.write_config("client_id: a\nclient_secret: b\nrefresh_token: c\ndeveloper_token: ignored\n")
        report = self.online()
        self.assertEqual(report["mode"], "online")
        self.assertEqual(report["accessible_customers_count"], 1)
        self.assertEqual(report["accessible_customers"], ["customers/1234567890"])
        self.assertEqual(report["api_version"], "v26")
        self.assertEqual(report["security_warnings"], [])
        self.assertEqual(len(report["notes"]), 2)
        self.assertIn("developer_token", report["notes"][0])
        self.assertEqual(report["notes"][-1], gads.ADS_ONLY_NOTE)
        self.assertNotIn("access tier", json.dumps(report).lower())

    def test_loose_config_warns_in_both_modes(self) -> None:
        self.write_config(mode=0o644)
        expected = f"{self.config} can be read by other users. Run chmod 600 {self.config}."
        for report in (self.offline(), self.online()):
            self.assertIn(expected, report["security_warnings"])
            self.assertEqual(report["status"], "PERMISSION_WARNING")

    def test_adc_warns(self) -> None:
        self.write_config("login_customer_id: 0000000000\n")
        self.write_adc()
        report = self.offline()
        self.assertEqual(report["oauth_source"], "gcloud_adc")
        self.assertIn(
            "Credentials come from application-default credentials, which may belong to another Google account. "
            "Prefer python3 gads.py auth.",
            report["security_warnings"],
        )

    def test_environment_values_ignored_beside_a_config_file(self) -> None:
        self.write_config()
        with mock.patch.dict(os.environ, {"GOOGLE_ADS_REFRESH_TOKEN": SENTINEL_REFRESH}):
            report = self.offline()
        self.assertIn(
            f"GOOGLE_ADS_REFRESH_TOKEN are set in the environment but ignored, because a config file exists at "
            f"{self.config}.",
            report["security_warnings"],
        )
        self.assertNotIn(SENTINEL_REFRESH, json.dumps(report))

    def test_loose_state_directory_warns(self) -> None:
        self.write_config()
        state = self.tmp / "state" / "google-ads-skill"
        self.make_private_dir(state.parent)
        self.make_private_dir(state, 0o755)
        self.assertIn(f"{state} is not private to you. Run chmod 700 {state}.", self.offline()["security_warnings"])

    def test_loose_audit_log_and_ledger_warn(self) -> None:
        self.write_config()
        state = self.tmp / "state" / "google-ads-skill"
        self.make_private_dir(state.parent)
        self.make_private_dir(state)
        for name in ("audit.jsonl", "conversions-ledger.jsonl"):
            (state / name).write_text("", encoding="utf-8")
            (state / name).chmod(0o644)
        warnings = self.offline()["security_warnings"]
        for name in ("audit.jsonl", "conversions-ledger.jsonl"):
            self.assertIn(f"{state / name} can be read by other users; the next write sets it to 0600.", warnings)

    def test_private_files_produce_no_warning(self) -> None:
        self.write_config()
        state = self.tmp / "state" / "google-ads-skill"
        self.make_private_dir(state.parent)
        self.make_private_dir(state)
        (state / "audit.jsonl").write_text("", encoding="utf-8")
        (state / "audit.jsonl").chmod(0o600)
        self.assertEqual(self.offline()["security_warnings"], [])


if __name__ == "__main__":
    unittest.main()
