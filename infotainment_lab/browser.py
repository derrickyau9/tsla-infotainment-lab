"""Profiles for the firmware's ordinary desktop Chromium instances."""
from pathlib import Path
import re
from urllib.parse import urlsplit

MODES = {
    'browser': ('Chromium', 'Chromium', 'chromium'),
    'card': ('ChromiumCard', 'ChromiumCard', 'chromium-card'),
    'theater': ('ChromiumFullscreen', 'Theater', 'chromium-fullscreen'),
}


def media_server_arguments(firmware: Path, version: str, help_text: str, *, infoz_ct=False) -> list[str]:
    """Use the media server's own CLI contract across firmware generations."""
    supported = set(re.findall(r'^\s+-(\w+)(?:\s|$)', help_text, re.MULTILINE))
    required = {'bind', 'port', 'dir'}
    if not required <= supported:
        raise ValueError('Could not identify the media server launch options in this firmware.')
    options = {
        'bind': '127.0.0.1', 'port': '9000', 'secondary_port': '9007', 'tertiary_port': '9009',
        'platform_type': 'amd' if infoz_ct else 'intel', 'chassis_type': 'ct' if infoz_ct else 'mx',
        'firmware_version': version,
        'cache_exp_secs': '900', 'oauth_reverse_proxy': 'https://activate.apple.com/',
        'qq_music_api_reverse_proxy': 'https://qplaycloud.y.qq.com/rpc_proxy/fcgi-bin/music_open_api.fcg',
        'qq_music_report_reverse_proxy': 'https://stat.y.qq.com/open/fcgi-bin/music_monitor_api.fcg',
        'dir': str(firmware / 'opt/media-webapp'),
    }
    return [str(firmware / 'usr/bin/media-webapp-server'),
            *(f'-{key}={value}' for key, value in options.items() if key in supported)]


def media_health(components, center_log):
    required = ('spotify', 'media-adapter', 'media-webapp', 'chromium-media')
    if not any(name in components for name in required):
        return {'state': 'disabled'}
    missing = [name for name in required if components.get(name) != 'running']
    if missing:
        return {'state': 'waiting-services', 'services': missing}
    peers = ('SpotifyServerDataListener', 'ChromiumAdapterServiceDataListener')
    rejected = sorted({peer for line in center_log.splitlines()
                       if '[PEERSEC] Incorrect security profile' in line
                       for peer in peers if '[' + peer + ']' in line})
    if rejected:
        return {'state': 'peer-profile-rejected', 'services': rejected}
    # Running processes alone do not establish native readiness or playback.
    return {'state': 'services-running'}


def browser_url(value: str) -> str:
    value = value.strip()
    if not value or len(value) > 8192 or any(ord(c) < 32 for c in value):
        raise ValueError('Enter a website URL.')
    parsed = urlsplit(value)
    if parsed.scheme not in ('https', 'http') or not parsed.hostname:
        raise ValueError('Use an http:// or https:// website address.')
    if parsed.username or parsed.password:
        raise ValueError('Use the website sign-in page instead of credentials in its URL.')
    return value


def browser_arguments(firmware: Path, state: Path, runtime: Path, mode: str, *,
                      canvas='1200x1920', version=None) -> list[str]:
    service, title, instance = ('ChromiumApp', 'ChromiumApp', 'ChromiumApp') if mode == 'media' else MODES[mode]
    profile = state / ('chromium-profile' if mode == 'browser' else 'chromium-' + mode + '-profile')
    if not re.fullmatch(r'[1-9]\d{1,4}x[1-9]\d{1,4}', canvas):
        raise ValueError('Invalid Chromium canvas size.')
    options = []
    if mode in ('theater', 'media'):
        options += ['--tesla-dbus-observe-navigation', '--disable-location-bar',
                    '--disable-status-bubble', '--disable-toolbar', '--disable-tab-strip']
    if mode == 'theater' and version:
        options.append(f'--user-agent-suffix= Tesla/{version}')
    policy_name = 'chromium-app' if mode == 'media' else instance
    policies = firmware / 'etc/chromium/policies' / policy_name
    live = Path('/run/chromium/policies') / policy_name
    paths = [str(policies)] if mode == 'media' or policies.is_dir() else []
    if policies.is_dir() and live.is_dir() and not live.is_symlink():
        paths.append(str(live))
    if paths:
        options.append('--policy-config-dir=' + ','.join(paths))
    return [str(firmware / 'usr/lib/tesla-chromium/tesla-chromium-main'),
            '--ozone-platform=x11', '--force-device-scale-factor=1', '--disable-setuid-sandbox',
            '--no-first-run', '--no-default-browser-check', '--disable-background-networking', '--disable-notifications',
            '--disable-crashpad-for-testing', '--disable-breakpad', '--disable-crash-reporter',
            '--enable-features=NetworkServiceInProcess2', '--disable-features=AudioServiceOutOfProcess',
            '--in-process-gpu', '--use-angle=gl', '--ignore-gpu-blocklist', '--alsa-output-device=browser',
            f'--user-data-dir={profile}', '--window-size=' + canvas.replace('x', ','), '--window-position=10000,0',
            f'--window-title={title}', f'--app-window-name={instance}', f'--keyboard-app-name={instance}',
            '--supports-active-window', f'--tesla-dbus-service-name=com.tesla.{service}',
            f'--tesla-dbus-interface-name=com.tesla.{service}', f'--tesla-dbus-object-path=/{service}',
            '--tesla-dbus-observe-loading', f'--class=TeslaMCU2-{mode}', '--enable-logging=stderr',
            *options, (runtime / 'welcome.html').as_uri()]


def media_browser_arguments(firmware: Path, state: Path, runtime: Path, *,
                            canvas='1200x1920', version=None) -> list[str]:
    argv = browser_arguments(firmware, state, runtime, 'media', canvas=canvas)
    release = firmware / 'etc/product-release'
    if release.is_file() and not release.is_symlink():
        with release.open('rb') as source:
            value = source.read(160).decode('ascii', 'ignore').strip()
        if re.fullmatch(r'[A-Za-z0-9_.+-]+', value):
            version = value
    # The firmware media app is served by our loopback-only local process.
    # Scope name resolution to this browser; do not change host DNS or hosts.
    argv[-1:] = ['--host-resolver-rules=MAP firmware-media.vn.teslamotors.com 127.0.0.1, MAP firmware-media-adapter.vn.teslamotors.com 127.0.0.1',
                 # Match the vendor's secure-context declaration for this one
                 # loopback media origin. EME needs a secure context even though
                 # the HTTP server itself is only listening on localhost.
                 '--unsafely-treat-insecure-origin-as-secure=http://firmware-media.vn.teslamotors.com:9000',
                 '--user-agent-suffix= TeslaMusic/' + (version or '2026.26.6.1'),
                 'http://firmware-media.vn.teslamotors.com:9000']
    return argv
