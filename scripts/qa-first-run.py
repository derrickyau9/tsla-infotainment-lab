"""Exercise the Windows GUI against a disposable, empty Debian WSL distribution.

Installs runtime packages in the named distribution, imports user-supplied
firmware, starts its desktop, captures the panel, then stops the test session.
No firmware is downloaded or copied into this repository.
"""
import argparse
import json
import os
from pathlib import Path
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from PySide6.QtCore import QSettings, QTimer
from PySide6.QtWidgets import QApplication, QMessageBox
from infotainment_lab.application import MainWindow, show_control_panel
from infotainment_lab.bridge import Results, Work

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('--distribution', required=True)
parser.add_argument('--firmware', required=True, type=Path)
parser.add_argument('--output', type=Path, default=Path('build/qa-first-run'))
parser.add_argument('--install-runtime', action='store_true', help='Authorize package installation in this disposable distribution')
args = parser.parse_args()
if os.name != 'nt' or not args.install_runtime:
    parser.error('Run on Windows with --install-runtime and a disposable Debian distribution.')
firmware = args.firmware.resolve(strict=True)
args.output.mkdir(parents=True, exist_ok=True)
app = QApplication([])
signals = Results()
probe_result = []
signals.finished.connect(lambda _, result: probe_result.append(result))
Work('probe', [], args.distribution, signals).run()
probe = probe_result[0]
if not probe.get('ok'):
    raise SystemExit(probe.get('error', 'Environment probe failed'))
environment = probe['data']
if environment.get('library') or environment.get('runtime_ready') or environment.get('status', {}).get('phase') != 'stopped':
    raise SystemExit('Use an empty distribution with no existing lab runtime or firmware library.')

temporary = tempfile.TemporaryDirectory(prefix='infotainment-first-run-')
settings = QSettings(str(Path(temporary.name) / 'ui.ini'), QSettings.IniFormat)
settings.setValue('distro', args.distribution)
settings.setValue('language', 'en')
# The explicit CLI option authorizes this test's first-run installation dialog.
QMessageBox.question = lambda *unused: QMessageBox.Yes
window = MainWindow([str(firmware)], settings=settings)
show_control_panel(window, first_launch=True)
started = time.monotonic()
stable_since = None
requested_start = stopping = finished = False
events = []


def save(name, value):
    (args.output / name).write_text(json.dumps(value, indent=2), encoding='utf-8')


def finish(ok, detail):
    global finished
    if finished:
        return
    finished = True
    timer.stop()
    save('result.json', {'ok': ok, 'detail': detail, 'events': events,
                         'elapsed_seconds': round(time.monotonic() - started, 1)})
    print(detail, flush=True)
    if not ok and requested_start:
        Work('stop', [], args.distribution, Results()).run()
    window.busy = False
    window.close()
    app.exit(0 if ok else 1)


def received(action, result):
    if action in ('setup', 'import', 'start', 'stop'):
        events.append({'action': action, 'ok': result.get('ok'), 'error': result.get('error')})
        print(action, result.get('ok'), result.get('error', ''), flush=True)
    if not result.get('ok') and action in ('setup', 'import', 'start'):
        finish(False, result.get('error', action + ' failed'))
    elif action == 'stop' and stopping:
        completed = {entry['action'] for entry in events if entry['ok']}
        ok = completed >= {'setup', 'import', 'start', 'stop'}
        finish(ok, 'Install, import, start, 45 seconds of stable runtime, and stop: ' + ('passed' if ok else 'incomplete'))


def tick():
    global requested_start, stable_since, stopping
    if time.monotonic() - started > 1500:
        finish(False, 'First-run workflow timed out')
        return
    if window.session.get('phase') == 'failed':
        save('failed-session.json', window.session)
        finish(False, window.session.get('error', 'Session failed'))
        return
    if not requested_start and window.library and not window.busy and window.start_button.isEnabled():
        requested_start = True
        window.start_button.click()
    required = ['center', 'spotify', 'media-adapter', 'media-webapp',
                'chromium', 'chromium-card', 'chromium-theater', 'chromium-media', 'visualization']
    if not window.overview.single_display:
        required.append('instruments')
    fresh = time.time() - window.session.get('updated_at', 0) < 10
    if fresh and window.session.get('phase') == 'running' and all(
            window.session.get('components', {}).get(name) == 'running' for name in required):
        if stable_since is None:
            stable_since = time.monotonic()
            print('All firmware components running; observing stability', flush=True)
        if time.monotonic() - stable_since > 45 and not window.busy and not stopping:
            window.grab().save(str(args.output / 'running.png'))
            save('running.json', window.session)
            stopping = True
            window.operation('stop')
    else:
        stable_since = None


window.bridge.finished.connect(received)
timer = QTimer()
timer.timeout.connect(tick)
timer.start(1000)
raise SystemExit(app.exec())
