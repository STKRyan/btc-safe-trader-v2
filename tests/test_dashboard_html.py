from __future__ import annotations

import re
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HTML = ROOT / 'web' / 'index.html'

class DashboardHtmlTests(unittest.TestCase):
    def test_single_complete_document(self):
        source = HTML.read_text(encoding='utf-8')
        self.assertEqual(len(re.findall(r'</body\s*>', source, re.I)), 1)
        self.assertEqual(len(re.findall(r'</html\s*>', source, re.I)), 1)
        self.assertEqual(len(re.findall(r'<html\b', source, re.I)), 1)
        self.assertTrue(source.rstrip().endswith('</html>'))

    def test_risky_snipe_status_uses_consistent_wording(self):
        source = (ROOT / 'three_brain_intelligence.py').read_text(encoding='utf-8')
        self.assertIn('label = f"SNIPE RISKY — {side}"', source)

    def test_signin_is_presented_before_membership_prompts(self):
        source = HTML.read_text(encoding='utf-8')
        self.assertLess(source.index('id="accountLogin"'), source.index('class="account-plan-prompt"'))

    def test_mobile_signin_button_has_a_real_touch_target(self):
        source = HTML.read_text(encoding='utf-8')
        self.assertIn('.account-modal .account-form button[type="submit"]', source)
        self.assertIn('pointer-events:auto!important;touch-action:manipulation', source)

    def test_every_inline_script_parses_and_controls_exist(self):
        source = HTML.read_text(encoding='utf-8')
        scripts = re.findall(r'<script\b[^>]*>([\s\S]*?)</script\s*>', source, re.I)
        self.assertGreaterEqual(len(scripts), 3, 'Dashboard must retain its core scripts while allowing feature modules')
        ids = set(re.findall(r"\bid=[\"']([^\"']+)[\"']", source, re.I))
        bound = re.findall(r"el\([\"']([^\"']+)[\"']\)\.addEventListener", scripts[0])
        self.assertEqual(sorted(set(bound) - ids), [])
        self.assertIn('Player Prop</option>', source)
        self.assertIn("'player_props'", scripts[0])
        for index, script in enumerate(scripts, start=1):
            with tempfile.NamedTemporaryFile('w', suffix=f'-{index}.js', encoding='utf-8') as handle:
                handle.write(script)
                handle.flush()
                result = subprocess.run(['node', '--check', handle.name], text=True, capture_output=True, check=False)
            self.assertEqual(result.returncode, 0, f'Inline script {index} failed syntax check: {result.stderr}')

if __name__ == '__main__':
    unittest.main()
