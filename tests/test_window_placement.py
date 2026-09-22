"""Window placement in Qt logical coordinates, independent of the WSL display."""
import os
from types import SimpleNamespace

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

import pytest
from PySide6.QtCore import QPoint, QRect
from PySide6.QtWidgets import QApplication, QWidget

from infotainment_lab.application import show_control_panel


@pytest.fixture
def panel():
    app = QApplication.instance() or QApplication([])
    window = QWidget()
    window.resize(960, 640)
    yield window
    window.close()
    app.processEvents()


@pytest.mark.parametrize('work_area', [
    QRect(1920, 40, 1920, 1040),  # Primary to the right; top taskbar.
    QRect(-1920, -1080, 1920, 1040),  # Primary left and above the other display.
    QRect(48, 0, 1232, 984),  # Logical coordinates on a scaled display; left taskbar.
])
def test_first_launch_uses_primary_work_area(panel, monkeypatch, work_area):
    primary = SimpleNamespace(availableGeometry=lambda: work_area)
    secondary = SimpleNamespace(availableGeometry=lambda: QRect(0, 0, 800, 600))
    monkeypatch.setattr(QApplication, 'screens', lambda: [secondary, primary])
    monkeypatch.setattr(QApplication, 'primaryScreen', lambda: primary)
    panel.move(6000, 4000)

    show_control_panel(panel, first_launch=True)

    frame = panel.frameGeometry()
    assert panel.isVisible()
    assert work_area.contains(frame)
    assert abs(frame.center().x() - work_area.center().x()) <= 1
    assert abs(frame.center().y() - work_area.center().y()) <= 1


def test_small_screen_keeps_title_bar_in_work_area(panel, monkeypatch):
    work_area = QRect(-800, 30, 800, 570)
    monkeypatch.setattr(QApplication, 'primaryScreen',
                        lambda: SimpleNamespace(availableGeometry=lambda: work_area))

    show_control_panel(panel, first_launch=True)

    assert panel.frameGeometry().topLeft() == work_area.topLeft()


@pytest.mark.parametrize('minimized', [False, True])
def test_reopen_preserves_user_position_on_secondary_screen(panel, monkeypatch, minimized):
    panel.show()
    panel.move(-1500, 180)
    position = panel.pos()
    if minimized:
        panel.showMinimized()

    def unexpected_reposition():
        pytest.fail('Reopening an existing panel must not select another screen')

    monkeypatch.setattr(QApplication, 'primaryScreen', unexpected_reposition)
    show_control_panel(panel)

    assert panel.isVisible()
    assert not panel.isMinimized()
    assert panel.pos() == position


def test_first_launch_without_primary_screen_still_opens(panel, monkeypatch):
    monkeypatch.setattr(QApplication, 'primaryScreen', lambda: None)
    panel.move(100, 100)

    show_control_panel(panel, first_launch=True)

    assert panel.isVisible()
    assert panel.pos() == QPoint(100, 100)
