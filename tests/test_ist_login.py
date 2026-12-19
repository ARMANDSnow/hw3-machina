"""Offline checks for IST terminal login. All configuration and sessions are synthetic."""
from contextlib import redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import ProxyHandler

from ist import login


ROOT = Path(__file__).resolve().parents[1]
GATEWAY = "https://ist.example.test/backend/api/v1"


class LoginTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.folder = self.root / "local-only"
        self.session = self.folder / "ist-session.json"
        self.settings = self.folder / "ist.json"
        config = patch.multiple(login, HOME=self.folder, SESSION=self.session, SETTINGS=self.settings)
        config.start()
        self.addCleanup(config.stop)
        # No code path in this suite may issue an actual network request.
        transport = patch.object(login, "build_opener")
        self.opener = transport.start()
        self.addCleanup(transport.stop)
        self.open = self.opener.return_value.open
        self.username = "课程测试用户"
        self.password = "dummy-password-not-real"
        self.success = {"user_id": "student-example", "access_token": "dummy-access",
                        "refresh_token": "dummy-refresh", "password": self.password,
                        "profile": {"private": "dummy-unused"}}
        self.respond(self.success)

    def respond(self, info):
        response = self.open.return_value.__enter__.return_value
        response.read.return_value = json.dumps(info).encode()

    def configure(self, gateway=GATEWAY):
        self.folder.mkdir(mode=0o700, exist_ok=True)
        self.settings.write_text(json.dumps({"gateway": gateway}), encoding="utf-8")
        self.settings.chmod(0o600)

    def cli(self, *, tty=True, username=None, password=None):
        output = io.StringIO()
        with patch.object(sys, "stdin") as stdin, \
                patch("builtins.input", return_value=self.username if username is None else username), \
                patch.object(login, "getpass", return_value=self.password if password is None else password), \
                redirect_stdout(output), redirect_stderr(output):
            stdin.isatty.return_value = tty
            code = login.main()
        text = output.getvalue()
        for item in (self.username, self.password, "dummy-access", "dummy-refresh", "dummy-unused"):
            self.assertNotIn(item, text)
        return code, text

    def test_mocked_login_posts_only_to_configured_ist_and_persists_minimal_session(self):
        self.configure(GATEWAY + "/")
        code, output = self.cli()
        self.assertEqual(code, 0)
        self.assertIn(GATEWAY + "/auth/login", output)
        self.open.assert_called_once()
        request = self.open.call_args.args[0]
        self.assertEqual(request.full_url, GATEWAY + "/auth/login")
        self.assertEqual(request.get_method(), "POST")
        self.assertEqual(json.loads(request.data), {"username": self.username, "password": self.password})
        self.assertIn("application/json", request.get_header("Content-type"))
        self.assertNotIn(self.password, repr(request.header_items()) + request.full_url)
        self.assertEqual([handler.proxies for handler in self.opener.call_args.args
                          if isinstance(handler, ProxyHandler)], [{}])
        self.assertIsNone(login._NoRedirect().redirect_request(request, None, 302, "", {},
                                                                "https://other.example.test/"))
        self.assertEqual(login.session_info(GATEWAY),
                         {"gateway": GATEWAY, "user_id": "student-example",
                          "access_token": "dummy-access", "refresh_token": "dummy-refresh"})
        self.assertEqual(stat.S_IMODE(self.session.stat().st_mode), 0o600)
        self.assertEqual(set(self.folder.iterdir()), {self.session, self.settings})

    def test_session_permissions_replacement_and_gateway_binding(self):
        login.save_session(GATEWAY, self.success)
        self.assertEqual(stat.S_IMODE(self.folder.stat().st_mode), 0o700)
        self.session.chmod(0o640)
        with self.assertRaises((OSError, ValueError)):
            login.session_info(GATEWAY)
        login.save_session(GATEWAY, {"user_id": "new", "access_token": "example-next"})
        self.assertEqual(login.session_info(GATEWAY),
                         {"gateway": GATEWAY, "user_id": "new", "access_token": "example-next"})
        with self.assertRaises((OSError, ValueError)):
            login.session_info("https://other.example.test/backend/api/v1")
        target = self.folder / "fake-session"
        self.session.rename(target)
        self.session.symlink_to(target)
        with self.assertRaises((OSError, ValueError)):
            login.session_info(GATEWAY)

    def test_nested_user_is_normalized_and_contradictory_account_ids_are_rejected(self):
        self.configure()
        nested = dict(self.success)
        nested["user"] = {"id": nested.pop("user_id"), "profile": "dummy-unused"}
        self.respond({"data": nested})
        self.assertEqual(self.cli()[0], 0)
        previous = self.session.read_bytes()
        self.assertEqual(login.session_info(GATEWAY)["user_id"], self.success["user_id"])
        self.assertNotIn(b"dummy-unused", previous)
        self.respond(dict(nested, user_id="different"))
        code, msg = self.cli()
        self.assertEqual(code, 1)
        self.assertIn("未保存会话", msg)
        self.assertEqual(previous, self.session.read_bytes())

    def test_cancel_and_missing_or_invalid_destination_never_send_credentials(self):
        self.assertEqual(self.cli()[0], 1)
        self.configure()
        for kwargs in ({"tty": False}, {"username": "  "}, {"password": ""}):
            with self.subTest(kwargs=kwargs):
                self.assertEqual(self.cli(**kwargs)[0], 1)
        for bad in ("file:///tmp/backend/api/v1", "https://user:pass@ist.example.test/backend/api/v1",
                    GATEWAY + "?extra=1", GATEWAY + "#different", GATEWAY + "/arbitrary",
                    "https:///backend/api/v1"):
            with self.subTest(url=bad):
                self.configure(bad)
                self.assertEqual(self.cli()[0], 1)
        self.open.assert_not_called()
        self.assertFalse(self.session.exists())

    def test_refused_login_does_not_print_remote_errors_or_replace_existing_session(self):
        self.configure()
        login.save_session(GATEWAY, self.success)
        old = self.session.read_bytes()
        self.open.side_effect = HTTPError(GATEWAY + "/auth/login", 401, self.password, {},
                                         io.BytesIO(b"dummy-unused"))
        code, text = self.cli()
        self.assertEqual(code, 1)
        self.assertIn("401", text)
        self.assertEqual(self.session.read_bytes(), old)
        self.open.side_effect = None
        for bad in ({"user_id": "student"}, {"user_id": "student", "access_token": "   "},
                    {"access_token": "dummy-access", "password": self.password}):
            self.respond(bad)
            self.assertEqual(self.cli()[0], 1)
            self.assertEqual(self.session.read_bytes(), old)

    @unittest.skipUnless(sys.platform == "darwin" and Path("/usr/bin/python3").is_file(),
                         "The Finder command file is specific to macOS.")
    def test_mac_launcher_resolves_its_directory_and_fails_closed_without_a_tty(self):
        launcher = ROOT / "登录智铣.command"
        self.assertTrue(os.access(launcher, os.X_OK))
        result = subprocess.run([str(launcher)], cwd=self.root, stdin=subprocess.DEVNULL,
                                capture_output=True, text=True, timeout=10,
                                env={"HOME": str(self.root), "ZDOTDIR": str(self.root),
                                     "PATH": "/usr/bin:/bin", "LC_CTYPE": "UTF-8"})
        self.assertEqual(result.returncode, 1)
        self.assertIn("交互式终端", result.stdout)
        self.assertEqual(result.stderr, "")
        self.assertFalse((self.root / ".config").exists())
