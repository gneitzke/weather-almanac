""" The emitter's side of the day-detail plate: the one forecast request now
carries the hourly fields, forecast.json is written beside wx.json from the
same snapshot as the band, only when what it depends on changes, and wx.json
names it with one scalar (fcDetailRev), so an old file a restart leaves behind
is never paired with a new band. The hero curve's fcHourly is unchanged.
"""
import json
import os
import time
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
import pytz

from lib import almanac_emit as ae
from tests.fixtures import day_detail_week as wk
from tests.fixtures import obs_scenarios as scn
from tests.fixtures.config import make_config

TZ = pytz.timezone('America/Los_Angeles')


class _InlineThread:
    def __init__(self, target=None, daemon=None):
        self.target = target

    def start(self):
        self.target()


def _serve(monkeypatch, body, seen=None):
    import urllib.request

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self):
            return json.dumps(body).encode()

    def urlopen(req, timeout=None):
        if seen is not None:
            seen.append(req.full_url)
        return Response()

    monkeypatch.setattr(ae, 'threading', SimpleNamespace(Thread=_InlineThread))
    monkeypatch.setattr(urllib.request, 'urlopen', urlopen)


def _week():
    return wk.response(datetime.now(TZ).date(), TZ)


def _fetched(make_emitter, monkeypatch, **kw):
    _serve(monkeypatch, _week())
    emitter = make_emitter(scn.all_none(), **kw)
    emitter._do_forecast()
    return emitter


def _detail_path(emitter):
    return Path(emitter.output_path).with_name('forecast.json')


def test_one_request_asks_for_everything_the_plate_draws(make_emitter, monkeypatch):
    seen = []
    _serve(monkeypatch, _week(), seen)
    make_emitter(scn.all_none())._do_forecast()
    assert len(seen) == 1
    url = seen[0]
    for field in ('temperature_2m', 'precipitation', 'precipitation_probability', 'wind_speed_10m',
                  'wind_gusts_10m', 'wind_direction_10m', 'weather_code', 'rain', 'showers', 'snowfall'):
        assert field in url.split('&hourly=')[1].split('&')[0].split(',')
    assert 'sunrise' in url and 'sunset' in url
    assert 'forecast_days=8' in url and 'forecast_hours' not in url
    assert 'wind_speed_unit=kmh' in url                      # the band's gust stays km/h


def test_the_hero_curve_is_unchanged(make_emitter, monkeypatch):
    """ Eight days of hourly data come back now; the curve still takes the
    current station-local hour through the end of tomorrow, 48 at most. """
    emitter = _fetched(make_emitter, monkeypatch)
    pts = emitter._build_payload()['fcHourly']
    now = datetime.now(TZ)
    first = now.replace(minute=0, second=0, microsecond=0)
    assert 0 < len(pts) <= 48
    assert pts[0][0] == int(first.timestamp())
    last = datetime.fromtimestamp(pts[-1][0], TZ)
    assert last.date() == (now + timedelta(days=1)).date() and last.hour == 23
    assert len(emitter._build_payload()['fcDaily']) == 7      # the band still shows seven


def test_forecast_json_is_written_beside_wx_json_and_named_in_it(make_emitter, monkeypatch):
    emitter = _fetched(make_emitter, monkeypatch)
    payload = emitter._build_payload()
    doc = json.loads(_detail_path(emitter).read_text())
    assert payload['fcDetailRev'] == doc['rev']
    assert doc['version'] == 1 and doc['fetchedTs'] == int(emitter._fc_ts)
    assert [d['date'] for d in doc['days']] == [r['date'] for r in payload['fcDaily']]
    assert doc['units'] == {'temp': 'F', 'precip': 'in', 'wind': 'mph'}
    assert sum(d['hourly'] for d in doc['days']) == 7         # day 8 supplies day 7's 24:00 slot


