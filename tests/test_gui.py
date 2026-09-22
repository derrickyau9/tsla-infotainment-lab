import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6.QtWidgets import QApplication
from PySide6.QtCore import QSettings
import pytest
from infotainment_lab import application
from infotainment_lab.bridge import Bridge, wsl_path_argument
from infotainment_lab.application import MainWindow


@pytest.fixture(autouse=True)
def isolated_settings(tmp_path, monkeypatch):
    monkeypatch.setattr(application, 'QSettings', lambda *_: QSettings(str(tmp_path / 'ui.ini'), QSettings.IniFormat))


def ready_environment():
    return {'architecture': 'x86_64', 'missing': [], 'runtime_ready': True, 'display_available': True,
            'systemd_available': True, 'fuse_available': True, 'root_user': False}


def device():
    return {'id': 'a'*16, 'sha256': 'a'*64, 'kind': 'firmware', 'version': '2026.26.6.1',
            'variant': 'modelsx_info2', 'supported': True, 'bytes': 100}


def test_bridge_releases_queue_before_emitting_result():
    app = QApplication.instance() or QApplication([])
    bridge = Bridge()
    bridge.pending.add('import')
    seen = []
    bridge.finished.connect(lambda action, _: seen.append(action in bridge.pending))
    bridge.complete('import', {'ok': True})
    assert seen == [False]


def test_windows_bridge_preserves_explicit_linux_camera_paths():
    converted = []
    def convert(path):
        converted.append(path)
        return '/mnt/c/converted'
    assert wsl_path_argument('/tmp/tesla-sim/v4l2-back.rgb', convert) == '/tmp/tesla-sim/v4l2-back.rgb'
    assert converted == []
    assert wsl_path_argument('C:/Clips/back.mp4', convert) == '/mnt/c/converted'
    assert wsl_path_argument('//wsl.localhost/Debian/home/back.mp4', convert) == '/mnt/c/converted'
    assert len(converted) == 2


def test_language_switch_preserves_controls_and_park_reconciles_sliders(monkeypatch):
    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(Bridge, 'call', lambda *a: True)
    window = MainWindow()
    window.set_gear('D')
    window.sliders['speed_kph'].setValue(42)
    window.indicator.setCurrentIndex(2)
    window.change_language(1)
    assert window.sim.speed_kph == 42
    assert window.indicator.currentData() == 'right'
    window.set_gear('P')
    window.sliders['speed_kph'].setValue(30)
    assert window.sim.speed_kph == 0
    assert window.sliders['speed_kph'].value() == 0
    window.close()


def test_launch_is_gated_by_environment_and_has_an_actionable_reason(monkeypatch):
    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(Bridge, 'call', lambda *a: True)
    window = MainWindow()
    window.zh = False
    window.library = [device()]
    window.environment = ready_environment() | {'display_available': False}
    window.refresh_library()
    assert not window.start_button.isEnabled()
    assert 'display' in window.banner.text()
    window.environment['display_available'] = True
    window.update_status()
    assert window.start_button.isEnabled()
    window.close()


def test_errors_survive_background_status_until_dismissed(monkeypatch):
    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(Bridge, 'call', lambda *a: True)
    window = MainWindow()
    window.received('import', {'ok': False, 'error': 'This file is not a SquashFS image.'})
    window.received('status', {'ok': True, 'data': {'phase': 'running'}})
    assert 'SquashFS' in window.banner.text()
    window.dismiss_notice()
    assert 'SquashFS' not in window.banner.text()
    window.close()


def test_launch_options_survive_language_change_and_reopen(monkeypatch):
    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(Bridge, 'call', lambda *a: True)
    window = MainWindow()
    window.library = [device()]
    window.refresh_library()
    window.cluster_box.setChecked(False)
    window.browser_box.setChecked(False)
    window.change_language(1)
    assert not window.cluster_box.isChecked() and not window.browser_box.isChecked()
    window.close()
    reopened = MainWindow()
    reopened.library = [device()]
    reopened.refresh_library()
    assert not reopened.cluster_box.isChecked() and not reopened.browser_box.isChecked()
    reopened.close()


