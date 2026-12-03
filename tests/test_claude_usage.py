from datetime import datetime, timezone
import io
import json
import os
import queue
from pathlib import Path
import subprocess
import tempfile
import time
import unittest
from unittest.mock import patch

import claude_usage
from claude_usage import enable_statusline, read_usage


class ClaudeUsageTests(unittest.TestCase):
    def test_statusline_capture_and_missing_windows(self):
        with tempfile.TemporaryDirectory() as temp:
            data = Path(temp) / 'CodexUsage'
            settings = Path(temp) / '.claude/settings.json'
            self.assertIsNone(read_usage(data))
            enable_statusline(data, settings)
            for limits in ({'five_hour': {'used_percentage': 24, 'resets_at': 1800000000}}, {}):
                subprocess.run(['powershell.exe', '-NoProfile', '-ExecutionPolicy', 'RemoteSigned',
                                '-File', str(data / 'claude-status.ps1')],
                               input=json.dumps({'rate_limits': limits, 'cwd': 'private-path'}),
                               text=True, capture_output=True, check=True,
                               env={**os.environ, 'LOCALAPPDATA': temp})
                self.assertEqual(json.loads((data / 'claude-usage.json').read_text()), limits)
                usage = read_usage(data)
                self.assertIsNone(usage.weekly)
                if limits:
                    self.assertEqual(usage.five_hour.remaining, 76)
                    self.assertEqual(usage.five_hour.resets_at, 1800000000)
                else:
                    self.assertIsNone(usage.five_hour)

    def test_custom_statusline_is_preserved(self):
        with tempfile.TemporaryDirectory() as temp:
            settings = Path(temp) / 'settings.json'
            original = '{"statusLine":{"type":"command","command":"custom"}}'
            settings.write_text(original)
            with self.assertRaises(ValueError):
                enable_statusline(Path(temp), settings)
            self.assertEqual(settings.read_text(), original)


class FakeProcess:
    def __init__(self, lines):
        self.stdin = io.StringIO()
        self.stdout = io.StringIO("".join(json.dumps(line) + "\n" for line in lines))

    def kill(self):
        pass

    def wait(self, timeout=None):
        return 0


SAMPLE = {"session": {}, "subscription_type": "max", "rate_limits_available": True,
          "rate_limits": {"five_hour": {"utilization": 31.5, "resets_at": "2026-12-03T15:00:00Z"},
                          "seven_day": {"utilization": 8, "resets_at": None},
                          "seven_day_opus": None}}


class ClaudeCliTests(unittest.TestCase):
    def test_parse_windows_and_plan(self):
        usage = claude_usage.parse_cli_usage(SAMPLE, now=100)
        self.assertEqual(usage.five_hour.remaining, 68.5)
        self.assertEqual(usage.five_hour.resets_at,
                         datetime(2026, 12, 3, 15, tzinfo=timezone.utc).timestamp())
        self.assertEqual(usage.weekly.remaining, 92)
        self.assertIsNone(usage.weekly.resets_at)
        self.assertIsNone(usage.reset_count)
        self.assertEqual((usage.plan, usage.fetched_at), ("max", 100))

    def test_missing_or_invalid_windows_stay_unknown(self):
        usage = claude_usage.parse_cli_usage({**SAMPLE, "rate_limits": {
            "five_hour": {"utilization": None}, "seven_day": {"utilization": 140}}})
        self.assertIsNone(usage.five_hour)
        self.assertIsNone(usage.weekly)

    def test_not_logged_in(self):
        for response in ({"rate_limits_available": False, "rate_limits": None},
                         {"rate_limits_available": True, "rate_limits": None}):
            with self.assertRaises(claude_usage.NotLoggedIn):
                claude_usage.parse_cli_usage(response)

    def test_query_sends_control_requests_and_reads_usage_reply(self):
        fake = FakeProcess([
            {"type": "control_response", "response": {"subtype": "success", "request_id": "init", "response": {}}},
            {"type": "system", "subtype": "init"},
            {"type": "control_response", "response": {"subtype": "success", "request_id": "usage", "response": SAMPLE}},
        ])
        with patch("claude_usage.subprocess.Popen", return_value=fake) as popen:
            self.assertEqual(claude_usage.query_cli("claude.exe"), SAMPLE)
        args, kwargs = popen.call_args
        self.assertIn("--no-session-persistence", args[0])
        self.assertFalse(any(k.startswith(("CLAUDE_CODE", "ANTHROPIC")) for k in kwargs["env"]))
        sent = [json.loads(line)["request"]["subtype"] for line in fake.stdin.getvalue().splitlines()]
        self.assertEqual(sent, ["initialize", "get_usage"])

    def test_query_error_and_silence(self):
        error = {"type": "control_response", "response": {"subtype": "error", "request_id": "usage", "error": "x"}}
        with patch("claude_usage.subprocess.Popen", return_value=FakeProcess([error])):
            with self.assertRaises(ValueError):
                claude_usage.query_cli("claude.exe")
        with patch("claude_usage.subprocess.Popen", return_value=FakeProcess([])):
            with self.assertRaises(TimeoutError):
                claude_usage.query_cli("claude.exe")

    def test_api_key_variables_are_not_passed(self):
        with patch.dict(os.environ, {"ANTHROPIC_API_KEY": "k", "CLAUDECODE": "1", "CLAUDE_CONFIG_DIR": "c"}):
            env = claude_usage.cli_env()
        self.assertNotIn("ANTHROPIC_API_KEY", env)
        self.assertNotIn("CLAUDECODE", env)
        self.assertEqual(env["CLAUDE_CONFIG_DIR"], "c")


class ReadClaudeTests(unittest.TestCase):
    def make_app(self):
        from app import Application
        app = Application.__new__(Application)
        app.config = {"interval": 30}
        app.messages = queue.Queue()
        app.claude_login_until = 0
        return app

    def test_success_and_login_polling(self):
        app = self.make_app()
        usage = claude_usage.parse_cli_usage(SAMPLE)
        with patch("claude_usage.fetch_usage", return_value=usage):
            self.assertEqual(app.read_claude(), 60)
        self.assertEqual(app.messages.get_nowait(), ("claude", usage))
        app.claude_login_until = time.monotonic() + 60
        with patch("claude_usage.fetch_usage", side_effect=claude_usage.NotLoggedIn), \
                patch("claude_usage.read_usage", return_value=None):
            self.assertEqual(app.read_claude(), 5)
        kind, (state, _) = app.messages.get_nowait()
        self.assertEqual((kind, state), ("claude_error", "login"))

    def test_statusline_fallback(self):
        app = self.make_app()
        saved = claude_usage.Usage(claude_usage.UsageWindow(10, None), None, None, None, "Claude", time.time())
        with patch("claude_usage.fetch_usage", side_effect=OSError), \
                patch("claude_usage.read_usage", return_value=saved):
            app.read_claude()
        self.assertEqual(app.messages.get_nowait(), ("claude", saved))
