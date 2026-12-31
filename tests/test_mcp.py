"""Exercise the desktop through a real stdio client, using temporary media and settings."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]


class DesktopMcpTests(unittest.TestCase):
    def test_live_review_and_confirmation(self):
        script = """
import os, sys, subprocess, json, time
from pathlib import Path
from PySide6.QtWidgets import QApplication
from PySide6.QtTest import QTest
from qt_app import create_engine
from qt_backend import Controller
from background_mode import BackgroundMode
import core
app = QApplication([])
app.setQuitOnLastWindowClosed(False)
controller = Controller()
engine = create_engine(controller)
window = engine.rootObjects()[0]
tray = BackgroundMode(controller, window)
controller.mcp.setEnabled(True)
assert controller.mcp.info['enabled'], controller.mcp.info
root = core.DATA.parent
source, library = root / 'source', root / 'library'
source.mkdir()
library.mkdir()
media = source / 'Example.2020.mp4'
media.write_bytes(b'fixture')
controller.catalog.identify = lambda item: setattr(item, 'status', 'No match')
client = subprocess.Popen([sys.executable, 'sortrr_mcp.py'], stdin=subprocess.PIPE, stdout=subprocess.PIPE)
def call(name, error=False, **args):
    request = dict(jsonrpc='2.0', id=1, method='tools/call', params=dict(name=name, arguments=args))
    client.stdin.write(json.dumps(request).encode() + b'\\n')
    client.stdin.flush()
    import concurrent.futures
    with concurrent.futures.ThreadPoolExecutor(1) as pool:
        reply = pool.submit(client.stdout.readline)
        while not reply.done():
            QTest.qWait(10)
    result = json.loads(reply.result())['result']
    data = json.loads(result['content'][0]['text'])
    assert result['isError'] == error, data
    return data
def idle():
    for _ in range(200):
        QTest.qWait(10)
        if not controller.busy:
            return
    raise AssertionError('Timed out')
try:
    assert call('status')['total'] == 0
    assert not call('connections', action='status')['services']['Sonarr'].get('saved')
    call('connections', action='connect', service='Sonarr', host='-invalid', error=True)
    call('connections', action='connect', service='Seerr', host='trusted', secret='test', error=True)
    from unittest.mock import patch
    with patch('connections.Client.test', return_value=[]):
        call('connections', action='connect', service='Sonarr', host='trusted',
             local=str(library), remote='/media/tv')
        idle()
        saved = call('connections', action='status')['services']['Sonarr']
        assert saved['saved'] and saved['message']=='Connected' and 'secret' not in saved
        call('connections', action='test', service='Sonarr')
        idle()
    controller.disconnectService('Sonarr')
    call('scan', source=str(source))
    idle()
    files = call('files')
    assert files['total'] == 1
    call('review', action='open', uid=0)
    call('review', action='manual', title='Example', year='2020', kind='Movie')
    call('review', action='close')
    call('filters', view='ready')
    call('selection', uids=[0], epoch=files['epoch'])
    call('layout', destination=str(library), move=False)
    plan = call('plan', action='sort')
    assert plan['total'] == 1 and controller.pending
    assert call('plan_details')['rows'] == plan['rows']
    call('scan', error=True)
    call('confirm', error=True)
    assert media.exists() and not list(library.iterdir())
    controller.cancelPlan()
    call('selection', error=True, uids=[0], epoch=files['epoch']+1)
    call('watch', action='add', path=str(source))
    assert call('status')['watch']['folders'][0]['path'] == str(source)
    controller.mcp.setEnabled(False)
    call('status', error=True)
finally:
    client.stdin.close()
    client.wait(timeout=5)
    tray.close()
    controller.shutdown()
    window.hide()
    del engine
"""
        with tempfile.TemporaryDirectory() as tmp:
            env = dict(os.environ, QT_QPA_PLATFORM="offscreen", SORTRR_DATA_DIR=str(Path(tmp) / "data"))
            result = subprocess.run([sys.executable, "-c", script], cwd=ROOT, env=env,
                                    capture_output=True, timeout=40)
            self.assertEqual(result.returncode, 0, result.stderr.decode(errors="replace"))
