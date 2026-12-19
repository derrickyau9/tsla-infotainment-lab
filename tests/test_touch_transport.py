"""Exercise the desktop touch protocol on real private Unix sockets."""
import socket
import sys
from unittest.mock import Mock, call

import pytest

from infotainment_lab.touch_transport import (
    FRAME, WEB_FRAME, TouchStream, browser_frames, listener, parse_contacts,
)


def test_large_host_ids_and_frame_bounds():
    assert parse_contacts(b'2147483647 1407 791 0 0 0'.split(), (1408, 792)) == {
        2147483647: (1407, 791), 0: (0, 0)}
    for packet in (b'33 1', b'0 2 3 0 1 2', b'0 -1 0', b'1 1408 0', b'0 0 792',
                   b'2147483648 5 8', b'0 0 0 ' * 11, b'0 @ 6'):
        with pytest.raises(ValueError):
            parse_contacts(packet.split(), (1408, 792))


linux = pytest.mark.skipif(sys.platform != 'linux', reason='Private Linux display sockets')


@linux
def test_slots_stay_stable_on_reorder_replacement_and_cancel(tmp_path):
    with listener(tmp_path) as server:
        assert (tmp_path / 'center-touch.sock').stat().st_mode & 0o777 == 0o600
        stream = TouchStream(tmp_path)
        stream.send({991: (30, 50), 21: (70, 15)})
        client, _ = server.accept()
        with client:
            client.settimeout(.3)
            def frame():
                return FRAME.unpack(client.recv(128))[:5]
            assert frame() == (3, 30, 50, 70, 15)
            stream.send({21: (16, 9), 991: (59, 99)})
            assert frame() == (3, 59, 99, 16, 9)
            stream.send({21: (17, 8), 44: (100, 120)})
            assert frame() == (2, 0, 0, 17, 8)
            assert frame() == (3, 100, 120, 17, 8)
            stream.send({})
            assert frame() == (0, 0, 0, 0, 0)
            stream.send({i: (i, 10+i) for i in range(10)})
            assert frame() == (1023, 0, 10, 1, 11)
            stream.close()
            assert frame() == (-1, 0, 0, 0, 0)
            assert not client.recv(1)


@linux
def test_disconnected_stream_waits_for_a_fresh_gesture(tmp_path):
    stream = TouchStream(tmp_path)
    stream.send({19: (30, 45)})
    assert stream.blocked
    with listener(tmp_path) as server:
        stream.send({19: (30, 55)})
        assert not stream.slots
        stream.send({})
        stream.send({21: (11, 44)})
        client, _ = server.accept()
        with client:
            assert FRAME.unpack(client.recv(128))[:3] == (1, 11, 44)
            stream.close()


@linux
def test_web_frames_deliver_only_to_the_selected_surface_and_cancel_on_eof():
    incoming, producer = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
    media, page = Mock(), Mock()
    with producer:
        producer.send(b'incomplete')
        for mode, mask in ((5, 1), (1, 1), (3, 1024), (3, 513), (3, 512), (3, 0), (0, 1)):
            producer.send(WEB_FRAME.pack(mode, mask, *range(20)))
    browser_frames(incoming, {'media': media, 'browser': page})
    assert media.touch.call_args_list == [call({0: (0, 1), 9: (18, 19)}),
                                          call({9: (18, 19)}), call({}), call(None)]
    assert page.touch.call_args_list == [call({0: (0, 1)}), call(None)]


@linux
def test_touch_listener_preserves_an_unexpected_file(tmp_path):
    endpoint = tmp_path / 'center-touch.sock'
    endpoint.write_text('keep')
    with pytest.raises(RuntimeError):
        listener(tmp_path)
    assert endpoint.read_text() == 'keep'
