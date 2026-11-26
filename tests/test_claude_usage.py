import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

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
