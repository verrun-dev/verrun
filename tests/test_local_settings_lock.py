"""A second Verrun command must not slip a revoked consent back into the local file."""
import fcntl
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from verrun import initialize, onboarding
from verrun.core import Blocked


class LocalSettingsLockTest(unittest.TestCase):
    BEFORE = "[verrun]\nsubscription_confirmed = true\n"
    REVOKED = "[verrun]\nsubscription_confirmed = false\n"

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.lock = self.root / ".verrun/local/intake.lock"
        self.lock.parent.mkdir(parents=True)
        self.local = self.root / onboarding.LOCAL_FILE
        self.local.write_text(self.BEFORE)
        self.shared = self.root / ".verrun/verrun.toml"
        shutil.copyfile(Path(__file__).parent / "fixtures/python-project/.verrun/verrun.toml", self.shared)

    def locked(self):
        with self.lock.open("a") as other:
            try:
                fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return True
        return False

    def revoke(self):
        onboarding.save_local(self.root, self.BEFORE, self.REVOKED, shared_before=self.shared.read_bytes())

    def test_setup_checks_and_replaces_the_file_under_the_lesson_lock(self):
        self.assert_locked_save(onboarding, self.revoke)

    def test_init_checks_and_replaces_the_file_under_the_lesson_lock(self):
        def save():
            initialize.save_personal(self.root, initialize.ENGINE, self.BEFORE, self.REVOKED)
        self.assert_locked_save(initialize, save)

    def assert_locked_save(self, module, save):
        events = []
        read, write = Path.read_text, module.atomic_write

        def check(path, *args, **kwargs):
            if path == self.local:
                events.append(("check", self.locked()))
            return read(path, *args, **kwargs)

        def replace(*args):
            events.append(("replace", self.locked()))
            return write(*args)

        with patch.object(Path, "read_text", check), patch.object(module, "atomic_write", replace):
            save()
        self.assertEqual(events, [("check", True), ("replace", True)])
        self.assertEqual(self.local.read_text(), self.REVOKED)
        self.assertFalse(self.locked())

    def test_a_concurrent_setting_cannot_restore_a_revoked_consent(self):
        write = onboarding.atomic_write

        def at_replace(*args):
            # setup must be unable to acquire the lock between config's last read and the replacement.
            self.assertTrue(self.locked())
            return write(*args)

        for command in ("diff-viewer manual", "worktree on", "lessons off"):
            with self.subTest(command=command), patch.object(onboarding, "atomic_write", at_replace):
                self.local.write_text(self.REVOKED)
                self.assertEqual(onboarding.configure(self.root, {}, command.split(), out=lambda _: None), 0)
                self.assertFalse(self.locked())
                self.assertIn("subscription_confirmed = false", self.local.read_text())
                with self.assertRaisesRegex(Blocked, "changed while"):
                    onboarding.save_local(self.root, self.BEFORE, self.BEFORE)

    def test_a_failed_write_releases_the_lock(self):
        with patch.object(onboarding, "atomic_write", side_effect=OSError("disk full")), self.assertRaises(OSError):
            self.revoke()
        self.assertFalse(self.locked())
        self.assertEqual(self.local.read_text(), self.BEFORE)
