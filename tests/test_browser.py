from pathlib import Path
import pytest
from infotainment_lab.browser import MODES, browser_arguments, browser_url, media_browser_arguments, media_health, media_server_arguments


@pytest.mark.parametrize('extra_ports', [False, True])
def test_media_server_uses_only_options_exposed_by_its_firmware(tmp_path, extra_ports):
    help_text = 'Usage:\n  -bind string\n  -port int\n  -dir string\n  -firmware_version string\n'
    if extra_ports:
        help_text += '  -secondary_port int\n  -tertiary_port int\n'
    args = media_server_arguments(tmp_path, '2026.8.3', help_text)
    assert '-bind=127.0.0.1' in args
    assert '-port=9000' in args
    assert '-firmware_version=2026.8.3' in args
    assert f'-dir={tmp_path / "opt/media-webapp"}' in args
    assert ('-secondary_port=9007' in args) is extra_ports
    assert ('-tertiary_port=9009' in args) is extra_ports


def test_unrecognized_media_help_cannot_drop_local_bind_option(tmp_path):
    with pytest.raises(ValueError, match='launch options'):
        media_server_arguments(tmp_path, '2026.8.3', 'error loading the media server')


def test_media_health_distinguishes_live_processes_from_rejected_native_transport():
    components = {n: 'running' for n in ('spotify', 'media-adapter', 'media-webapp', 'chromium-media')}
    assert media_health(components, '')['state'] == 'services-running'
    unrelated = '[VehicleDataListener] ERROR [PEERSEC] Incorrect security profile'
    assert media_health(components, unrelated)['state'] == 'services-running'
    failure = '[SpotifyServerDataListener] ERROR [PEERSEC] Incorrect security profile. private-log-text'
    result = media_health(components, failure)
    assert result == {'state': 'peer-profile-rejected', 'services': ['SpotifyServerDataListener']}
    assert media_health(components | {'spotify': 'exited'}, failure)['state'] == 'waiting-services'
    assert media_health({}, failure)['state'] == 'disabled'


def test_all_browser_instances_have_distinct_profiles_and_bus_names(tmp_path):
    profiles, names = [], []
    for mode in MODES:
        argv = browser_arguments(tmp_path / 'firmware', tmp_path / 'state', tmp_path / 'runtime', mode)
        profiles.append(next(a for a in argv if a.startswith('--user-data-dir=')))
        names.append(next(a for a in argv if a.startswith('--tesla-dbus-service-name=')))
        assert argv[-1] == (tmp_path / 'runtime/welcome.html').as_uri()
    assert len(set(profiles)) == len(set(names)) == 3


@pytest.mark.parametrize('value', ['file:///private/file', 'javascript:alert(1)', 'https://', '',
                                  'https://user:password@example.com/', 'https://example.com/\nheader'])
def test_browser_address_rejects_non_website_input(value):
    with pytest.raises(ValueError): browser_url(value)


def test_browser_preserves_normal_website_path_and_query():
    assert browser_url(' https://example.com/a?q=hello%20world ') == 'https://example.com/a?q=hello%20world'


def test_media_window_uses_its_own_profile_and_only_maps_local_firmware_services(tmp_path):
    args = media_browser_arguments(tmp_path / 'fw', tmp_path / 'state', tmp_path / 'runtime')
    assert '--tesla-dbus-service-name=com.tesla.ChromiumApp' in args
    assert '--keyboard-app-name=ChromiumApp' in args
    assert any('chromium-media-profile' in item for item in args)
    resolver = next(item for item in args if item.startswith('--host-resolver-rules='))
    assert resolver.count('127.0.0.1') == 2
    assert 'spotify.com' not in resolver and '*' not in resolver
    assert '--disable-web-security' not in args
    assert '--disable-cors-preflight' not in args
    assert '--ignore-certificate-errors' not in args
    assert '--unsafely-treat-insecure-origin-as-secure=http://firmware-media.vn.teslamotors.com:9000' in args
    assert f'--policy-config-dir={tmp_path / "fw/etc/chromium/policies/chromium-app"}' in args
    normal = browser_arguments(tmp_path / 'fw', tmp_path / 'state', tmp_path / 'runtime', 'browser')
    assert not any('treat-insecure-origin' in value for value in normal)


