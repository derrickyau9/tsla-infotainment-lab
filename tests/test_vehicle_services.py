"""Contracts for local services and two-display reconciliation, without firmware."""
import pytest

from infotainment_lab.vehicle_services import (
    CAPABILITIES, FIELD_SPECS, DisplayWriter, PreferenceSync, VehicleServices,
    decode_value, display_values, speed_display_values,
    replay_location, equivalent, PREFERENCES, CENTER_CHANNELS, media_network_values,
    MEDIA_ADAPTER, SPOTIFY_SERVER, MediaResume, sync_media_browser,
)


@pytest.mark.parametrize("patch", [
    {"climate_on": "false"}, {"fan_speed": 2.5}, {"battery_percent": 101},
    {"driver_temp_c": float("nan")}, {"volume_pct": True},
    {"nav_destination": "two\nlines"}, {"latitude_deg": 37.5},
    {"latitude_deg": 91, "longitude_deg": 0}, {"can_bus": "can0"},
])
def test_rejects_invalid_or_nonlocal_model_fields(patch):
    with pytest.raises(ValueError):
        VehicleServices.parse(patch)


def test_complete_model_schema_roundtrip_and_partial_updates():
    initial = VehicleServices.parse({})
    assert set(initial.as_dict()) == set(FIELD_SPECS)
    assert initial.battery_percent == 50
    changed = initial.patched({"battery_percent": 73, "driver_temp_c": 23.5})
    assert changed.battery_percent == 73
    assert changed.driver_temp_c == 23.5
    assert changed.volume_pct == initial.volume_pct
    assert VehicleServices.parse(changed.as_dict()) == changed


def test_model_maps_only_display_telemetry_and_reports_unverified_domains():
    model = VehicleServices.parse({"charging": True, "charge_power_kw": 11,
                                   "battery_percent": 62, "volume_pct": 25,
                                   "latitude_deg": 37.5, "longitude_deg": -122.4,
                                   "heading_deg": 360, "passenger_door_open": True})
    values = display_values(model, 8)
    assert values["charge_power_kw"] == {"VAPI_chargerPower": 11.0}
    assert values["battery_percent"]["VAPI_batteryLevel"] == 62
    assert values["volume_pct"] == {"GUI_audioVolume": 2}
    assert values["latitude_deg"]["LOC_geoValidFix"] is True
    assert values["heading_deg"] == {"LOC_geoHdg": 0}
    assert values["driver_door_open"]["VAPI_driverDoorAlert"] is False
    assert values["passenger_door_open"]["VAPI_doorAlert"] is True
    assert values["headlights"]["LIGHT_headlightLeft"] == "Off"
    assert values["alarm_armed"]["VAPI_alarmStatus"] == "Disarmed"
    assert display_values(model.patched({"headlights": True}))["headlights"]["LIGHT_headlightLeft"] == "On"
    assert values["tire_fl_bar"] == {}
    assert CAPABILITIES["tires"]["mode"] == "local-model"
    assert not any(name.startswith(("DAS_", "AUTH_", "CAPI_"))
                   for group in values.values() for name in group)


def test_stopped_charging_and_disabled_gps_do_not_fake_active_sources():
    values = display_values(VehicleServices())
    assert values["charge_power_kw"]["VAPI_chargerPower"] == 0
    assert values["latitude_deg"] == {"LOC_geoValidFix": False}
    assert "LOC_geoLat" not in values["latitude_deg"]


def test_control_api_units_are_independent_of_native_display_units():
    metric = speed_display_values(100, "Kilometers")
    imperial = speed_display_values(100, "Miles")
    assert metric["VAPI_vehicleSpeed"] == imperial["VAPI_vehicleSpeed"] == pytest.approx(27.7777778)
    assert metric["VAPI_displaySpeed"] == 100
    assert imperial["VAPI_displaySpeed"] == 62
    assert metric['VAPI_speedUnits'] == 1
    assert imperial['VAPI_speedUnits'] == 0
    assert speed_display_values(39.28, "Miles")["VAPI_displaySpeed"] == 24
    assert speed_display_values(39.28, "Kilometers")["VAPI_displaySpeed"] == 39
    assert speed_display_values(39.8, "Kilometers")["VAPI_displaySpeed"] == 40