def test_camera_routes_sources_to_worker_and_reports_actual_health(monkeypatch):
    app = QApplication.instance() or QApplication([])
    calls = []
    monkeypatch.setattr(Bridge, 'call', lambda _, *args: calls.append(args) or True)
    window = MainWindow()
    window.show_pattern()
    assert calls[-1] == ('camera', '--source', 'pattern')
    window.camera_path.setText('/tmp/tesla-sim/v4l2-back.rgb')
    window.connect_camera_pipeline()
    assert calls[-1] == ('camera', '--source', 'raw', '--path', '/tmp/tesla-sim/v4l2-back.rgb')
    window.session = {'phase': 'running', 'camera': {'mode': 'raw', 'source_ready': True, 'firmware_receiving': False}}
    window.update_status()
    assert 'Source ready' in window.camera_status.text()
    window.session['camera'].update(firmware_receiving=True, fps=24)
    window.update_status()
    assert 'Firmware receiving' in window.camera_status.text()
    window.change_language(1)
    assert '固件正在接收' in window.camera_status.text()
    assert window.camera_path.text() == '/tmp/tesla-sim/v4l2-back.rgb'
    window.close()


def test_first_drop_installs_dependencies_then_imports_original_file(monkeypatch):
    app = QApplication.instance() or QApplication([])
    calls = []
    monkeypatch.setattr(Bridge, 'call', lambda _, *args: calls.append(args) or True)
    monkeypatch.setattr(application.QMessageBox, 'question', lambda *args: application.QMessageBox.Yes)
    window = MainWindow(['C:/My firmware/device.mcu2'])
    missing = ready_environment() | {'missing': ['unsquashfs'], 'runtime_ready': False}
    window.received('probe', {'ok': True, 'data': missing})
    assert calls[-1] == ('setup',)
    assert window.import_queue == ['C:/My firmware/device.mcu2']
    assert not any(call[0] == 'import' for call in calls)
    window.received('setup', {'ok': True, 'data': {}})
    assert calls[-1] == ('probe',)
    window.received('probe', {'ok': True, 'data': ready_environment()})
    assert calls[-1] == ('import', '--path', 'C:/My firmware/device.mcu2')
    assert window.import_queue == []
    window.received('import', {'ok': True, 'data': device()})
    window.close()


def test_cancelled_setup_keeps_drop_and_does_not_repeat_prompt(monkeypatch):
    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(Bridge, 'call', lambda *args: True)
    prompts = []
    monkeypatch.setattr(application.QMessageBox, 'question',
                        lambda *args: prompts.append(True) or application.QMessageBox.No)
    window = MainWindow(['device.mcu2'])
    missing = ready_environment() | {'missing': ['unsquashfs']}
    for _ in range(2):
        window.received('probe', {'ok': True, 'data': missing})
    assert len(prompts) == 1
    assert window.import_queue == ['device.mcu2']
    assert not window.busy
    window.close()


@pytest.mark.parametrize('outcome', ['ready', 'display-unavailable', 'setup-failed', 'cancelled'])
def test_prepare_and_start_continues_only_after_successful_environment_check(monkeypatch, outcome):
    app = QApplication.instance() or QApplication([])
    calls = []
    monkeypatch.setattr(Bridge, 'call', lambda _, *args: calls.append(args) or True)
    monkeypatch.setattr(application.QMessageBox, 'question',
                        lambda *args: application.QMessageBox.No if outcome == 'cancelled' else application.QMessageBox.Yes)
    window = MainWindow()
    window.environment = ready_environment() | {'runtime_ready': False}
    window.library = [device()]
    window.refresh_library()
    window.browser_box.setChecked(False)
    assert window.start_button.isEnabled()
    window.start_session()
    if outcome == 'cancelled':
        assert not any(call[0] == 'setup' for call in calls)
    elif outcome == 'setup-failed':
        window.received('setup', {'ok': False, 'error': 'Package installation failed'})
    else:
        window.received('setup', {'ok': True, 'data': {}})
        environment = ready_environment() | {'display_available': outcome == 'ready'}
        window.received('probe', {'ok': True, 'data': environment})
    starts = [call for call in calls if call[0] == 'start']
    assert starts == ([('start', '--id', 'a'*16, '--no-browser')] if outcome == 'ready' else [])
    assert window.pending_start is None
    if outcome == 'ready':
        window.received('start', {'ok': True, 'data': {'phase': 'starting'}})
    window.close()