@pytest.mark.parametrize('mode, service, title, instance, policy', [
    ('browser', 'Chromium', 'Chromium', 'chromium', 'chromium'),
    ('card', 'ChromiumCard', 'ChromiumCard', 'chromium-card', 'chromium-card'),
    ('theater', 'ChromiumFullscreen', 'Theater', 'chromium-fullscreen', 'chromium-fullscreen'),
    ('media', 'ChromiumApp', 'ChromiumApp', 'ChromiumApp', 'chromium-app'),
])
def test_infoz_browser_windows_and_policies(tmp_path, monkeypatch, mode, service, title, instance, policy):
    firmware = tmp_path / 'fw'
    bundled = firmware / 'etc/chromium/policies' / policy
    live = tmp_path / 'run/chromium/policies'
    bundled.mkdir(parents=True)
    (live / policy).mkdir(parents=True)
    # Exercise both policy roots without reading the host's live browser settings.
    monkeypatch.setattr('infotainment_lab.browser.Path',
                        lambda path: live if path == '/run/chromium/policies' else Path(path))
    paths = firmware, tmp_path / 'state', tmp_path / 'runtime'
    options = dict(canvas='2560x1440', version='2026.44.25')
    args = (media_browser_arguments(*paths, **options) if mode == 'media' else
            browser_arguments(*paths, mode, **options))
    assert '--window-size=2560,1440' in args
    assert f'--class=TeslaMCU2-{mode}' in args  # The input adapter matches this prefix.
    assert f'--window-title={title}' in args
    assert f'--app-window-name={instance}' in args
    assert f'--keyboard-app-name={instance}' in args
    assert f'--tesla-dbus-service-name=com.tesla.{service}' in args
    assert f'--tesla-dbus-object-path=/{service}' in args
    assert '--tesla-dbus-observe-loading' in args
    assert [a for a in args if a.startswith('--policy-config-dir=')] == [
        f'--policy-config-dir={bundled},{live / policy}']
    for flag in ('--tesla-dbus-observe-navigation', '--disable-location-bar',
                 '--disable-status-bubble', '--disable-toolbar', '--disable-tab-strip'):
        assert (flag in args) == (mode in ('theater', 'media'))
    suffix = {'theater': 'Tesla', 'media': 'TeslaMusic'}.get(mode)
    assert [a for a in args if a.startswith('--user-agent-suffix=')] == (
        [f'--user-agent-suffix= {suffix}/2026.44.25'] if suffix else [])


def test_live_policy_symlink_is_ignored(tmp_path, monkeypatch):
    bundled = tmp_path / 'etc/chromium/policies/chromium-card'
    bundled.mkdir(parents=True)
    live = tmp_path / 'policies'
    live.mkdir()
    try:
        (live / 'chromium-card').symlink_to(bundled, target_is_directory=True)
    except OSError:
        pytest.skip('Directory symlinks are unavailable on this host.')
    monkeypatch.setattr('infotainment_lab.browser.Path',
                        lambda path: live if path == '/run/chromium/policies' else Path(path))
    args = browser_arguments(tmp_path, tmp_path, tmp_path, 'card')
    assert [a for a in args if a.startswith('--policy-config-dir=')] == [
        f'--policy-config-dir={bundled}']


@pytest.mark.parametrize('release, expected', [
    ('develop-2026.44.25-122631-a4c954a840\n', 'develop-2026.44.25-122631-a4c954a840'),
    ('invalid release\n', '2026.44.25'),
    ('', '2026.44.25'),
])
def test_media_version_uses_valid_product_release_only(tmp_path, release, expected):
    (tmp_path / 'etc').mkdir()
    (tmp_path / 'etc/product-release').write_text(release, encoding='ascii')
    args = media_browser_arguments(tmp_path, tmp_path, tmp_path, version='2026.44.25')
    assert f'--user-agent-suffix= TeslaMusic/{expected}' in args


@pytest.mark.parametrize('canvas', ['0x1440', '2560,1440', '2560x1440 --extra', ''])
def test_browser_rejects_invalid_canvas(tmp_path, canvas):
    with pytest.raises(ValueError, match='canvas'):
        browser_arguments(tmp_path, tmp_path, tmp_path, 'browser', canvas=canvas)


@pytest.mark.parametrize('infoz_ct, platform, chassis', [
    (True, 'amd', 'ct'), (False, 'intel', 'mx'),
])
def test_media_server_platform_matches_firmware(tmp_path, infoz_ct, platform, chassis):
    help_text = ('Usage:\n  -bind string\n  -port int\n  -dir string\n  -firmware_version string\n'
                 '  -platform_type string\n  -chassis_type string\n')
    args = media_server_arguments(tmp_path, '2026.44.25', help_text, infoz_ct=infoz_ct)
    assert f'-platform_type={platform}' in args
    assert f'-chassis_type={chassis}' in args
    assert '-firmware_version=2026.44.25' in args
    assert '-bind=127.0.0.1' in args
