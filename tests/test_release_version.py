from pathlib import Path
import tempfile
import unittest

from gadget_msc_printer.version import application_version


class ReleaseIdentityTests(unittest.TestCase):
    def test_health_identity_matches_source_project_and_installed_version_takes_precedence(self):
        self.assertEqual(application_version(), '0.82.1')
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root/'pyproject.toml').write_text('[project]\nversion = "0.82.1"\n')
            (root/'VERSION').write_text('0.82.2\n')
            self.assertEqual(application_version(root), '0.82.2')


if __name__ == '__main__': unittest.main()
