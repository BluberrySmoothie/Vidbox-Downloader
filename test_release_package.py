import hashlib
from pathlib import Path
import tempfile
import unittest
import zipfile

from tools.build_release import ROOT, build, release_files


class ReleaseTests(unittest.TestCase):
    def test_archive_matches_allowlist_and_excludes_local_state(self):
        with tempfile.TemporaryDirectory(prefix='vidbox-release-test-', dir=ROOT) as directory:
            archive, checksum = build(Path(directory))
            with zipfile.ZipFile(archive) as package:
                names = [name.split('/', 1)[1] for name in package.namelist()]
            self.assertEqual(names, release_files())
            self.assertTrue({'LICENSE', 'README.md', 'requirements.txt', 'Setup.cmd'} <= set(names))
            self.assertFalse(any(name.startswith(('.git/', '.venv/', 'downloads/', '.vidbox-browser/', 'vidbox-native-')) for name in names))
            self.assertEqual(checksum.read_text().split()[0], hashlib.sha256(archive.read_bytes()).hexdigest())

    def test_source_archive_is_reproducible(self):
        with tempfile.TemporaryDirectory(prefix='vidbox-release-test-', dir=ROOT) as directory:
            first, _ = build(Path(directory) / 'first')
            second, _ = build(Path(directory) / 'second')
            self.assertEqual(first.read_bytes(), second.read_bytes())


if __name__ == '__main__':
    unittest.main()
