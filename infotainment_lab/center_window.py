"""Interactive Windows surface for the live native WSL center display."""
from pathlib import Path
import time

from PySide6.QtCore import QEvent, QProcess, QRect, QSize, QStandardPaths, Qt, QTimer
from PySide6.QtGui import QEventPoint, QImage, QInputDevice, QPainter
from PySide6.QtWidgets import QApplication, QWidget

from .desktop_instance import DesktopInstance
from .presentation import icon


EDIT_KEYS = {
    Qt.Key_Backspace: 0xff08, Qt.Key_Tab: 0xff09, Qt.Key_Backtab: 0xff09,
    Qt.Key_Return: 0xff0d, Qt.Key_Enter: 0xff0d, Qt.Key_Escape: 0xff1b,
    Qt.Key_Home: 0xff50, Qt.Key_Left: 0xff51, Qt.Key_Up: 0xff52, Qt.Key_Right: 0xff53,
    Qt.Key_Down: 0xff54, Qt.Key_PageUp: 0xff55, Qt.Key_PageDown: 0xff56,
    Qt.Key_End: 0xff57, Qt.Key_Delete: 0xffff,
}


def key_command(event):
    """Translate a key delivered to this widget, never any other host window."""
    key, mods, text = event.key(), event.modifiers(), event.text()
    if mods & Qt.MetaModifier:
        return None
    bits = (int(bool(mods & Qt.ShiftModifier)) | (2 if mods & Qt.ControlModifier else 0)
            | (4 if mods & Qt.AltModifier else 0))
    symbol = EDIT_KEYS.get(key)
    if symbol is None:
        if bits & 2 and Qt.Key_A <= key <= Qt.Key_Z:
            symbol = key + 32
        elif len(text) == 1 and 32 <= ord(text) <= 126:
            # XKB derives the US keyboard level from the character itself.
            symbol = ord(text)
            bits &= ~1
        else:
            return None
    return f'key {symbol} {bits}\n'.encode('ascii')


def fit_frame(bounds, size):
    rect = QRect(0, 0, 0, 0)
    if not size.isEmpty():
        rect.setSize(size.scaled(bounds.size(), Qt.KeepAspectRatio))
        rect.moveCenter(bounds.center())
    return rect


def pointer_position(rect, size, point):
    """Map window coordinates to pixels, clamping a drag outside the display."""
    x = int((point.x() - rect.x()) * size.width() / rect.width())
    y = int((point.y() - rect.y()) * size.height() / rect.height())
    return max(0, min(size.width() - 1, x)), max(0, min(size.height() - 1, y))


def touch_contacts(previous, points, area, size):
    """Preserve contact IDs and stationary fingers while other fingers move."""
    active = previous.copy()
    for point in points:
        if point.state() == QEventPoint.State.Released:
            active.pop(point.id(), None)
    for point in points:
        contact, pos = point.id(), point.position()
        if point.state() == QEventPoint.State.Released:
            continue
        if contact not in active:
            # Only start inside the image. An accepted drag can cross a black bar.
            if (point.state() != QEventPoint.State.Pressed or len(active) >= 10
                    or not 0 <= contact <= 0x7fffffff
                    or not area.x() <= pos.x() < area.x() + area.width()
                    or not area.y() <= pos.y() < area.y() + area.height()):
                continue
        active[contact] = pointer_position(area, size, pos)
    return active