def test_the_file_is_not_rewritten_every_tick(make_emitter, monkeypatch):
    emitter = _fetched(make_emitter, monkeypatch)
    emitter._build_payload()
    path = _detail_path(emitter)
    stamp = path.stat().st_mtime_ns, path.stat().st_ino
    emitter._build_payload()
    emitter._build_payload()
    assert (path.stat().st_mtime_ns, path.stat().st_ino) == stamp


def test_it_is_rebuilt_when_the_hour_turns(make_emitter, monkeypatch):
    emitter = _fetched(make_emitter, monkeypatch)
    rev = emitter._build_payload()['fcDetailRev']
    real = time.time
    monkeypatch.setattr(ae.time, 'time', lambda: real() + 3600)
    later = emitter._build_payload()['fcDetailRev']
    assert later != rev and json.loads(_detail_path(emitter).read_text())['rev'] == later


def test_today_follows_weatherflows_high_and_low(make_emitter, monkeypatch):
    """ The band's TODAY row carries WeatherFlow's figures (_unify_today); the
    plate is rebuilt when they move, and never draws past them. """
    scenario = scn.all_none()
    scenario['Met'] = dict(scenario.get('Met') or {}, lowTemp=['38', 'F'], highTemp=['46', 'F'])
    _serve(monkeypatch, _week())
    emitter = make_emitter(scenario)
    emitter._do_forecast()
    rev = emitter._build_payload()['fcDetailRev']
    doc = json.loads(_detail_path(emitter).read_text())
    today = next(d for d in doc['days'] if d['today'])
    temps = [p[1] for p in today['inst'] if p[1] is not None]
    assert min(temps) >= 38 and max(temps) <= 46
    emitter.screen.Met['highTemp'] = ['47', 'F']
    assert emitter._build_payload()['fcDetailRev'] != rev


def test_units_follow_the_console(make_emitter, monkeypatch):
    config = make_config(Units={'Temp': 'c', 'Pressure': 'mb', 'Precip': 'cm', 'Wind': 'kts',
                                'Direction': 'degrees', 'Distance': 'km', 'Other': 'metric'},
                         Display={'TimeFormat': '24 hr'})
    emitter = _fetched(make_emitter, monkeypatch, config=config)
    emitter._build_payload()
    doc = json.loads(_detail_path(emitter).read_text())
    assert doc['units'] == {'temp': 'C', 'precip': 'mm', 'wind': 'kts'}   # cm consoles see mm, like the band
    assert doc['clock'] == '24 hr'


def test_no_hourly_block_means_no_detail(make_emitter, monkeypatch):
    body = _week()
    body.pop('hourly')
    _serve(monkeypatch, body)
    emitter = make_emitter(scn.all_none())
    emitter._do_forecast()
    payload = emitter._build_payload()
    assert payload['fcDaily'] and payload['fcDetailRev'] is None
    assert not _detail_path(emitter).exists()


def test_a_file_left_by_a_previous_run_is_never_named(make_emitter, monkeypatch, tmp_path):
    """ /tmp survives an engine restart, not a reboot: the old forecast.json is
    still there, but this run has fetched nothing, so wx.json names no file and
    the page will not draw it (and fcDetailRev is never carried forward). """
    old = _fetched(make_emitter, monkeypatch)
    old_payload = old._build_payload()
    old._write_atomic(old_payload)
    fresh = make_emitter(scn.all_none(), output_path=old.output_path)
    assert _detail_path(fresh).exists()
    payload = fresh._carry_forward(fresh._build_payload(), time.time())
    assert payload['fcDetailRev'] is None
    assert 'fcDetailRev' in ae.CARRY_SKIP


def test_a_failure_building_the_detail_never_costs_wx_json(make_emitter, monkeypatch):
    emitter = _fetched(make_emitter, monkeypatch)

    def boom(*args, **kwargs):
        raise ValueError('bad day')

    monkeypatch.setattr(ae.almanac_day_detail, 'build', boom)
    emitter._emit(0)
    payload = json.loads(Path(emitter.output_path).read_text())
    assert payload['fcDetailRev'] is None and payload['fcDaily']


