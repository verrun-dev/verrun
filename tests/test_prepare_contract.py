"""An install may only reuse its inputs and write to its own declared outputs."""
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from verrun.core import Blocked, prepare_entries
from verrun.providers import ProcessResult
from verrun.quality import Quality


class PrepareTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.source = self.root / 'deps.lock'
        self.source.write_text('1')
        self.out = self.root / '.build/deps'
        self.entry = dict(name='INSTALL', argv=['install'], inputs=['deps.lock'], outputs=['.build/deps/'])
        self.cfg = dict(prepare=[self.entry], build_directories=['.build', 'reports'])
        self.quality = Quality({'quality': self.cfg})
        self.quality.process = Mock(side_effect=self.install)

    def install(self, *args):
        self.out.mkdir(parents=True, exist_ok=True)
        (self.out / 'dep').write_text('installed')
        return ProcessResult([], 0, 0.1, '', ''), {}

    def prepare(self):
        return self.quality.prepare(self.root, self.root.parent)

    def test_inputs_and_outputs_invalidate_same_workspace(self):
        self.prepare()
        self.prepare()
        self.assertEqual(self.quality.process.call_count, 1)
        self.source.write_text('2')
        self.prepare()
        self.assertEqual(self.quality.process.call_count, 2)
        (self.out / 'dep').unlink()
        self.out.rmdir()
        self.prepare()
        self.assertEqual(self.quality.process.call_count, 3)

    def test_missing_and_linked_inputs_stop_before_execution(self):
        self.source.unlink()
        for linked in [False, True]:
            if linked:
                self.source.symlink_to('missing')
            with self.assertRaises(Blocked):
                self.prepare()
        self.quality.process.assert_not_called()

    def test_cannot_write_another_build_folder_or_sibling(self):
        for other in ['reports/old.xml', '.build/also']:
            def bad(*args):
                path = self.root / other
                path.parent.mkdir(exist_ok=True)
                path.write_text('extra')
                return self.install()
            self.quality.process.side_effect = bad
            with self.assertRaisesRegex(Blocked, other):
                self.prepare()

    def test_output_root_must_not_be_a_link(self):
        def link(*args):
            self.out.parent.mkdir()
            self.out.symlink_to(self.root)
            return ProcessResult([], 0, 0, '', ''), {}
        self.quality.process.side_effect = link
        with self.assertRaises(Blocked):
            self.prepare()

    def test_input_cannot_be_an_output(self):
        self.entry['inputs'] = ['.build/deps/file']
        with self.assertRaises(Blocked):
            prepare_entries(self.cfg, set())
