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
                  'wind_gusts_10m', 'wind_direction_10m', 'weather_code'):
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