def test_readback_tolerance_is_half_the_rendered_fractional_digit():
    assert equivalent(10.911, 39.28 / 3.6)
    assert equivalent(1.001, 1.0005)
    assert not equivalent(1.001, 1.0004)


def test_preference_sync_propagates_both_ways_without_bouncing():
    sync = PreferenceSync()
    assert sync.choose("units", "Miles", "Kilometers") == ("center", "Miles", False)
    sync.accepted("units", "Miles")
    assert sync.choose("units", "Miles", "Miles") == (None, "Miles", False)
    assert sync.choose("units", "Miles", "Kilometers") == ("cluster", "Kilometers", False)
    sync.accepted("units", "Kilometers")
    assert sync.choose("units", "Kilometers", "Kilometers") == (None, "Kilometers", False)
    assert sync.choose("units", "Miles", "Kilometers") == ("center", "Miles", False)


def test_simultaneous_changes_are_explicit_and_restarts_keep_live_peer_values():
    sync = PreferenceSync()
    sync.accepted("volume", 4)
    assert sync.choose("volume", 5, 6) == ("center", 5, True)
    assert sync.choose("volume", 4, 3, {"cluster"}) == ("center", 4, False)
    assert sync.choose("volume", 3, 4, {"center"}) == ("cluster", 4, False)


def test_registered_but_unset_preferences_receive_the_valid_peer_value():
    sync = PreferenceSync()
    assert sync.choose("timezone", "America/Los_Angeles", None) == ("center", "America/Los_Angeles", False)
    assert sync.choose("timezone", None, "Asia/Shanghai") == ("cluster", "Asia/Shanghai", False)


def test_santa_can_be_enabled_disabled_and_survive_either_display_restart():
    name = 'GUI_HoHoHoMode'
    assert name in PREFERENCES
    sync = PreferenceSync()
    sync.choose(name, 0, 0)
    assert sync.choose(name, 1, 0) == ('center', 1, False)
    sync.accepted(name, 1)
    assert sync.choose(name, 1, 0, {'cluster'}) == ('center', 1, False)
    assert sync.choose(name, 0, 1, {'center'}) == ('cluster', 1, False)
    assert sync.choose(name, 0, 1) == ('center', 0, False)
    sync.accepted(name, 0)
    assert sync.choose(name, 0, 0) == (None, 0, False)


def test_playback_is_center_owned_and_empty_strings_clear_instrument_metadata():
    sync = PreferenceSync()
    for name in CENTER_CHANNELS:
        assert sync.choose(name, 'new', 'stale', {'center'}) == ('center', 'new', False)
        assert sync.choose(name, None, 'stale') == (None, None, False)
        assert sync.choose(name, '', 'stale') == ('center', '', False)
    display = FakeDisplay()
    display.values['title'] = ''
    assert DisplayWriter(display).read('title') == (True, '')


def test_service_mode_is_center_owned_and_propagates_to_the_cluster():
    sync = PreferenceSync()
    assert 'GUI_serviceMode' in CENTER_CHANNELS
    assert sync.choose('GUI_serviceMode', True, False) == ('center', True, False)
    assert sync.choose('GUI_serviceMode', False, True) == ('center', False, False)


class FakeDisplay:
    def __init__(self):
        self.values = {"speed": 0.0, "mute": False, "rejected": 0.0, "ignored": 0.0}
        self.writes = []
        self.reads = []

    def DataGetValueRequest(self, name, timeout):
        self.reads.append(name)
        value = self.values.get(name)
        return name in self.values, str(value).lower() if isinstance(value, bool) else str(value)

    def DataSetValueRequest(self, name, value, timeout):
        self.writes.append((name, value))
        if name == "rejected":
            return False
        if name != "ignored":
            self.values[name] = value
        return True


def batch_calls(interface, method, arguments):
    result = {}
    for name, args in arguments.items():
        value = getattr(interface, method)(*args, timeout=.3)
        result[name] = value if isinstance(value, tuple) else (value,)
    return result


