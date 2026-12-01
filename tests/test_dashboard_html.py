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
        self.assertEqual(len(re.findall(r'</body\\s*>', source, re.I)), 1)
        self.assertEqual(len(re.findall(r'</html\\s*>', source, re.I)), 1)
        self.assertEqual(len(re.findall(r'<html\\b', source, re.I)), 1)

    def test_every_inline_script_parses(self):
        source = HTML.read_text(encoding='utf-8')
        scripts = re.findall(r'<script\\b[^>]*>([\\s\\S]*?)</script\\s*>', source, re.I)
        self.assertGreaterEqual(len(scripts), 1)
        for index, script in enumerate(scripts, start=1):
            with tempfile.NamedTemporaryFile('w', suffix=f'-{index}.js', encoding='utf-8') as handle:
                handle.write(script)
                handle.flush()
                result = subprocess.run(['node', '--check', handle.name], text=True, capture_output=True, check=False)
            self.assertEqual(result.returncode, 0, f'Inline script {index} failed syntax check: {result.stderr}')

if __name__ == '__main__':
    unittest.main()