"""Contact frames for the private desktop display. No system input devices."""
import os
import socket
import stat
import struct


CONTACTS = 10
FRAME = struct.Struct('=i20i')  # bit mask, then ten (x, y) pairs in display pixels
WEB_FRAME = struct.Struct('=ii20i')
WEB_MODES = ('browser', 'card', 'theater', 'media')


def listener(state):
    path = state / 'center-touch.sock'
    try:
        info = path.lstat()
    except FileNotFoundError:
        pass
    else:
        if not stat.S_ISSOCK(info.st_mode) or info.st_uid != os.getuid():
            raise RuntimeError('Unexpected file at the center touch socket path.')
        path.unlink()
    server = socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET)
    try:
        server.bind(str(path))
        path.chmod(0o600)
        server.listen(1)
        server.setblocking(False)
        return server
    except BaseException:
        server.close()
        raise


def parse_contacts(fields, size):
    """Validate a whole snapshot before changing any contact."""
    if len(fields) % 3 or len(fields) > 3 * CONTACTS:
        raise ValueError('Invalid contact count')
    points = {}
    for i in range(0, len(fields), 3):
        triple = fields[i:i+3]
        if any(len(v) > 10 or not v.isdigit() for v in triple):
            raise ValueError('Invalid contact')
        ident, x, y = map(int, triple)
        if ident in points or ident > 0x7fffffff or x >= size[0] or y >= size[1]:
            raise ValueError('Invalid contact ID or coordinates')
        points[ident] = (x, y)
    return points


class TouchStream:
    """Retain finger identity when Qt reorders points or a finger is lifted."""
    def __init__(self, state):
        self.path = str(state / 'center-touch.sock')
        self.channel = None
        self.slots = {}
        self.blocked = False

    def _write(self, mask, coords):
        packet = FRAME.pack(mask, *coords)
        if self.channel.send(packet) != len(packet):
            raise OSError('Incomplete center touch frame')

    def send(self, points):
        if self.blocked:
            self.blocked = bool(points)
            return
        if points is None:
            self.close()
            return
        if not points and not self.slots:
            return
        try:
            if self.channel is None:
                self.channel = socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET)
                self.channel.settimeout(.1)
                self.channel.connect(self.path)
            keep = {i: slot for i, slot in self.slots.items() if i in points}
            mask, coords = 0, [0] * (CONTACTS * 2)
            for i, slot in keep.items():
                mask |= 1 << slot
                coords[slot*2:slot*2+2] = points[i]
            # A replacement in the same snapshot needs an explicit up before
            # a new finger can take over that slot.
            if len(keep) < len(self.slots) and len(keep) < len(points):
                self._write(mask, coords)
            for i in points:
                if i not in keep:
                    slot = next(n for n in range(CONTACTS) if not mask & (1 << n))
                    keep[i] = slot
                    mask |= 1 << slot
                    coords[slot*2:slot*2+2] = points[i]
            self._write(mask, coords)
            self.slots = keep
        except OSError:
            self.close()
            self.blocked = bool(points)

    def close(self):
        if self.channel:
            try:
                if self.slots:
                    self._write(-1, [0] * (CONTACTS * 2))
            except OSError:
                pass  # The receiver also cancels on EOF.
            self.channel.close()
            self.channel = None
        self.slots.clear()


def browser_frames(channel, navigation):
    """Only the center process can write to this inherited socket pair."""
    with channel:
        try:
            while data := channel.recv(WEB_FRAME.size + 1):
                if len(data) != WEB_FRAME.size:
                    continue
                mode, mask, *xy = WEB_FRAME.unpack(data)
                if not 0 <= mode < len(WEB_MODES) or not -1 <= mask < 1 << CONTACTS:
                    continue
                target = navigation.get(WEB_MODES[mode])
                if target:
                    points = {i: (xy[i*2], xy[i*2+1]) for i in range(CONTACTS) if mask & (1 << i)}
                    target.touch(None if mask == -1 else points)
        finally:
            for target in navigation.values():
                target.touch(None)
