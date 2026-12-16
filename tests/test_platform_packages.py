from pathlib import Path
import sys
import tarfile
import tempfile
import unittest
import zipfile


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import package_platforms


class PlatformPackageTests(unittest.TestCase):
    def test_raspberry_package_has_no_desktop_launchers(self):
        previous = package_platforms.OUTPUTS
        try:
            with tempfile.TemporaryDirectory() as folder:
                package_platforms.OUTPUTS = Path(folder)
                with tarfile.open(package_platforms.raspberry_archive()) as archive:
                    names = archive.getnames()
                    self.assertTrue(any(n.endswith('/INSTALLER_RASPBERRY.sh') for n in names))
                    self.assertFalse(any(n.endswith(('.command', '.vbs', '.exe')) for n in names))
        finally:
            package_platforms.OUTPUTS = previous
