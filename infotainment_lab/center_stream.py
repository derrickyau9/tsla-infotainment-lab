"""Pipe frames and input between a Windows viewer and the private lab display."""
import ctypes as ct
import io
import os
from pathlib import Path
import re
import select
import signal
import struct
import subprocess
import sys
import time

from PIL import ImageGrab

from backend import DATA, UNIT, session_config
from core import atomic_json
from touch_transport import TouchStream, parse_contacts


SHIFT, CTRL, ALT = 1, 2, 4
MODIFIER_KEYS = ((CTRL, 0xffe3), (ALT, 0xffe9), (SHIFT, 0xffe1))
BACKSPACE, TAB, RETURN, ESCAPE, DELETE = 0xff08, 0xff09, 0xff0d, 0xff1b, 0xffff
HOME, LEFT, UP, RIGHT, DOWN, PAGE_UP, PAGE_DOWN, END = range(0xff50, 0xff58)
EDIT_KEYS = {BACKSPACE, TAB, RETURN, ESCAPE, DELETE, HOME, LEFT, UP, RIGHT,
             DOWN, PAGE_UP, PAGE_DOWN, END}
CTRL_KEYS = {BACKSPACE, DELETE, HOME, LEFT, UP, RIGHT, DOWN, END,
             *map(ord, 'aflyz')}


def allowed_key(symbol, modifiers):
    """Keep shortcuts local to text editing and browser navigation."""
    if modifiers in (0, SHIFT):
        return 32 <= symbol <= 126 or symbol in EDIT_KEYS
    if modifiers in (CTRL, CTRL | SHIFT):
        return symbol in CTRL_KEYS
    return modifiers == ALT and symbol in (LEFT, RIGHT)


def center_server(config=None):
    if config is None:
        config = session_config()
    display = config.get('center_display', '')
    if config.get('display_backend') == 'provided' or not re.fullmatch(r':(?:19|[2-5][0-9])', display):
        raise RuntimeError('The native center display is unavailable.')
    lock = Path(f'/tmp/.X{display[1:]}-lock')
    pid = int(lock.read_text())
    proc = Path('/proc') / str(pid)
    args = (proc / 'cmdline').read_bytes().split(b'\0')
    groups = (proc / 'cgroup').read_text().splitlines()
    exe = (proc / 'exe').resolve().name
    server = ((exe == 'Xephyr' and b'Infotainment Lab | Center' in args)
              or (exe == 'Xvfb' and config.get('display_backend') == 'xvfb'
                  and pid == config.get('center_server_pid')))
    if (proc.stat().st_uid != os.getuid() or not server or args[1:2] != [display.encode()]
            or not any(group.endswith('/' + UNIT) for group in groups)):
        raise RuntimeError('The display is not the lab center.')
    return display, lock, pid


