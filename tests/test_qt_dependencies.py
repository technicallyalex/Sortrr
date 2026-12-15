"""The current Qt app must start without the retired Tk GUI installed."""
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class QtDependencyTests(unittest.TestCase):
    def test_qt_startup_does_not_import_tkinter(self):
        script = """
import importlib.abc
import sys
class NoTk(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname.split('.')[0] in {'tkinter', '_tkinter', 'legacy_previews', 'legacy_ui'}:
            raise ModuleNotFoundError('Qt startup tried to load legacy Tk: ' + fullname, name=fullname)
sys.meta_path.insert(0, NoTk())
import qt_app
from previews import PreviewManager, Frame, timestamp
assert timestamp(65) == '0:01:05'
assert not any(name.split('.')[0] in {'tkinter', '_tkinter'} for name in sys.modules)
print('Qt startup imports work without Tcl/Tk.')
"""
        result = subprocess.run([sys.executable, "-c", script], cwd=ROOT,
                                capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
