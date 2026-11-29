"""The desktop shortcut, stop/status, and an explicit isolated test must not select different user data."""
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

SRC = Path(__file__).resolve().parents[1] / 'local_captions_control.py'
spec = importlib.util.spec_from_file_location('caption_control_entry', SRC)
ctl = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ctl)


class MainEntry(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name).resolve() / 'repo'
        self.private = self.home / '.local'
        self.work = self.private / 'existing'
        for n in ('projects', 'runtime'):
            (self.work/n).mkdir(parents=True)

    def test_choose_and_reopen_real_directory_not_blank_default_or_copied_data(self):
        self.assertEqual(ctl.workspace_target(self.home,None,None), (self.private/'caption-workspace',19784))
        ctl.select_workspace(self.home,self.work,21981)
        self.assertEqual(ctl.workspace_target(self.home,None,None),(self.work,21981))
        self.assertEqual(ctl.workspace_target(self.home,self.private/'fixture',22001),(self.private/'fixture',22001))
        self.assertEqual(ctl.workspace_target(self.home,None,None),(self.work,21981))
        record=json.loads((self.private/'main-workbench.json').read_text())
        self.assertEqual(record['directory'],'existing')
        self.assertNotIn(str(self.home),json.dumps(record))
        self.assertEqual(list((self.work/'projects').iterdir()),[])
        self.assertFalse((self.private/'caption-workspace').exists())

    def test_missing_or_replaced_selection_refuses_to_open_a_different_workspace(self):
        ctl.select_workspace(self.home,self.work,21981)
        self.work.rename(self.private/'original')
        with self.assertRaises((ValueError,OSError)):ctl.workspace_target(self.home,None,None)
        for n in ('projects','runtime'):(self.work/n).mkdir(parents=True)
        with self.assertRaises((ValueError,OSError)):ctl.workspace_target(self.home,None,None)

    def test_invalid_selection_refused_without_replacing_valid_setting(self):
        ctl.select_workspace(self.home,self.work,21981)
        for data,port in ((self.tmp.name,21981),(self.private,21981),(self.work,True),(self.work,0),(self.work,65540)):
            with self.assertRaises((ValueError,OSError)):ctl.select_workspace(self.home,Path(data),port)
        self.assertEqual(ctl.workspace_target(self.home,None,None),(self.work,21981))
        file=self.private/'main-workbench.json';r=json.loads(file.read_text())
        for bad in ({**r,'directory':'../other'},{**r,'url':'https://example.invalid'},{**r,'port':False}):
            file.write_text(json.dumps(bad))
            with self.assertRaises((ValueError,OSError)):ctl.workspace_target(self.home,None,None)

    def test_foreign_links_never_read_or_opened(self):
        ctl.select_workspace(self.home,self.work,21981)
        f=self.private/'main-workbench.json';other=self.home/'other';f.rename(other)
        try: f.symlink_to(other)
        except OSError: self.skipTest('Symlink creation unavailable')
        with self.assertRaises((ValueError,OSError)):ctl.workspace_target(self.home,None,None)
        f.unlink();other.rename(f);self.work.rename(self.private/'original');self.work.symlink_to(self.private/'original',target_is_directory=True)
        with self.assertRaises((ValueError,OSError)):ctl.workspace_target(self.home,None,None)

    def test_main_entry_does_not_require_small_or_download_an_alternate(self):
        model=self.private/'downloads/whisper';model.mkdir(parents=True)
        self.assertFalse(ctl.link_optional_small(self.home,self.work))
        (model/'model.bin').write_bytes(b'untrusted fixture')
        self.assertFalse(ctl.link_optional_small(self.home,self.work))
        self.assertFalse((self.work/'whisper-models').exists())

    def test_untrusted_or_wrong_listener_not_opened_even_with_stale_state(self):
        s={'pid':333,'url':'https://example.invalid'}
        with patch.object(ctl,'listener_matches',return_value=True):
            with self.assertRaises(RuntimeError):ctl.running_url(s,21981)
            with self.assertRaises(RuntimeError):ctl.running_url(dict(s,url='http://127.0.0.1:22000'),21981)
            s['url']='http://127.0.0.1:21981'
            self.assertEqual(ctl.running_url(s,21981),s['url'])
        with patch.object(ctl,'listener_matches',return_value=False):
            with self.assertRaises(RuntimeError):ctl.running_url(s,21981)


if __name__ == '__main__':unittest.main()
