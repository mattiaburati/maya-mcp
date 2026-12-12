"""Updater safeguards. All Git operations stay inside a disposable checkout."""

from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import update


@unittest.skipUnless(shutil.which("git"), "requires Git")
class UpdateTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        root = patch.object(update, "ROOT", self.root)
        root.start()
        self.addCleanup(root.stop)

    def checkout(self):
        update.git("init", "--quiet", "--initial-branch=main")
        update.git("config", "protocol.allow", "never")
        update.git("remote", "add", "origin", "https://github.com/mattiaburati/maya-mcp.git")

    def test_zip_cannot_update_an_enclosing_repository(self):
        with self.assertRaisesRegex(SystemExit, "Git checkout"):
            update.update()

    @unittest.skipUnless(sys.platform == "win32" and shutil.which("python"), "Windows installer")
    def test_batch_propagates_updater_failure(self):
        script = Path(update.__file__)
        (self.root / "scripts").mkdir()
        shutil.copyfile(script, self.root / "scripts" / "update.py")
        shutil.copyfile(script.parents[1] / "update.bat", self.root / "update.bat")
        result = subprocess.run(["cmd.exe", "/d", "/c", "update.bat"], cwd=self.root,
                                stdin=subprocess.DEVNULL, capture_output=True, timeout=10)
        self.assertIn(b"Git checkout", result.stderr)
        self.assertEqual(result.returncode, 1)

    def test_wrong_branch_or_fork_stops_before_fetch(self):
        self.checkout()
        update.git("symbolic-ref", "HEAD", "refs/heads/feature")
        with self.assertRaisesRegex(SystemExit, "Switch to main"):
            update.update()
        update.git("symbolic-ref", "HEAD", "refs/heads/main")
        update.git("remote", "set-url", "origin", "https://github.com/mattiaburati/MayaMCP.git")
        with self.assertRaisesRegex(SystemExit, "Expected origin"):
            update.update()

    def test_untracked_staged_and_unstaged_files_are_preserved(self):
        self.checkout()
        path = self.root / "example.txt"
        path.write_text("local")
        with self.assertRaisesRegex(SystemExit, "local changes"):
            update.update()
        update.git("add", "example.txt")
        with self.assertRaisesRegex(SystemExit, "local changes"):
            update.update()
        update.git("-c", "user.name=Test", "-c", "user.email=test@example.org",
                   "commit", "--quiet", "--no-gpg-sign", "-m", "Local file")
        path.write_text("new edit")
        with self.assertRaisesRegex(SystemExit, "local changes"):
            update.update()
        self.assertEqual(path.read_text(), "new edit")
        self.assertEqual(update.git("show", ":example.txt"), "local")