@pytest.mark.parametrize('batch', [None, batch_calls])
def test_display_acknowledgement_requires_readback_not_just_set_success(batch):
    display = FakeDisplay()
    writer = DisplayWriter(display, batch=batch)
    report, detail = writer.apply({"drive": {"speed": 22}, "settings": {"mute": True},
                                   "absent": {"unknown": 1}, "refused": {"rejected": 2},
                                   "not_applied": {"ignored": 3}, "stored": {}})
    assert report == {"drive": "accepted", "settings": "accepted", "absent": "unsupported",
                      "refused": "rejected", "not_applied": "mismatch", "stored": "local-model"}
    assert detail["not_applied"] == {"ignored": "mismatch"}
    assert "ignored" not in writer.cache


@pytest.mark.parametrize('label,value', [('Forwards', 0), ('Backwards', 1)])
def test_vehicle_direction_normalizes_the_native_enum_readback(label, value):
    display = FakeDisplay()
    display.values['VAPI_vehicleDirection'] = label
    writer = DisplayWriter(display)
    report, _ = writer.apply({'gear': {'VAPI_vehicleDirection': value}})
    assert report['gear'] == 'accepted'
    assert display.writes == []


@pytest.mark.parametrize('label,value', [('MPH', 0), ('KPH', 1)])
def test_speed_unit_enum_readback_matches_the_requested_display_label(label, value):
    display = FakeDisplay()
    display.values['VAPI_speedUnits'] = label
    report, _ = DisplayWriter(display).apply({'speed_kph': {'VAPI_speedUnits': value}})
    assert report['speed_kph'] == 'accepted'
    assert display.writes == []


@pytest.mark.parametrize('batch', [None, batch_calls])
def test_unchanged_control_frames_do_no_bus_io_but_periodic_verification_recovers_drift(batch):
    display = FakeDisplay()
    writer = DisplayWriter(display, batch=batch)
    values = {"drive": {"speed": 50}}
    writer.apply(values)
    before = len(display.reads), len(display.writes)
    writer.apply(values)
    assert (len(display.reads), len(display.writes)) == before
    display.values["speed"] = 0
    writer.apply(values, verify_cached=True)
    assert display.values["speed"] == 50
    assert len(display.writes) == before[1] + 1


def test_batch_write_uses_three_roundtrips_and_keeps_failed_values_retryable():
    display = FakeDisplay()
    calls = []

    def batch(interface, method, arguments):
        calls.append((method, tuple(arguments)))
        return batch_calls(interface, method, arguments)

    writer = DisplayWriter(display, batch=batch)
    writer.apply({'drive': {'speed': 25}, 'sound': {'mute': True}})
    assert calls == [('DataGetValueRequest', ('speed', 'mute')),
                     ('DataSetValueRequest', ('speed', 'mute')),
                     ('DataGetValueRequest', ('speed', 'mute'))]
    display.values['speed'] = 0

    def failing_batch(interface, method, arguments):
        if method == 'DataSetValueRequest':
            raise TimeoutError('display temporarily unresponsive')
        return batch_calls(interface, method, arguments)

    writer.batch = failing_batch
    with pytest.raises(TimeoutError):
        writer.apply({'drive': {'speed': 25}}, verify_cached=True)
    assert 'speed' not in writer.cache
    assert writer.supported['speed'] is True
    writer.batch = batch_calls
    assert writer.apply({'drive': {'speed': 25}})[0]['drive'] == 'accepted'
    assert display.values['speed'] == 25


def test_failed_batch_read_does_not_poison_support_detection():
    def batch(interface, method, arguments):
        raise TimeoutError('display temporarily unresponsive')

    display = FakeDisplay()
    writer = DisplayWriter(display, batch=batch)
    with pytest.raises(TimeoutError):
        writer.read_many(['speed', 'unknown'])
    assert writer.supported == {}
    writer.batch = batch_calls
    assert writer.read_many(['speed', 'unknown']) == {'speed': (True, 0), 'unknown': (False, None)}


