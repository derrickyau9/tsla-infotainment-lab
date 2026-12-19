"""Center input protocol tests without a real display, event delivery or firmware."""
from pathlib import Path
import sys
from unittest.mock import Mock

import pytest


@pytest.fixture
def controls(monkeypatch):
    if sys.platform != 'linux':
        pytest.skip('The Xephyr worker runs on Linux')
    pytest.importorskip('PIL.ImageGrab')
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / 'infotainment_lab'))
    from center_stream import CenterInput

    device = CenterInput.__new__(CenterInput)  # Never open X11.
    device.handle, device.x, device.test = 1, Mock(), Mock()
    device.center_focused = Mock(return_value=True)
    levels = {61: (47, 63), 38: (97, 65), 113: (0xff51, 0xff51)}
    codes = {sym: code for code, pair in levels.items() for sym in pair}
    codes.update({0xffe1: 50, 0xffe3: 37, 0xffe9: 64})
    device.x.XKeysymToKeycode.side_effect = lambda _, sym: codes.get(sym, 0)
    device.x.XkbKeycodeToKeysym.side_effect = lambda _, code, group, level: levels[code][level]
    return device


@pytest.mark.parametrize('command, keys', [
    (b'key 47 0', [61]), (b'key 63 0', [50, 61]),  # / and ?
    (b'key 65 0', [50, 38]), (b'key 97 2', [37, 38]),
    (b'key 65361 3', [37, 50, 113]), (b'key 65361 4', [64, 113]),
])
def test_nested_key_chords_release_in_reverse(controls, command, keys):
    controls.send(command, (1920, 1080))
    events = controls.test.XTestFakeKeyEvent.call_args_list
    assert [event.args[1:3] for event in events] == (
        [(key, True) for key in keys] + [(key, False) for key in reversed(keys)])


def test_reserved_and_malformed_commands_never_reach_x11(controls):
    for command in (b'key 65535 6', b'key 65289 4', b'key 118 2', b'key 97 8',
                    b'key -1 0', b'key 999999 0', b'key 65 0 extra'):
        controls.send(command, (1920, 1080))
    assert not controls.x.mock_calls and not controls.test.mock_calls


def test_physical_input_requires_the_center_to_have_focus(controls):
    controls.center_focused.return_value = False
    controls.focus_center = Mock()
    controls.pressed = False
    controls.send(b'down 10 20', (1920, 1080))
    controls.focus_center.assert_called_once_with()
    controls.send(b'key 97 0', (1920, 1080))
    controls.test.XTestFakeKeyEvent.assert_not_called()


def test_qt_key_commands(monkeypatch):
    monkeypatch.setenv('QT_QPA_PLATFORM', 'offscreen')
    pytest.importorskip('PySide6.QtGui')
    from PySide6.QtCore import QEvent, Qt
    from PySide6.QtGui import QKeyEvent
    from PySide6.QtWidgets import QApplication
    from infotainment_lab.center_window import key_command

    app = QApplication.instance() or QApplication([])

    def translate(key, mods=Qt.NoModifier, text=''):
        return key_command(QKeyEvent(QEvent.KeyPress, key, mods, text))

    assert translate(Qt.Key_Question, Qt.ShiftModifier, '?') == b'key 63 0\n'
    assert translate(Qt.Key_L, Qt.ControlModifier, '\x0c') == b'key 108 2\n'
    assert translate(Qt.Key_Return) == b'key 65293 0\n'
    assert translate(Qt.Key_Left, Qt.AltModifier) == b'key 65361 4\n'
    assert translate(Qt.Key_A, Qt.MetaModifier, 'a') is None
    assert translate(Qt.Key_F11) is None


def test_letterboxed_pointer_coordinates():
    pytest.importorskip('PySide6.QtGui')
    from PySide6.QtCore import QPoint, QRect, QSize
    from infotainment_lab.center_window import fit_frame, pointer_position

    size = QSize(1920, 1080)
    area = fit_frame(QRect(10, 30, 960, 720), size)
    assert area == QRect(10, 120, 960, 540)
    assert pointer_position(area, size, QPoint(490, 390)) == (960, 540)
    assert pointer_position(area, size, QPoint(-5, 820)) == (0, 1079)
    assert fit_frame(area, QSize()).isEmpty()


def test_offscreen_browser_interaction(monkeypatch):
    monkeypatch.setenv('QT_QPA_PLATFORM', 'offscreen')
    pytest.importorskip('PySide6.QtTest')
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtGui import QImage
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication
    from infotainment_lab.center_window import CenterWindow

    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(CenterWindow, 'connect_display', lambda _: None)
    window = CenterWindow('unused', False)
    writes = []
    monkeypatch.setattr(window.worker, 'write', writes.append)
    window.frame = QImage(1920, 1080, QImage.Format_RGB32)
    window.frame.fill(Qt.black)
    window.resize(960, 720)
    try:
        window.show()
        window.setFocus()
        app.processEvents()
        QTest.mouseClick(window, Qt.LeftButton, Qt.NoModifier, QPoint(480, 25))
        assert not writes  # Letterbox.
        QTest.mouseClick(window, Qt.LeftButton, Qt.NoModifier, QPoint(480, 360))
        QTest.keyClick(window, Qt.Key_A, Qt.ControlModifier)
        QTest.keyClicks(window, 'Lab44.25')
        assert writes[:3] == [b'down 960 540\n', b'up 960 540\n', b'key 97 2\n']
        assert writes[3:] == [f'key {ord(c)} 0\n'.encode() for c in 'Lab44.25']
    finally:
        window.close()