class CenterInput:
    touch = None
    primary = None

    def __init__(self, display):
        self.display = display
        self.center = None
        self.x = ct.CDLL('libX11.so.6')
        self.test = ct.CDLL('libXtst.so.6')
        ptr = ct.c_void_p
        self.x.XOpenDisplay.argtypes = [ct.c_char_p]
        self.x.XOpenDisplay.restype = ptr
        self.x.XCloseDisplay.argtypes = self.x.XFlush.argtypes = [ptr]
        self.x.XGetInputFocus.argtypes = [ptr, ct.POINTER(ct.c_ulong), ct.POINTER(ct.c_int)]
        self.x.XDisplayWidth.argtypes = self.x.XDisplayHeight.argtypes = [ptr, ct.c_int]
        self.x.XKeysymToKeycode.argtypes = [ptr, ct.c_ulong]
        self.x.XKeysymToKeycode.restype = ct.c_ubyte
        self.x.XkbKeycodeToKeysym.argtypes = [ptr, ct.c_ubyte, ct.c_int, ct.c_int]
        self.x.XkbKeycodeToKeysym.restype = ct.c_ulong
        self.test.XTestFakeMotionEvent.argtypes = [ptr, ct.c_int, ct.c_int, ct.c_int, ct.c_ulong]
        self.test.XTestFakeButtonEvent.argtypes = [ptr, ct.c_uint, ct.c_int, ct.c_ulong]
        self.test.XTestFakeKeyEvent.argtypes = [ptr, ct.c_uint, ct.c_int, ct.c_ulong]
        self.handle = self.x.XOpenDisplay(display.encode('ascii'))
        if not self.handle:
            raise RuntimeError('Cannot open the lab center display.')
        self.size = (self.x.XDisplayWidth(self.handle, 0), self.x.XDisplayHeight(self.handle, 0))
        self.pressed = False

    def button(self, button, down):
        self.test.XTestFakeButtonEvent(self.handle, button, down, 0)

    def focus_center(self):
        # Xephyr has no window manager. An offscreen media window can take
        # focus at startup. QtCar forwards keys to the last touched browser.
        self.center = None
        try:
            output = subprocess.check_output(
                ['xdotool', 'search', '--onlyvisible', '--class', '^QtCar$',
                 'windowfocus', 'getwindowfocus'],
                env=dict(os.environ, DISPLAY=self.display), stderr=subprocess.DEVNULL, timeout=1)
            self.center = int(output)
        except (OSError, ValueError, subprocess.SubprocessError):
            pass  # Keep pointer input working during a display transition.

    def center_focused(self):
        window, revert = ct.c_ulong(), ct.c_int()
        self.x.XGetInputFocus(self.handle, ct.byref(window), ct.byref(revert))
        return window.value == self.center

    def key(self, symbol, modifiers):
        if modifiers & CTRL and 65 <= symbol <= 90:
            symbol += 32
        if not allowed_key(symbol, modifiers):
            return
        keycode = self.x.XKeysymToKeycode(self.handle, symbol)
        if not keycode:
            return
        # The same keycode can produce both '/' and '?'. Look up levels on
        # this nested display only. Never change the keyboard mapping.
        if symbol != self.x.XkbKeycodeToKeysym(self.handle, keycode, 0, 0):
            if symbol != self.x.XkbKeycodeToKeysym(self.handle, keycode, 0, 1):
                return
            modifiers |= SHIFT
        codes = [self.x.XKeysymToKeycode(self.handle, sym)
                 for bit, sym in MODIFIER_KEYS if modifiers & bit]
        if not all(codes):
            return
        pressed = []
        try:
            for code in (*codes, keycode):
                pressed.append(code)
                self.test.XTestFakeKeyEvent(self.handle, code, True, 0)
        finally:
            for code in reversed(pressed):
                self.test.XTestFakeKeyEvent(self.handle, code, False, 0)
            self.x.XFlush(self.handle)

    def send(self, line, size):
        fields = line.split()
        if fields and fields[0] in (b'touch', b'cancel'):
            try:
                points = parse_contacts(fields[1:], size) if fields[0] == b'touch' else None
            except ValueError:
                points = None
            if self.touch is not None:
                if points and not self.touch.slots:
                    if self.pressed:
                        self.button(1, False)
                        self.pressed = False
                        self.x.XFlush(self.handle)
                    if not self.center_focused():
                        self.focus_center()
                self.touch.send(points)
            elif not points or self.primary is not None and self.primary not in points:
                # Older display profiles retain the existing single-pointer path.
                if self.primary is not None:
                    self.button(1, False)
                    self.x.XFlush(self.handle)
                    self.primary, self.pressed = None, False
            else:
                action = 'down' if self.primary is None else 'move'
                if self.primary is None:
                    self.primary = next(iter(points))
                x, y = points[self.primary]
                self.send(f'{action} {x} {y}'.encode(), size)
            return
        if len(fields) == 3 and fields[0] == b'key':
            if (len(fields[1]) <= 5 and fields[1].isdigit()
                    and len(fields[2]) == 1 and fields[2].isdigit() and self.center_focused()):
                self.key(int(fields[1]), int(fields[2]))
            return
        if not fields or len(fields) != {b'down': 3, b'move': 3, b'up': 3, b'wheel': 4}.get(fields[0]):
            return
        if self.touch is not None and self.touch.slots:
            return
        try:
            x, y, *delta = map(int, fields[1:])
        except ValueError:
            return
        x = min(max(x, 0), size[0] - 1)
        y = min(max(y, 0), size[1] - 1)
        if fields[0] == b'down' and not self.center_focused():
            self.focus_center()
        self.test.XTestFakeMotionEvent(self.handle, 0, x, y, 0)
        if fields[0] in (b'down', b'up'):
            pressed = fields[0] == b'down'
            if pressed != self.pressed:
                self.button(1, pressed)
                self.pressed = pressed
        elif delta:
            button = 4 if delta[0] > 0 else 5
            for _ in range(min(abs(delta[0]), 12)):
                self.button(button, True)
                self.button(button, False)
        self.x.XFlush(self.handle)

    def close(self):
        if self.touch is not None:
            self.touch.close()
        if self.pressed:
            self.button(1, False)
        self.x.XCloseDisplay(self.handle)


