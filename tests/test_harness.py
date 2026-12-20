import json
from pathlib import Path
import subprocess
import tempfile
import unittest
import zipfile

from test_package import build

ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / 'plugins' / 'xyquant'


class HarnessPackageTests(unittest.TestCase):
    def test_repository_and_portable_packages_resolve_the_same_bundle(self):
        version = json.loads((PLUGIN / 'plugin.json').read_text(encoding='utf-8'))['version']
        for directory in (ROOT, PLUGIN):
            manifest = json.loads((directory / 'package.json').read_text(encoding='utf-8'))
            self.assertEqual((manifest['name'], manifest['version']), ('xyquant', version))
            patch = directory / manifest['dsh']['bundle']['patch']
            self.assertEqual(patch.resolve(), (PLUGIN / 'harness/cordis.patch.yml').resolve())
            self.assertFalse(any(key in manifest.get('scripts', {}) for key in ('prepare', 'install', 'postinstall')))
        with tempfile.TemporaryDirectory() as tmp:
            with zipfile.ZipFile(build(Path(tmp))) as package:
                manifest = json.loads(package.read('xyquant/package.json'))
                patch_path = 'xyquant/' + manifest['dsh']['bundle']['patch'].removeprefix('./')
                self.assertEqual(package.read(patch_path), (PLUGIN / 'harness/cordis.patch.yml').read_bytes())
                for name in ('skills.mjs', 'mcp.mjs', 'account.mjs'):
                    self.assertEqual(package.read('xyquant/harness/' + name), (PLUGIN / 'harness' / name).read_bytes())
                for path in (PLUGIN / 'skills').glob('*/SKILL.md'):
                    self.assertEqual(package.read('xyquant/' + path.relative_to(PLUGIN).as_posix()), path.read_bytes())

    def test_native_authorization_selection_and_disposal(self):
        result = subprocess.run(['node', '--test', 'tests/test_harness.mjs'], cwd=ROOT, capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


if __name__ == '__main__':
    unittest.main()