def test_a_failed_fetch_keeps_the_detail(make_emitter, monkeypatch):
    emitter = _fetched(make_emitter, monkeypatch)
    rev = emitter._build_payload()['fcDetailRev']
    import urllib.request

    def down(*args, **kwargs):
        raise OSError('wifi')

    monkeypatch.setattr(urllib.request, 'urlopen', down)
    emitter._do_forecast()
    assert emitter._build_payload()['fcDetailRev'] == rev
    assert os.path.exists(_detail_path(emitter))


def test_the_band_publishes_the_true_days_rain(make_emitter, monkeypatch):
    """ Rain only in the last hour of tomorrow: Open-Meteo's daily figure puts
    it on the day after; the band and the plate keep it on tomorrow. """
    days = [dict(d) for d in wk.WEEK]
    days[1] = dict(days[1], P=[0] * 23 + [0.05], POP=[5] * 23 + [70])
    body = wk.response(datetime.now(TZ).date(), TZ, days=days)
    assert body['daily']['precipitation_sum'][1] == 0.0        # the API's own figure misses it
    _serve(monkeypatch, body)
    emitter = make_emitter(scn.all_none())
    emitter._do_forecast()
    payload = emitter._build_payload()
    tomorrow = payload['fcDaily'][1]
    assert (tomorrow['qpf'], tomorrow['pp']) == (0.05, 70)
    doc = json.loads(_detail_path(emitter).read_text())
    day = next(d for d in doc['days'] if d['date'] == tomorrow['date'])
    assert day['facts']['rain']['hourlyTotal'] == '0.05'


def test_a_units_change_refetches_instead_of_relabelling(make_emitter, monkeypatch):
    """ 2026-12-16 review: the snapshot kept no units, so switching Precip
    from mm to in turned 7 cm of snow into "7 in" until the next hourly fetch.
    Now the snapshot records its units; a mismatch drops it and refetches. """
    emitter = _fetched(make_emitter, monkeypatch)
    assert emitter._fc_result.units == ('F', 'in')
    assert len(emitter._build_payload()['fcDaily']) == 7

    kicked = []
    monkeypatch.setattr(emitter, '_check_forecast', lambda *_: kicked.append(1))
    emitter.app.config['Units']['Precip'] = 'mm'
    payload = emitter._build_payload()
    assert kicked == [1]                                      # a fetch in the new units
    assert payload['fcDaily'] == [] and payload['fcStale'] is True
    assert emitter._fc_result.ts is None                      # the 2-minute first-fetch retry applies

    seen = []
    _serve(monkeypatch, _week(), seen)
    emitter._do_forecast()
    assert 'precipitation_unit=mm' in seen[0]
    assert emitter._fc_result.units == ('F', 'mm')
    assert len(emitter._build_payload()['fcDaily']) == 7
    assert json.loads(_detail_path(emitter).read_text())['units']['precip'] == 'mm'


def test_a_temperature_units_change_refetches_too(make_emitter, monkeypatch):
    emitter = _fetched(make_emitter, monkeypatch)
    monkeypatch.setattr(emitter, '_check_forecast', lambda *_: None)
    emitter.app.config['Units']['Temp'] = 'c'
    assert emitter._build_payload()['fcDaily'] == []