class Frames:
    """One shared XImage and one reusable TurboJPEG encoder per viewer."""
    def __init__(self, display, size, native):
        self.display, self.handle, self.fd = display, None, -1
        if not native:
            return
        try:
            lib = self.lib = ct.CDLL(str(DATA / 'session/native-capture.so'))
            lib.capture_open.argtypes = [ct.c_char_p, ct.c_int, ct.c_int]
            lib.capture_open.restype = ct.c_void_p
            lib.capture_jpeg.argtypes = [ct.c_void_p, ct.c_int, ct.POINTER(ct.c_void_p)]
            lib.capture_close.argtypes = [ct.c_void_p]
            lib.capture_close.restype = None
            self.handle = lib.capture_open(display.encode('ascii'), *size)
            if self.handle and hasattr(lib, 'capture_changed'):
                lib.capture_fd.argtypes = lib.capture_changed.argtypes = [ct.c_void_p]
                self.fd = lib.capture_fd(self.handle)
        except (OSError, AttributeError):
            pass

    def changed(self):
        return self.fd < 0 or self.lib.capture_changed(self.handle)

    def jpeg(self):
        if self.handle:
            data = ct.c_void_p()
            length = self.lib.capture_jpeg(self.handle, 88, ct.byref(data))
            if length > 0:
                return ct.string_at(data, length)
            self.close()
        image = ImageGrab.grab(xdisplay=self.display)
        jpeg = io.BytesIO()
        image.save(jpeg, 'JPEG', quality=88)
        return jpeg.getvalue()

    def close(self):
        if self.handle:
            self.lib.capture_close(self.handle)
            self.handle = None
            self.fd = -1


def stream():
    config = session_config()
    display, lock, pid = center_server(config)
    controls = CenterInput(display)
    if config.get('display_backend') == 'xvfb' and config.get('center', {}).get('target') == 'INFOZ':
        controls.touch = TouchStream(DATA / 'session')
    frames = Frames(display, controls.size, config.get('native_capture'))
    incoming = b''
    pending = None
    deadline = time.monotonic()
    last_frame = 0
    try:
        os.set_blocking(1, False)
        while True:
            # Bound buffering to one frame. Continue processing input while
            # the client is busy reading a previous frame from the pipe.
            now = time.monotonic()
            watch = [0]
            wait = 0.5 if pending is not None else max(0, deadline - now)
            if pending is None and now >= deadline:
                if int(lock.read_text()) != pid:
                    return
                if frames.changed() or now - last_frame >= 1:
                    interval = 1 / 60 if frames.handle else 1 / 15
                    deadline = max(deadline + interval, now + interval - 0.003)
                    last_frame = now
                    jpeg = frames.jpeg()
                    if int(lock.read_text()) != pid:
                        return
                    pending = memoryview(struct.pack('>I', len(jpeg)) + jpeg)
                else:
                    # Wait for a real X11 update. Never flood a static view
                    # with duplicate JPEGs or block incoming pointer events.
                    watch.append(frames.fd)
                wait = 0.5
            readable, writable, _ = select.select(watch, [1] if pending is not None else [], [], wait)
            if 0 in readable:
                chunk = os.read(0, 8192)
                if not chunk:
                    return
                *lines, incoming = (incoming + chunk).split(b'\n')
                if len(incoming) > 384:
                    raise ValueError('Invalid input command.')
                for line in lines:
                    if len(line) > 384:
                        raise ValueError('Invalid input command.')
                    metric = re.fullmatch(rb'paint (\d{1,4}) (\d{4,8})', line)
                    if metric:
                        count, ms = map(int, metric.groups())
                        if ms >= 3000:
                            atomic_json(DATA / 'session/viewer-stats.json', dict(
                                pid=pid, fps=round(count * 1000 / ms, 2), updated_at=time.time(),
                                size=controls.size, shared_memory=bool(frames.handle),
                                damage=frames.fd >= 0))
                    else:
                        controls.send(line, controls.size)
            if writable:
                pending = pending[os.write(1, pending):] or None
    finally:
        frames.close()
        controls.close()


if __name__ == '__main__':
    signal.signal(signal.SIGTERM, signal.default_int_handler)
    try:
        stream()
    except (BrokenPipeError, KeyboardInterrupt):
        pass
    except (OSError, RuntimeError, ValueError) as exc:
        sys.exit(f'Center display: {exc}')
