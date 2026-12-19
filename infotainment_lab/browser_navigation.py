"""Deliver QtCar's startup URL and touchscreen input to a lab Chromium window."""
from contextlib import suppress
import json
import os
from pathlib import Path
import socket
import stat
import sys
import threading
import time

if __package__:
    from .browser import browser_url
else:
    from browser import browser_url


def startup_request(path):
    """Never replay an old policy after a restart or load non-web URLs."""
    try:
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_size > 65536:
            return None
        policy = json.loads(path.read_text(encoding='utf-8'))
        if not isinstance(policy, dict) or policy.get('RestoreOnStartup') != 4:
            return None
        targets = policy.get('RestoreOnStartupURLs')
        if not isinstance(targets, list) or not targets or not isinstance(targets[0], str):
            return None
        return info.st_mtime_ns, browser_url(targets[0])
    except (OSError, ValueError):
        return None


class _WholeGestureEndOnly(ValueError):
    """The Chromium synthetic pointer backend releases missing IDs on move."""


_PIPE_ERRORS = (OSError, ValueError, KeyError, TypeError)


class Navigation:
    """Single private pipe per Chromium process. No listener or external API."""
    def __init__(self, instance):
        self.policy = Path('/run/chromium/policies') / instance / '10-homepage.json'
        self.since = time.time_ns()
        self.channel = None
        self.seq = 0
        self.buffer = b''
        # One reader per pipe. Keep an entire input frame atomic with respect
        # to navigation and browser replacement.
        self._lock = threading.RLock()
        self._session = None
        self._contacts = {}
        self._wait_release = False
        self._release_on_move = False

    def start(self, argv, **options):
        import subprocess
        # Keep the firmware's native libraries out of the Python launcher.
        env = options['env'] = options['env'].copy()
        for key in ('LD_PRELOAD', 'LD_LIBRARY_PATH'):
            if key in env:
                env['BROWSER_' + key] = env.pop(key)
        with self._lock:
            self.close()
            self._release_on_move = False
            parent, child = socket.socketpair()
            try:
                with child:
                    process = subprocess.Popen(
                        [sys.executable, __file__, str(child.fileno()), *argv],
                        pass_fds=(child.fileno(),), **options)
            except BaseException:
                parent.close()
                raise
            self.channel = parent
            return process

    def close(self):
        with self._lock:
            self._cancel_active()
            if self.channel:
                self.channel.close()
                self.channel = None
            self.buffer = b''

    def _call(self, method, params, session=None):
        self.seq += 1
        command = dict(id=self.seq, method=method, params=params)
        if session:
            command['sessionId'] = session
        self.channel.settimeout(1.5)
        self.channel.sendall(json.dumps(command).encode() + b'\0')
        end = time.monotonic() + 1.5
        while time.monotonic() < end:
            if b'\0' not in self.buffer:
                data = self.channel.recv(65536)
                if not data or len(self.buffer) > 1048576:
                    raise OSError('Browser navigation pipe unavailable')
                self.buffer += data
                continue
            line, self.buffer = self.buffer.split(b'\0', 1)
            reply = json.loads(line)
            if not isinstance(reply, dict):
                raise ValueError('Invalid browser response')
            if reply.get('id') == self.seq:
                if 'error' in reply:
                    if (method == 'Input.dispatchTouchEvent' and params['type'] == 'touchEnd'
                            and 'TouchEnd and TouchCancel must not have any touch points' in str(reply['error'])):
                        raise _WholeGestureEndOnly()
                    raise ValueError('Browser did not accept the request')
                return reply['result']
        raise TimeoutError('Browser navigation timed out')

    def _attach_page(self):
        # Target the lab browser's page, never a background service.
        tabs = self._call('Target.getTargets', {})['targetInfos']
        page = next((t for t in tabs if t['type'] == 'page'), None)
        if page:
            return self._call('Target.attachToTarget',
                              {'targetId': page['targetId'], 'flatten': True})['sessionId']

    def _dispatch(self, event, points=()):
        self._call('Input.dispatchTouchEvent', {'type': event, 'touchPoints': list(points)}, self._session)

    def _detach(self):
        session, self._session = self._session, None
        self._contacts = {}
        if session:
            with suppress(*_PIPE_ERRORS):
                self._call('Target.detachFromTarget', {'sessionId': session})

    def _cancel_active(self):
        if self._session:
            self._wait_release = True
            with suppress(*_PIPE_ERRORS):
                self._dispatch('touchCancel')
            self._detach()

    def touch(self, points):
        """Submit all pressed contacts in viewport pixels. {} ends, None cancels."""
        with self._lock:
            if points is None or (isinstance(points, dict) and not points):
                self._wait_release = False
                if not self._session:
                    return True
                try:
                    self._dispatch('touchCancel' if points is None else 'touchEnd')
                    return True
                except _PIPE_ERRORS:
                    return False
                finally:
                    self._detach()
            if self._wait_release:
                return False
            try:
                if not self.channel or not isinstance(points, dict) or len(points) > 10:
                    raise ValueError('Unavailable browser or invalid touch frame')
                # Chromium needs small, stable IDs. Keep newly allocated IDs
                # distinct from contacts lifted in this very frame.
                old = self._contacts
                used = {p['id'] for p in old.values()}
                slots = (i for i in range(20) if i not in used)
                active = {}
                for finger, (x, y) in points.items():
                    if (type(finger) is not int or not 0 <= finger <= 0x7fffffff
                            or type(x) is not int or type(y) is not int):
                        raise ValueError('Invalid touchscreen contact')
                    slot = old[finger]['id'] if finger in old else next(slots)
                    active[finger] = dict(id=slot, x=x, y=y)
                if not self._session:
                    self._session = self._attach_page()
                    if not self._session:
                        raise ValueError('Browser page unavailable')
                if old and old.keys().isdisjoint(active):
                    self._dispatch('touchEnd')
                    old = {}
                # WebTouchEvent accepts the lifted IDs. SyntheticPointerActions
                # instead uses the complete remaining set on the next move.
                removed = old.keys() - active.keys()
                if removed and not self._release_on_move:
                    try:
                        self._dispatch('touchEnd', (old[i] for i in sorted(removed)))
                    except _WholeGestureEndOnly:
                        self._release_on_move = True
                if ((removed and self._release_on_move)
                        or any(old.get(i) != point for i, point in active.items())):
                    self._dispatch('touchMove' if old else 'touchStart', active.values())
                self._contacts = active
                return True
            except _PIPE_ERRORS:
                self._cancel_active()
                self._wait_release = True
                return False

    def poll(self):
        with self._lock:
            return self._poll()

    def _poll(self):
        request = startup_request(self.policy)
        if not request or request[0] <= self.since or not self.channel:
            return
        stamp, url = request
        try:
            self._cancel_active()
            session = self._attach_page()
            if not session:
                return
            try:
                result = self._call('Page.navigate', {'url': url}, session)
                self.since = stamp
                return 'failed' if result.get('errorText') else 'sent'
            finally:
                self._call('Target.detachFromTarget', {'sessionId': session})
        except _PIPE_ERRORS:
            self.since = stamp
            return 'unavailable'


if __name__ == '__main__':
    # Set up Chromium's inherited input/output descriptors in the child only.
    fd = int(sys.argv[1])
    for dest in (3, 4):
        os.dup2(fd, dest)
        os.set_inheritable(dest, True)
    if fd not in (3, 4):
        os.close(fd)
    for key in ('LD_PRELOAD', 'LD_LIBRARY_PATH'):
        if 'BROWSER_' + key in os.environ:
            os.environ[key] = os.environ.pop('BROWSER_' + key)
    os.execv(sys.argv[2], [sys.argv[2], '--remote-debugging-pipe', *sys.argv[3:]])
