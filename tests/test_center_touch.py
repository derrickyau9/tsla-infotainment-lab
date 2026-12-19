"""Real Qt touch delivery on an offscreen center window without a WSL worker."""
import pytest

pytest.importorskip('PySide6.QtTest')
from PySide6.QtCore import QEvent, QPoint, Qt
from PySide6.QtGui import QFocusEvent, QImage, QInputDevice, QMouseEvent, QTouchEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from infotainment_lab.center_window import CenterWindow


@pytest.fixture
def screen(monkeypatch):
    monkeypatch.setenv('QT_QPA_PLATFORM', 'offscreen')
    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(CenterWindow, 'connect_display', lambda _: None)
    window = CenterWindow('unused', False)
    writes = []
    monkeypatch.setattr(window.worker, 'write', writes.append)
    window.frame = QImage(1920, 1080, QImage.Format_RGB32)
    window.frame.fill(Qt.black)
    window.resize(960, 720)
    window.show()
    window.setFocus()
    app.processEvents()
    device = QTest.createTouchDevice(QInputDevice.DeviceType.TouchScreen)
    try:
        yield window, device, writes
    finally:
        window.close()


def test_two_contacts_move_cross_and_release_independently(screen):
    window, device, writes = screen
    touch = QTest.touchEvent(window, device, False)
    touch.press(7, QPoint(120, 120), window).commit()
    touch.stationary(7).press(3, QPoint(720, 450), window).commit()
    touch.move(3, QPoint(60, 450), window).move(7, QPoint(750, 180), window).commit()
    touch.release(3, QPoint(60, 450), window).stationary(7).commit()
    touch.release(7, QPoint(750, 180), window).commit()
    assert writes == [b'touch 7 240 60\n', b'touch 3 1440 720 7 240 60\n',
                      b'touch 3 120 720 7 1500 180\n', b'touch 7 1500 180\n', b'touch\n']


def test_letterbox_ignores_new_fingers_and_clamps_accepted_drags(screen):
    window, device, writes = screen
    touch = QTest.touchEvent(window, device, False)
    touch.press(1, QPoint(350, 20), window).press(2, QPoint(480, 360), window).commit()
    touch.move(1, QPoint(350, 180), window).move(2, QPoint(500, 710), window).commit()
    touch.release(1, QPoint(350, 180), window).release(2, QPoint(500, 710), window).commit()
    assert writes == [b'touch 2 960 540\n', b'touch 2 1000 1079\n', b'touch\n']


def test_contact_limit_and_single_frame_release(screen):
    window, device, writes = screen
    touch = QTest.touchEvent(window, device, False)
    for i in range(12):
        touch.press(i, QPoint(50 + 40 * i, 150), window)
    touch.commit()
    for i in range(12):
        touch.release(i, QPoint(50 + 40 * i, 150), window)
    touch.commit()
    assert len(writes) == 2 and writes[1] == b'touch\n'
    assert len(writes[0].split()) == 31
    assert len(set(writes[0].split()[1::3])) == 10


@pytest.mark.parametrize('reason', ['cancel', 'focus', 'close', 'disconnect', 'bad_frame'])
def test_cancellation_ignores_late_motion_and_release(screen, reason, monkeypatch):
    window, device, writes = screen
    touch = QTest.touchEvent(window, device, False)
    touch.press(1, QPoint(300, 300), window).commit()
    if reason == 'cancel':
        QApplication.sendEvent(window, QTouchEvent(QEvent.TouchCancel, device))
    elif reason == 'focus':
        QApplication.sendEvent(window, QFocusEvent(QEvent.FocusOut))
    elif reason == 'close':
        window.close()
    elif reason == 'disconnect':
        window.disconnected()
        window.frame = QImage(1920, 1080, QImage.Format_RGB32)
    else:
        monkeypatch.setattr(window.worker, 'readAllStandardOutput', lambda: b'\0\0\0\3bad')
        window.receive()
    touch.move(1, QPoint(410, 310), window).commit()
    touch.release(1, QPoint(410, 310), window).commit()
    assert writes == [b'touch 1 600 420\n'] + ([] if reason == 'disconnect' else [b'cancel\n'])


def test_touch_promoted_to_mouse_does_not_duplicate_physical_click(screen):
    window, device, writes = screen
    point = QPoint(480, 360)
    touch = QTest.touchEvent(window, device, False)
    touch.press(1, point, window).commit()
    touch.release(1, point, window).commit()
    for kind in (QEvent.MouseButtonPress, QEvent.MouseButtonRelease):
        event = QMouseEvent(kind, point, point, point, Qt.LeftButton, Qt.LeftButton,
                            Qt.NoModifier, Qt.MouseEventSynthesizedBySystem)
        QApplication.sendEvent(window, event)
    QTest.mouseClick(window, Qt.LeftButton, Qt.NoModifier, point)
    assert writes == [b'touch 1 960 540\n', b'touch\n', b'down 960 540\n', b'up 960 540\n']