def test_unsupported_reads_are_cached_until_the_display_owner_restarts():
    display = FakeDisplay()
    writer = DisplayWriter(display)
    assert writer.read("clockFormat") == (False, None)
    assert writer.read("clockFormat") == (False, None)
    assert display.reads.count("clockFormat") == 1
    display.values["clockFormat"] = "24h"
    assert writer.read("clockFormat") == (False, None)
    assert DisplayWriter(display).read("clockFormat") == (True, "24h")


def test_decoder_preserves_boolean_and_drops_invalid_values():
    assert decode_value("false") is False
    assert decode_value("true") is True
    assert decode_value("12.500") == 12.5
    assert decode_value("<invalid>") is None
    assert decode_value("nan") is None
    assert decode_value("Miles") == "Miles"


class MediaDisplay(FakeDisplay):
    def DataSetValueRequest(self, name, value, timeout):
        # Qt accepts typed lists and ISO dates, but returns formatted text.
        if name == 'MEDIAGUI_visibleSources':
            assert isinstance(value, tuple)
            value = '[' + ','.join(value) + ']'
        if name == 'SPOTIFY_serverIsUp':
            assert value == '2026-12-17T11:24:33'
            value = 'Thu Dec 17 11:24:33 2026'
        return super().DataSetValueRequest(name, value, timeout)


@pytest.mark.parametrize('batch', [None, batch_calls])
def test_media_browser_relays_live_state_and_recovers_after_disconnect(batch):
    center, adapter, spotify = MediaDisplay(), MediaDisplay(), MediaDisplay()
    center.values.update(GUI_canUseInternet=True, GUI_dayMode=True, GUI_audioReady=True,
                         MEDIAGUI_visibleSources='[13,Spotify,TuneInWeb]', MEDIA_lastBrowsingSourceType='TuneInWeb',
                         MUSIC_websocketConnected='<invalid>', SPOTIFY_serverIsUp='<invalid>',
                         SPOTIFY_sdkHasConnectivity='<invalid>', SPOTIFY_sdkConnectedToSpotify='<invalid>')
    adapter.values.update(GUI_canUseInternet=False, GUI_dayMode=False, MEDIAGUI_visibleSources='<invalid>',
                          MEDIA_lastBrowsingSourceType='', MUSIC_websocketConnected=True, MUSIC_localAuthState=True)
    spotify.values.update(GUI_audioReady=False, SPOTIFY_serverIsUp='Thu Dec 17 11:24:33 2026',
                          SPOTIFY_sdkHasConnectivity=True, SPOTIFY_sdkConnectedToSpotify=False)
    ui = DisplayWriter(center, batch=batch)
    services = {MEDIA_ADAPTER: DisplayWriter(adapter, batch=batch), SPOTIFY_SERVER: DisplayWriter(spotify, batch=batch)}
    report = sync_media_browser(ui, services)
    assert report['connected'] and set(report['signals'].values()) == {'accepted'}
    assert center.values['SPOTIFY_serverIsUp'] == spotify.values['SPOTIFY_serverIsUp']
    assert center.values['SPOTIFY_sdkConnectedToSpotify'] is False
    assert adapter.values['MEDIA_lastBrowsingSourceType'] == 'TuneInWeb'
    assert adapter.values['MEDIAGUI_visibleSources'] == center.values['MEDIAGUI_visibleSources']
    assert adapter.values['GUI_canUseInternet'] and spotify.values['GUI_audioReady']
    assert 'MUSIC_localAuthState' not in adapter.reads
    for display in (center, adapter, spotify):
        display.writes.clear()
    sync_media_browser(ui, services)
    assert not (center.writes or adapter.writes or spotify.writes)
    center.values.update(GUI_canUseInternet=False, MEDIA_lastBrowsingSourceType='13')
    adapter.values['MUSIC_websocketConnected'] = False
    assert not sync_media_browser(ui, services)['connected']
    assert center.values['MUSIC_websocketConnected'] is False
    assert adapter.values['MEDIA_lastBrowsingSourceType'] == '13'
    assert not adapter.values['GUI_canUseInternet']
    adapter.values['MUSIC_websocketConnected'] = True
    assert sync_media_browser(ui, {MEDIA_ADAPTER: services[MEDIA_ADAPTER]})['connected']