def test_a_refused_refetch_is_asked_again_not_lost(make_emitter, monkeypatch):
    """ Re-review: the tick dropped the snapshot while the last fetch was still
    registered as running, spawn() refused the new one, and nothing asked
    again until the hourly poll. Now it is asked every FC_REFETCH_SEC until a
    forecast in the right units lands. """
    emitter = _fetched(make_emitter, monkeypatch)
    asked = []
    monkeypatch.setattr(emitter, '_check_forecast', lambda *_: asked.append(1))   # refused: does nothing
    clock = [time.time()]
    monkeypatch.setattr(ae.time, 'time', lambda: clock[0])
    emitter.app.config['Units']['Precip'] = 'mm'
    emitter._build_payload()
    assert asked == [1]
    clock[0] += 10
    emitter._build_payload()
    assert asked == [1]                                       # not every tick
    clock[0] += ae.FC_REFETCH_SEC
    emitter._build_payload()
    assert asked == [1, 1]                                    # asked again
    _serve(monkeypatch, _week())
    emitter._do_forecast()                                    # it lands, in mm
    clock[0] += ae.FC_REFETCH_SEC
    assert len(emitter._build_payload()['fcDaily']) == 7
    assert asked == [1, 1] and emitter._fc_refetch_for is None


def test_unreadable_settings_keep_the_forecast(make_emitter, monkeypatch):
    emitter = _fetched(make_emitter, monkeypatch)
    asked = []
    monkeypatch.setattr(emitter, '_check_forecast', lambda *_: asked.append(1))
    real_get = emitter.app.config.get

    def flaky(section, option, *a, **kw):
        if (section, option) == ('Units', 'Precip'):
            raise KeyError(option)
        return real_get(section, option, *a, **kw)
    monkeypatch.setattr(emitter.app.config, 'get', flaky)
    for _ in range(4):
        payload = emitter._build_payload()
        assert len(payload['fcDaily']) == 7                   # not a units change
    assert asked == []
    doc = json.loads(_detail_path(emitter).read_text())
    assert doc['units']['precip'] == 'in'                     # the snapshot's own units


@pytest.mark.parametrize('spelling', ['IN', ' in ', 'In'])
def test_any_spelling_of_inches_is_inches(make_emitter, monkeypatch, spelling):
    seen = []
    _serve(monkeypatch, _week(), seen)
    emitter = make_emitter(scn.all_none(), config=make_config(Units={'Precip': spelling}))
    emitter._do_forecast()
    assert 'precipitation_unit=inch' in seen[0]
    payload = emitter._build_payload()
    assert payload['rainUnit'] == 'in' and len(payload['fcDaily']) == 7
    assert json.loads(_detail_path(emitter).read_text())['units']['precip'] == 'in'


def test_a_newer_forecast_is_never_dropped_for_an_older_ones_units(make_emitter, monkeypatch):
    emitter = _fetched(make_emitter, monkeypatch)
    monkeypatch.setattr(emitter, '_check_forecast', lambda *_: None)
    emitter.app.config['Units']['Precip'] = 'mm'
    _serve(monkeypatch, _week())
    emitter._do_forecast()                                    # the mm forecast lands first
    assert emitter._fc_result.units == ('F', 'mm')
    assert len(emitter._build_payload()['fcDaily']) == 7      # and is kept


def test_the_page_gets_the_forecasts_own_rain_unit(make_emitter, monkeypatch):
    """ Third review: with the setting unreadable, rainUnit was null and the
    page fell back to inches, so 15.21 mm read as 15.21 in. """
    _serve(monkeypatch, _week())
    emitter = make_emitter(scn.all_none(), config=make_config(Units={'Precip': 'mm'}))
    emitter._do_forecast()
    real_get = emitter.app.config.get
    monkeypatch.setattr(emitter.app.config, 'get', lambda s, o, *a, **k:
                        (_ for _ in ()).throw(KeyError(o)) if (s, o) == ('Units', 'Precip') else real_get(s, o, *a, **k))
    payload = emitter._build_payload()
    assert payload['fcRainUnit'] == 'mm' and payload['rainUnit'] is None