class CenterWindow(QWidget):
    def __init__(self, distro, zh):
        super().__init__()
        self.zh = zh
        self.distro = distro
        self.frame = QImage()
        self.pending = bytearray()
        self.drag = None
        self.contacts = None
        self.last_touch = 0.0
        self.error = ''
        self.retries = 0
        self.retry = QTimer(self)
        self.retry.setSingleShot(True)
        self.retry.timeout.connect(self.connect_display)
        self.title = 'Infotainment Lab  ·  ' + ('固件中控' if zh else 'Firmware Center')
        self.setWindowTitle(self.title)
        self.show_fps = self.fresh = False
        self.fps = 0.0
        self.setWindowIcon(icon('screen', '#7265D4'))
        self.setMinimumSize(480, 270)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setAttribute(Qt.WA_OpaquePaintEvent)
        self.setAttribute(Qt.WA_AcceptTouchEvents)
        self.worker = QProcess(self)
        self.worker.readyReadStandardOutput.connect(self.receive)
        self.worker.readyReadStandardError.connect(self.diagnostic)
        self.worker.finished.connect(self.disconnected)
        self.worker.errorOccurred.connect(self.process_error)
        self.connect_display()

    def connect_display(self):
        if self.worker.state() != QProcess.NotRunning:
            return
        self.retry.stop()
        self.contacts = None
        self.pending.clear()
        self.fresh = False
        self.paints = 0
        self.sample_start = time.monotonic()
        self.error = ''
        self.message = '正在连接固件中控…' if self.zh else 'Connecting to the center display…'
        self.update()
        directory = str(Path(__file__).resolve().parent)
        self.worker.start('wsl.exe', ['-d', self.distro, '--cd', directory, '--exec',
                                      '/usr/bin/python3', '-u', 'center_stream.py'])

    def bring_forward(self, *_):
        if self.isMinimized():
            self.showNormal()
        self.show()
        self.raise_()
        self.activateWindow()
        if self.worker.state() == QProcess.NotRunning:
            self.connect_display()

    def receive(self):
        self.pending.extend(bytes(self.worker.readAllStandardOutput()))
        latest = None
        while len(self.pending) >= 4:
            length = int.from_bytes(self.pending[:4], 'big')
            if not 0 < length <= 16 * 1024 * 1024:
                self.error = 'Invalid frame from WSL'
                self.cancel_touch()
                self.worker.kill()
                return
            if len(self.pending) < length + 4:
                break
            latest = bytes(self.pending[4:4 + length])
            del self.pending[:4 + length]
        if latest is None:
            return
        frame = QImage.fromData(latest, 'JPEG')
        if frame.size() != self.frame.size():
            self.cancel_touch()
        if frame.isNull():
            return
        if self.frame.isNull() and not self.isFullScreen() and not self.isMaximized():
            area = self.screen().availableGeometry()
            limit = QSize(round(area.width() * .89), round(area.height() * .86))
            self.resize(frame.size().scaled(limit, Qt.KeepAspectRatio))
            self.move(area.center() - self.rect().center())
        self.frame = frame
        self.fresh = True
        self.retries = 10
        self.update()

    def diagnostic(self):
        detail = bytes(self.worker.readAllStandardError()).decode('utf-8', 'replace')
        self.error = (self.error + detail)[-300:].strip()

    def process_error(self, error):
        if error == QProcess.FailedToStart:
            self.error = self.worker.errorString()
            self.disconnected()

    def disconnected(self, *_):
        self.drag = None
        self.contacts = None
        self.frame = QImage()
        # A device restart replaces the private X server. Only reconnect
        # a previously live display, and stop retrying if it stays offline.
        if self.retries:
            self.retries -= 1
            self.message = '正在重新连接固件中控…' if self.zh else 'Reconnecting to the center display…'
            self.retry.start(1500)
            self.update()
            return
        self.message = ('中控连接已断开。启动设备后按 R 重新连接。' if self.zh else
                        'Center disconnected. Start the device and press R to reconnect.')
        if self.error:
            self.message += '\n' + self.error.splitlines()[-1]
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.fillRect(self.rect(), Qt.black)
        if self.frame.isNull():
            painter.setPen(Qt.white)
            painter.drawText(self.rect().adjusted(20, 20, -20, -20),
                             Qt.AlignCenter | Qt.TextWordWrap, self.message)
        else:
            painter.setRenderHint(QPainter.SmoothPixmapTransform)
            painter.drawImage(fit_frame(self.rect(), self.frame.size()), self.frame)
        painter.end()
        if self.fresh and not self.frame.isNull():
            self.fresh = False
            self.paints += 1
            now = time.monotonic()
            elapsed = now - self.sample_start
            if elapsed >= 3:
                self.fps = self.paints / elapsed
                if self.show_fps:
                    self.setWindowTitle(f'{self.title}  ·  {self.fps:.1f} fps')
                self.worker.write(f'paint {self.paints} {round(elapsed * 1000)}\n'.encode('ascii'))
                self.paints = 0
                self.sample_start = now

    def cancel_touch(self):
        if self.contacts:
            self.worker.write(b'cancel\n')
        self.contacts = None

    def send_touch(self, event):
        kind = event.type()
        self.last_touch = time.monotonic()
        area = fit_frame(self.rect(), self.frame.size())
        if kind == QEvent.TouchCancel or area.isEmpty() or self.drag is not None:
            self.cancel_touch()
            return
        if kind == QEvent.TouchBegin and self.contacts is None:
            self.contacts = {}
        if self.contacts is None:
            return  # Late updates after losing focus or replacing the stream.
        active = {} if kind == QEvent.TouchEnd else touch_contacts(
            self.contacts, event.points(), area, self.frame.size())
        if active != self.contacts:
            payload = ''.join(f' {i} {x} {y}' for i, (x, y) in sorted(active.items()))
            self.worker.write(f'touch{payload}\n'.encode('ascii'))
        self.contacts = None if kind == QEvent.TouchEnd else active

    def event(self, event):
        kind = event.type()
        if kind in (QEvent.TouchBegin, QEvent.TouchUpdate, QEvent.TouchEnd, QEvent.TouchCancel):
            # Leave indirect touchpads on their normal mouse and scroll path.
            if kind == QEvent.TouchCancel or event.deviceType() == QInputDevice.DeviceType.TouchScreen:
                self.send_touch(event)
                event.accept()
                return True
        elif kind in (QEvent.WindowDeactivate, QEvent.Hide):
            self.cancel_touch()
        return super().event(event)

    def send_pointer(self, action, event, delta=None):
        area = fit_frame(self.rect(), self.frame.size())
        if area.isEmpty() or (self.drag is None and not area.contains(event.position().toPoint())):
            return
        x, y = pointer_position(area, self.frame.size(), event.position())
        if action == 'move' and self.drag == (x, y):
            return
        suffix = '' if delta is None else f' {delta}'
        self.worker.write(f'{action} {x} {y}{suffix}\n'.encode('ascii'))
        if action != 'wheel':
            self.drag = None if action == 'up' else (x, y)

    def mousePressEvent(self, event):
        # Some Windows drivers also emit a mouse click after touch release.
        if (event.button() != Qt.LeftButton or self.contacts is not None
                or event.deviceType() == QInputDevice.DeviceType.TouchScreen
                or (event.source() != Qt.MouseEventNotSynthesized and time.monotonic() - self.last_touch < .5)):
            return
        self.send_pointer('down', event)

    mouseDoubleClickEvent = mousePressEvent

    def mouseMoveEvent(self, event):
        if self.drag is not None:
            self.send_pointer('move', event)

    def mouseReleaseEvent(self, event):
        if self.drag is not None and event.button() == Qt.LeftButton:
            self.send_pointer('up', event)

    def wheelEvent(self, event):
        delta = event.angleDelta().y()
        if delta:
            self.send_pointer('wheel', event, 1 if delta > 0 else -1)

    def focusOutEvent(self, event):
        self.cancel_touch()
        if self.drag is not None:
            x, y = self.drag
            self.worker.write(f'up {x} {y}\n'.encode('ascii'))
            self.drag = None
        super().focusOutEvent(event)

    def keyPressEvent(self, event):
        if event.key() == Qt.Key_F8:
            self.show_fps = not self.show_fps
            self.setWindowTitle(f'{self.title}  ·  {self.fps:.1f} fps' if self.show_fps else self.title)
        elif event.key() == Qt.Key_F11:
            self.showNormal() if self.isFullScreen() else self.showFullScreen()
        elif event.key() == Qt.Key_Escape and self.isFullScreen():
            self.showNormal()
        elif event.key() == Qt.Key_R and self.frame.isNull():
            self.connect_display()
        elif not self.frame.isNull() and self.hasFocus() and (command := key_command(event)):
            self.worker.write(command)
            event.accept()
        else:
            super().keyPressEvent(event)

    def closeEvent(self, event):
        self.retries = 0
        self.retry.stop()
        self.cancel_touch()
        self.worker.closeWriteChannel()
        if self.worker.state() != QProcess.NotRunning and not self.worker.waitForFinished(1000):
            self.worker.kill()
            self.worker.waitForFinished(500)
        super().closeEvent(event)


def run_center(app, distro, zh):
    cache = Path(QStandardPaths.writableLocation(QStandardPaths.GenericCacheLocation))
    instance = DesktopInstance(app, cache / 'infotainment-center')
    if not instance.acquire({'files': []}):
        return 0
    center = CenterWindow(distro, zh)
    center.resize(960, 540)
    center.bring_forward()
    instance.attach(center.bring_forward)
    return app.exec()