def test_media_browser_ignores_unavailable_or_invalid_values():
    center, adapter, spotify = MediaDisplay(), MediaDisplay(), MediaDisplay()
    center.values.update(MUSIC_websocketConnected='<invalid>', SPOTIFY_serverIsUp='<invalid>')
    adapter.values['MUSIC_websocketConnected'] = '<invalid>'
    spotify.values['SPOTIFY_serverIsUp'] = 'unknown'
    services = {MEDIA_ADAPTER: DisplayWriter(adapter), SPOTIFY_SERVER: DisplayWriter(spotify)}
    assert not sync_media_browser(DisplayWriter(center), services)['connected']
    assert not (center.writes or adapter.writes or spotify.writes)


def test_resume_only_reopens_a_stable_visible_web_source_once():
    display = MediaDisplay()
    display.values.update(GUI_activeAppView='media', GUI_currentMusicURL=MediaResume.ROOT + '/',
                          MEDIA_lastBrowsingSourceType='TuneInWeb', MEDIAGUI_visibleSources='[Spotify,TuneInWeb]')
    ui, resume = DisplayWriter(display), MediaResume()
    assert resume.poll(ui, 0) is None
    display.values['GUI_activeAppView'] = 'arcade'
    assert resume.poll(ui, 2) is None
    display.values['GUI_activeAppView'] = 'media'
    assert resume.poll(ui, 3) is None
    display.values['MEDIA_lastBrowsingSourceType'] = 'Spotify'
    assert resume.poll(ui, 5) is None
    assert resume.poll(ui, 7) == 'spotify'
    assert resume.poll(ui, 9) is None


@pytest.mark.parametrize('view,source,path', [('media', 'Spotify', '/search'), ('media', 'TuneInWeb', '/'),
                                              ('media', '13', '/'), ('browser', 'Spotify', '/'),
                                              ('media', 'Spotify', '/spotify/login')])
def test_resume_leaves_non_music_views_hidden_sources_and_navigation_alone(view, source, path):
    display = MediaDisplay()
    display.values.update(GUI_activeAppView=view, GUI_currentMusicURL=MediaResume.ROOT + path,
                          MEDIA_lastBrowsingSourceType=source, MEDIAGUI_visibleSources='[13,Spotify]')
    ui, resume = DisplayWriter(display), MediaResume()
    assert resume.poll(ui, 0) is None
    assert resume.poll(ui, 2) is None


def test_media_network_clears_online_state_after_connectivity_is_lost():
    online = media_network_values({'online': True, 'ip': '192.0.2.1'})
    local_only = media_network_values({'online': False, 'ip': '192.0.2.1'})
    offline = media_network_values({'online': False, 'ip': ''})
    assert online['CONN_connectedToInternet'] is True
    assert online['LINK_wifiState'] == 'online'
    assert local_only['CONN_connectedToInternet'] is False
    assert local_only['CONN_wifiConnected'] is True
    assert local_only['LINK_wifiState'] == 'ready'
    assert offline['CONN_wifiConnected'] is False and offline['LINK_linkState'] == ''
    assert offline['LINK_wifiState'] == 'idle'
    assert not any(name.startswith(('AUTH_', 'VAPI_', 'CAPI_')) for name in online)


def test_replay_gps_requires_committed_fresh_frame_and_respects_takeover():
    status = {"phase": "playing", "frame_ready": True, "updated_at": 100,
              "request_id": "old", "recorded_metadata": {"latitude_deg": 37, "longitude_deg": -122, "heading_deg": 80}}
    assert replay_location(status, {}, 100.2).latitude_deg == 37
    assert replay_location(status, {"action": "manual", "id": "old"}, 100.2) is not None
    assert replay_location(status, {"action": "manual", "id": "new"}, 100.2) is None
    assert replay_location(status, {}, 101.1) is None
    assert replay_location(status | {"phase": "seeking-playing"}, {}, 100.2) is None
    assert replay_location(status | {"phase": "manual"}, {}, 100.2) is None
    assert replay_location(status | {"frame_ready": False}, {}, 100.2) is None