def test_a_fetch_with_unreadable_settings_keeps_the_last_units(make_emitter, monkeypatch):
    emitter = _fetched(make_emitter, monkeypatch)                      # F and in
    real_get = emitter.app.config.get
    monkeypatch.setattr(emitter.app.config, 'get', lambda s, o, *a, **k:
                        (_ for _ in ()).throw(KeyError(o)) if (s, o) == ('Units', 'Precip') else real_get(s, o, *a, **k))
    seen = []
    _serve(monkeypatch, _week(), seen)
    emitter._do_forecast()
    assert 'precipitation_unit=inch' in seen[0] and 'temperature_unit=fahrenheit' in seen[0]
    assert emitter._fc_result.units == ('F', 'in')


def test_a_successful_fetch_disarms_the_pending_retry(make_emitter, monkeypatch):
    emitter = _fetched(make_emitter, monkeypatch)
    cancelled = []
    monkeypatch.setattr(emitter._runtime, 'cancel_retry', lambda key: cancelled.append(key))
    _serve(monkeypatch, _week())
    emitter._do_forecast()
    assert cancelled == ['forecast']


def test_the_snapshot_dropped_is_the_one_read_under_the_lock(make_emitter, monkeypatch):
    """ The fetch thread publishes under _fc_lock; the tick must read and drop
    under the same lock, so a correct forecast published while the tick waits
    is the one it sees, not the stale one it would have read before. """
    emitter = _fetched(make_emitter, monkeypatch)              # F, in
    monkeypatch.setattr(emitter, '_check_forecast', lambda *_: None)
    emitter.app.config['Units']['Precip'] = 'mm'
    fresh = emitter._fc_result._replace(units=('F', 'mm'))

    class PublishesWhileWaited:
        """ The worker wins the race: it publishes just as the tick acquires. """
        def __enter__(self):
            emitter._fc_result = fresh
            return self

        def __exit__(self, *exc):
            return False
    monkeypatch.setattr(emitter, '_fc_lock', PublishesWhileWaited())
    snap = emitter._fc_units_checked(emitter.app.config, time.time())
    assert snap is fresh and emitter._fc_result is fresh


def _unreadable_precip(monkeypatch, config):
    real_get = config.get
    monkeypatch.setattr(config, 'get', lambda s, o, *a, **k:
                        (_ for _ in ()).throw(KeyError(o)) if (s, o) == ('Units', 'Precip') else real_get(s, o, *a, **k))


def test_a_cold_start_reads_each_unit_on_its_own(make_emitter, monkeypatch):
    seen = []
    _serve(monkeypatch, _week(), seen)
    emitter = make_emitter(scn.all_none())                             # Temp f, no forecast yet
    _unreadable_precip(monkeypatch, emitter.app.config)
    emitter._do_forecast()
    assert 'temperature_unit=fahrenheit' in seen[0] and 'precipitation_unit=mm' in seen[0]
    assert emitter._fc_result.units == ('F', 'mm')


def test_a_units_change_outage_has_one_retrier(make_emitter, monkeypatch):
    import urllib.request
    emitter = _fetched(make_emitter, monkeypatch)
    emitter._runtime.running = True
    monkeypatch.setattr(emitter, '_check_forecast', lambda *_: None)
    emitter.app.config['Units']['Precip'] = 'mm'
    emitter._build_payload()                                            # dropped; refetch owned by the tick
    monkeypatch.setattr(urllib.request, 'urlopen', lambda *a, **k: (_ for _ in ()).throw(OSError('down')))
    emitter._do_forecast()                                              # fails
    assert 'forecast' not in emitter._runtime.retries                   # no boot retry beside it


def test_cancelling_a_retry_leaves_no_dead_handle():
    from lib.provider_runtime import ProviderRuntime

    class Handle:
        def cancel(self):
            pass

    class Clock:
        def schedule_once(self, cb, t):
            return Handle()
    rt = ProviderRuntime(lambda: Clock(), None)
    rt.running = True
    for _ in range(50):
        rt.schedule_retry('forecast', lambda dt: None, 120)
        rt.cancel_retry('forecast')
    assert rt.events == [] and rt.retries == {}
