"""The private Chromium pipe and the ephemeral QtCar homepage policy."""
import json
import os
import threading
from unittest.mock import Mock, call

import pytest

from infotainment_lab.browser_navigation import Navigation, startup_request


pytestmark = pytest.mark.skipif(os.name != 'posix', reason='Linux browser worker')


def policy(url):
    return json.dumps({'RestoreOnStartup': 4, 'RestoreOnStartupURLs': [url]})


@pytest.mark.parametrize('content', [
    '{', '[]', '{"RestoreOnStartup": 5}', policy(123), policy('file:///tmp/test'),
    policy('javascript:void(0)'), policy('https://user:passwd@example.com/'),
    policy('http://example.com/\nnext'),
    pytest.param(' ' * 65537 + policy('https://example.com/'), id='oversized-policy'),
])
def test_invalid_policy_ignored(tmp_path, content):
    path = tmp_path / 'policy.json'
    path.write_text(content)
    assert startup_request(path) is None


def test_no_policy_symlink_followed(tmp_path):
    path = tmp_path / 'policy.json'
    path.write_text(policy('https://example.com/'))
    link = tmp_path / 'link'
    link.symlink_to(path)
    assert startup_request(link) is None


def test_each_new_request_reaches_a_page_once(tmp_path):
    nav = Navigation('chromium')
    nav.channel = Mock()
    nav.policy = tmp_path / 'policy.json'
    url = 'https://example.com/path?query=1'
    nav.policy.write_text(policy(url))
    stamp = nav.policy.stat().st_mtime_ns
    nav.since = stamp
    assert nav.poll() is None
    nav.channel.sendall.assert_not_called()
    nav.since = stamp - 1
    targets = [{'type': 'service_worker', 'targetId': 'worker'}, {'type': 'page', 'targetId': 'page'}]
    nav._call = Mock(side_effect=[{'targetInfos': targets}, {'sessionId': 'tab'}, {}, {}])
    assert nav.poll() == 'sent'
    assert nav.poll() is None
    assert nav._call.call_args_list == [
        call('Target.getTargets', {}),
        call('Target.attachToTarget', {'targetId': 'page', 'flatten': True}),
        call('Page.navigate', {'url': url}, 'tab'),
        call('Target.detachFromTarget', {'sessionId': 'tab'}),
    ]


def test_pipe_can_receive_split_packets_and_unsolicited_events():
    nav = Navigation('chromium')
    nav.channel = Mock()
    nav.channel.recv.side_effect = [
        b'{"method":"event"}\0{"id":1,"res', b'ult":{"ok":true}}\0{"id":2,"result":{}}\0']
    assert nav._call('Target.getTargets', {}) == {'ok': True}
    assert nav._call('Target.getTargets', {}) == {}
    assert nav.channel.recv.call_count == 2


@pytest.fixture
def browser():
    """A synchronous pipe stub that also exercises JSON framing and replies."""
    nav = Navigation('chromium')
    nav.channel = Mock()
    requests = []
    answers = {
        'Target.getTargets': {'targetInfos': [{'type': 'page', 'targetId': 'p'}]},
        'Target.attachToTarget': {'sessionId': 'tab'},
    }

    def respond(data):
        assert data[-1:] == b'\0'
        req = json.loads(data[:-1])
        requests.append(req)
        result = answers.get(req['method'], {})
        if callable(result):
            result = result(req['params'])
        reply = {'error': result} if 'code' in result else {'result': result}
        nav.channel.recv.return_value = json.dumps(dict(id=req['id'], **reply)).encode() + b'\0'

    nav.channel.sendall.side_effect = respond
    return nav, requests, answers


def touches(requests):
    return [(r['params']['type'], [(p['id'], p['x'], p['y']) for p in r['params']['touchPoints']])
            for r in requests if r['method'] == 'Input.dispatchTouchEvent' and r['sessionId'] == 'tab']


def test_two_finger_drag_reorder_and_independent_release(browser):
    nav, requests, _ = browser
    assert nav.touch({300: (30, 40)})
    assert nav.touch({300: (30, 40), 900: (70, 40)})
    assert nav.touch({900: (85, 50), 300: (10, 30)})
    assert nav.touch({300: (10, 30), 900: (85, 50)})  # Stationary contacts.
    assert nav.touch({900: (85, 50)})
    assert nav.touch({900: (90, 55)})
    assert nav.touch({})
    assert nav.touch(None)
    assert touches(requests) == [
        ('touchStart', [(0, 30, 40)]),
        ('touchMove', [(0, 30, 40), (1, 70, 40)]),
        ('touchMove', [(1, 85, 50), (0, 10, 30)]),
        ('touchEnd', [(0, 10, 30)]),
        ('touchMove', [(1, 90, 55)]),
        ('touchEnd', []),
    ]
    assert [r['method'] for r in requests if r['method'].startswith('Target.')] == [
        'Target.getTargets', 'Target.attachToTarget', 'Target.detachFromTarget']


def test_synthetic_pointer_backend_uses_remaining_ids_on_move(browser):
    nav, requests, answers = browser

    def dispatch(params):
        if params['type'] == 'touchEnd' and params['touchPoints']:
            return {'code': -32602, 'message': 'TouchEnd and TouchCancel must not have any touch points.'}
        return {}

    answers['Input.dispatchTouchEvent'] = dispatch
    assert nav.touch({i: (i, 0) for i in range(10)})
    assert nav.touch({4: (4, 0), 5: (5, 0)})
    assert nav.touch({4: (4, 0), 11: (7, 0)})
    assert nav.touch(None)
    events = touches(requests)
    assert [kind for kind, points in events] == ['touchStart', 'touchEnd', 'touchMove', 'touchMove', 'touchCancel']
    assert events[2][1] == [(4, 4, 0), (5, 5, 0)]
    assert events[3][1] == [(4, 4, 0), (0, 7, 0)]


def test_disjoint_contacts_begin_a_new_gesture(browser):
    nav, requests, _ = browser
    assert nav.touch({0: (4, 0)})
    assert nav.touch({1: (4, 0)})
    assert nav.touch({})
    assert [kind for kind, _ in touches(requests)] == ['touchStart', 'touchEnd', 'touchStart', 'touchEnd']


def test_close_cancels_contacts_and_blocks_held_fingers_after_restart(browser):
    nav, requests, _ = browser
    channel = nav.channel
    assert nav.touch({5: (3, 4)})
    nav.close()
    assert touches(requests)[-1] == ('touchCancel', [])
    assert requests[-1]['method'] == 'Target.detachFromTarget'
    channel.close.assert_called_once()
    nav.channel = channel
    assert not nav.touch({5: (4, 5)})
    assert nav.touch({})
    assert nav.touch({7: (3, 4)})
    assert touches(requests)[-1] == ('touchStart', [(0, 3, 4)])


@pytest.mark.parametrize('invalid', [[], {-1: (1, 2)}, {1: (0, '1')}, {i: (0, 0) for i in range(11)}])
def test_malformed_frames_cancel_the_entire_gesture(browser, invalid):
    nav, requests, _ = browser
    assert nav.touch({10: (1, 3)})
    assert not nav.touch(invalid)
    assert not nav.touch({10: (1, 4)})
    assert touches(requests) == [('touchStart', [(0, 1, 3)]), ('touchCancel', [])]


def test_touch_pipe_error_drops_held_contacts_until_release(browser):
    nav, requests, _ = browser
    assert nav.touch({2: (12, 13)})
    nav.channel.sendall.side_effect = BrokenPipeError()
    assert not nav.touch({2: (13, 14)})
    assert not nav.touch({2: (14, 15)})
    assert nav.touch(None)
    assert len(touches(requests)) == 1
    assert nav._session is None and not nav._contacts


def test_navigation_cancels_after_in_flight_start_and_does_not_replay_drag(browser, tmp_path):
    nav, requests, answers = browser
    nav.policy = tmp_path / 'policy.json'
    nav.policy.write_text(policy('https://example.com/'))
    nav.since = 0
    entered, poll_started = threading.Event(), threading.Event()

    def dispatch(params):
        if params['type'] == 'touchStart':
            entered.set()
            assert poll_started.wait(2)
        return {}

    answers['Input.dispatchTouchEvent'] = dispatch
    result = []
    thread = threading.Thread(target=lambda: result.append(nav.touch({1: (1, 1)})))
    thread.start()
    assert entered.wait(2)
    poll_started.set()
    assert nav.poll() == 'sent'
    thread.join(2)
    assert result == [True]
    assert not nav.touch({1: (1, 5)})
    assert touches(requests) == [('touchStart', [(0, 1, 1)]), ('touchCancel', [])]
    assert [r['method'] for r in requests[4:]] == [
        'Target.detachFromTarget', 'Target.getTargets', 'Target.attachToTarget', 'Page.navigate',
        'Target.detachFromTarget']
