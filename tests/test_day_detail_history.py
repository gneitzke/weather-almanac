""" Today's plate shows what the station recorded, midnight to now, before the
forecast for the rest of the day.

The record is the core's own cached REST history (api_data[device]['24Hrs'],
weatherflow_api.last_24h: 24 h ending at the latest obs_st, Tempest obs_st
rows in SI units, re-fetched by the parser with every obs_st). These tests pin
the columns and conversions against the core's own use (time 0, wind average
2, gust 3, direction 4, temperature 7, rain 12 or 19 under [System] nc_rain),
the bucket size read from the rows rather than assumed, an outage staying a
gap, the 24 h window on a 25-hour day, the words, and the emitter reading the
history at most every HISTORY_REFRESH_SEC without a request of its own.
"""
import json
import time
from datetime import date, datetime
from pathlib import Path

import pytest
import pytz

from lib import almanac_day_detail as dd
from lib import almanac_emit as ae
from tests.fixtures import day_detail_week as wk
from tests.fixtures import obs_scenarios as scn
from tests.fixtures.config import make_config

TZ = pytz.timezone('America/Los_Angeles')
DAY = date(2026, 11, 28)
UNITS = {'temp': 'F', 'precip': 'in', 'wind': 'mph'}


def _at(h, mi=0, day=DAY):
    return int(TZ.localize(datetime(day.year, day.month, day.day, h, mi)).timestamp())


def _obs(now, units=UNITS, day=DAY, **kw):
    start, end = dd.day_bounds(day.isoformat(), TZ)
    nc = kw.pop('nc_rain', False)
    rows = wk.station_rows(day, TZ, now, **kw)
    return dd.observed({'rows': rows, 'nc_rain': nc}, start, end, now, TZ, '12 hr', units), rows


def _hour(o, h):
    return next(p for p in o['intv'] if p[0] == _at(h))


# ---------------------------------------------------------------- the record
def test_columns_and_units_follow_the_core():
    o, rows = _obs(_at(14, 30))
    seven = _hour(o, 8)                               # 7 to 8 AM: OBSERVED_TODAY[7]
    assert seven[1] == pytest.approx(0.06, abs=0.001)                     # mm summed, shown in inches
    assert seven[2] == dd.wind_from_kmh(28, 'mph')                        # mean of column 2 (m/s), in mph
    assert seven[3] == dd.wind_from_kmh(58, 'mph') == 36                  # max of column 3
    assert seven[4] == 210                                                # column 4, wind-weighted mean
    assert o['temps'][0] == [_at(0), pytest.approx(41.5, abs=0.05)]       # column 7, Celsius to Fahrenheit
    assert o['peak']['value'] == 36 and o['peak']['label'] == '7:31 AM'


def test_the_core_rain_column_under_nc_rain():
    """ [System] nc_rain reads column 19 (Rain Check), as the parser and
    rain_accum do; while 19 is still null for the newest rows, that hour's
    rain is unknown, not zero. """
    now = _at(9, 30)
    o, _ = _obs(now, nc_rain=True, nc_rain_lag=1200)
    assert _hour(o, 8)[1] == pytest.approx(0.06, abs=0.001)
    assert _hour(o, 10)[1] is None                    # 9:00-9:30 partly without its column 19
    raw, _ = _obs(now, nc_rain=False, nc_rain_lag=1200)
    assert _hour(raw, 10)[1] is not None              # column 12 is always there


def test_a_coarser_bucket_is_not_read_as_gaps():
    """ bucket=a is one minute; if WeatherFlow sends five-minute rows the hours
    are still covered (the row's own report interval, column 17). """
    o1, _ = _obs(_at(14, 30))
    o5, _ = _obs(_at(14, 30), step=300)
    assert o5['gaps'] == [] and len(o5['intv']) == len(o1['intv'])
    assert [p[1] for p in o5['intv']] == pytest.approx([p[1] for p in o1['intv']], abs=0.002)


def test_an_outage_stays_a_gap():
    o, _ = _obs(_at(14, 30), gaps=[(2, 4)])
    assert o['gaps'] == [[_at(2), _at(4)]]
    assert _hour(o, 3) == [_at(3), None, None, None, None] and _hour(o, 4)[1:] == [None] * 4
    assert _at(3) not in [t for t, _ in o['temps']]   # no temperature drawn inside it


def test_the_current_hour_is_judged_on_its_elapsed_part():
    o, _ = _obs(_at(14, 20))
    last = o['intv'][-1]
    assert last[0] == _at(15) and last[3] is not None  # 20 minutes of rows cover 2:00-2:20
    assert o['last'] == _at(14, 20)


def test_nothing_after_now_and_nothing_before_midnight():
    o, rows = _obs(_at(9, 0))
    assert o['intv'][0][0] == _at(1) and o['intv'][-1][0] == _at(9)
    assert any(r[0] <= _at(0) for r in rows)          # yesterday evening is in the payload, not on the plate


def test_a_25_hour_day_shows_the_hours_the_24_hour_window_cannot_reach_as_a_gap():
    """ At 11:45 PM on 1 Nov 2026 (fall back) midnight was 24.75 h ago: the
    core's 24 h history starts at 00:45, so midnight to 1 AM (a quarter of it
    on record) is not claimed. """
    day = date(2026, 11, 1)
    now = _at(23, 45, day)
    o, _ = _obs(now, day=day)
    start, end = dd.day_bounds('2026-11-01', TZ)
    assert end - start == 25 * 3600
    assert o['gaps'][0] == [start, start + 3600]
    assert o['intv'][0][1:] == [None] * 4
    assert len(o['intv']) == 25 and o['intv'][1][3] is not None   # every real hour, the rest on record


def test_no_rows_for_today_is_no_record():
    start, end = dd.day_bounds(DAY.isoformat(), TZ)
    assert dd.observed({'rows': [], 'nc_rain': False}, start, end, _at(10), TZ, '12 hr', UNITS) is None
    assert dd.observed(None, start, end, _at(10), TZ, '12 hr', UNITS) is None
    junk = {'rows': [None, [], ['x'], [_at(5), None]], 'nc_rain': False}
    assert dd.observed(junk, start, end, _at(10), TZ, '12 hr', UNITS) is None


def test_the_bars_add_up_to_the_main_screens_rain_today():
    """ The core sums the same column for rain today; the plate's bars and the
    main screen's figure are the same rain. """
    now = _at(14, 30)
    o, rows = _obs(now)
    shown = wk.so_far(rows, _at(0), now, TZ)
    assert round(sum(p[1] for p in o['intv'] if p[1]), 2) == shown['rainToday'] == 0.21
    assert o['peak']['value'] == shown['windMax']


@pytest.mark.parametrize('units, rain, gust', [
    (dict(UNITS, precip='mm', temp='C', wind='kph'), 1.524, 58),
    (dict(UNITS, wind='kts'), 0.06, 31),
    (dict(UNITS, wind='bft'), 0.06, 7),
])
def test_record_units(units, rain, gust):
    o, _ = _obs(_at(14, 30), units=units)
    assert _hour(o, 8)[1] == pytest.approx(rain, abs=0.002) and _hour(o, 8)[3] == gust
    if units['temp'] == 'C':
        assert o['temps'][0][1] == pytest.approx((41.5 - 32) * 5 / 9, abs=0.05)


# ---------------------------------------------------------------- the words
def _words(now, day_spec=None, **kw):
    start, end = dd.day_bounds(DAY.isoformat(), TZ)
    rows = wk.station_rows(DAY, TZ, now, day=day_spec, **kw)
    o = dd.observed({'rows': rows, 'nc_rain': False}, start, end, now, TZ, '12 hr', UNITS)
    return dd.past_words(o, TZ, '12 hr', UNITS)


def _spec(**kw):
    base = dict(T=[45.0] * 24, P=[0] * 24, W=[8] * 24, G=[16] * 24, D=[180] * 24)
    base.update(kw)
    return base


@pytest.mark.parametrize('kw, now, said', [
    (dict(), (14, 30), 'Rain from 5 to 11 AM, windy in the morning'),
    (dict(day_spec=_spec()), (14, 30), 'Dry so far'),
    (dict(day_spec=_spec(), gaps=[(2, 4)]), (14, 30), 'No rain recorded so far. No station record 2 to 4 AM'),
    (dict(day_spec=_spec(), gaps=[(0, 3)]), (14, 30), 'No rain recorded so far. No station record until 3 AM'),
    (dict(day_spec=_spec(), gaps=[(1, 2), (5, 7)]), (14, 30), 'No rain recorded so far. Gaps in the station record'),
    (dict(day_spec=_spec(P=[0] * 12 + [0.02] * 12)), (14, 30), 'Rain since noon'),
    (dict(day_spec=_spec(P=[0.02] * 24)), (9, 30), 'Rain since midnight'),
    (dict(day_spec=_spec(P=[0] * 6 + [0.02] + [0] * 17)), (14, 30), 'A brief shower between 6 and 7 AM'),
    (dict(day_spec=_spec(P=[0.02] * 4 + [0] * 20)), (14, 30), 'Rain until 4 AM'),
    (dict(day_spec=_spec(P=[0.02, 0, 0, 0.02, 0.02, 0, 0, 0, 0.02] + [0] * 15)), (14, 30), 'Rain on and off so far'),
    (dict(day_spec=_spec(G=[16] * 13 + [60] + [16] * 10)), (14, 30), 'Dry so far, windy in the afternoon'),
])
def test_what_the_record_says(kw, now, said):
    assert _words(_at(*now), **kw) == said


def test_today_reads_past_then_ahead_and_other_days_have_no_record():
    om = wk.response(DAY, TZ)
    rows = wk.band_rows(om, DAY.isoformat(), (36, 48), tz=TZ)
    now = _at(14, 30)
    history = {'rows': wk.station_rows(DAY, TZ, now), 'nc_rain': False, 'stamp': [1, now]}
    doc = dd.build(rows, dd.parse(om, TZ), TZ, '12 hr', UNITS, now, now, history)
    today, tomorrow = doc['days'][0], doc['days'][1]
    assert today['lede'] == 'Rain from 5 to 11 AM, windy in the morning. Dry and calm for the rest of today.'
    assert today['obs'] and today['obs']['last'] == now
    assert tomorrow['obs'] is None
    without = dd.build(rows, dd.parse(om, TZ), TZ, '12 hr', UNITS, now, now, None)['days'][0]
    assert without['obs'] is None and without['lede'] == 'Dry and calm for the rest of today.'


# ---------------------------------------------------------------- the emitter
class _CountingResponse(wk.Response):
    def __init__(self, rows):
        super().__init__(rows)
        self.reads = 0

    def json(self):
        self.reads += 1
        return super().json()


def _with_history(make_emitter, monkeypatch, rows=None, devices=None, **system):
    import urllib.request
    from types import SimpleNamespace

    class Inline:
        def __init__(self, target=None, daemon=None):
            self.target = target

        def start(self):
            self.target()

    class Body:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self):
            return json.dumps(wk.response(datetime.now(TZ).date(), TZ)).encode()

    monkeypatch.setattr(ae, 'threading', SimpleNamespace(Thread=Inline))
    monkeypatch.setattr(urllib.request, 'urlopen', lambda *a, **k: Body())
    config = make_config(System=dict({'rest_api': '1', 'nc_rain': '0'}, **system))
    now = time.time()
    rows = rows if rows is not None else wk.station_rows(datetime.now(TZ).date(), TZ, now)
    response = _CountingResponse(rows)
    api = devices if devices is not None else {'111': {'24Hrs': response}}
    emitter = make_emitter(scn.all_none(), config=config, api_data=api)
    emitter._baro_series = lambda: []       # the barograph reads the same payload; count only the plate's reads
    emitter._do_forecast()
    return emitter, response


def _today(emitter):
    doc = json.loads(Path(emitter.output_path).with_name('forecast.json').read_text())
    return next(d for d in doc['days'] if d.get('today'))


def test_the_emitter_reads_the_cores_history_and_not_on_every_tick(make_emitter, monkeypatch):
    emitter, response = _with_history(make_emitter, monkeypatch)
    for _ in range(10):
        emitter._build_payload()
    assert response.reads == 1                           # parsed once, not every 2 s
    assert _today(emitter)['obs'] is not None


def test_a_new_payload_is_read_after_the_refresh_interval_and_redraws(make_emitter, monkeypatch):
    emitter, first = _with_history(make_emitter, monkeypatch)
    rev = emitter._build_payload()['fcDetailRev']
    newer = _CountingResponse(wk.station_rows(datetime.now(TZ).date(), TZ, time.time() + 60))
    emitter.app.obsParser.api_data['111']['24Hrs'] = newer
    emitter._build_payload()
    assert newer.reads == 0                              # within HISTORY_REFRESH_SEC: the old record stands
    real = time.time
    monkeypatch.setattr(ae.time, 'time', lambda: real() + ae.HISTORY_REFRESH_SEC + 1)
    assert emitter._build_payload()['fcDetailRev'] != rev
    assert newer.reads == 1


@pytest.mark.parametrize('case', ['rest_api off', 'air and sky only', 'failed fetch', 'malformed'])
def test_no_usable_record_keeps_the_forecast_only_today(make_emitter, monkeypatch, case):
    if case == 'rest_api off':
        emitter, _ = _with_history(make_emitter, monkeypatch, rest_api='0')
    elif case == 'air and sky only':
        emitter, _ = _with_history(make_emitter, monkeypatch,
                                   devices={'222': {'24Hrs': wk.Response(wk.station_rows(datetime.now(TZ).date(), TZ, time.time()))}})
    elif case == 'failed fetch':
        emitter, _ = _with_history(make_emitter, monkeypatch, devices={'111': {'24Hrs': None}})
    else:
        bad = _CountingResponse([])
        bad._body = {'status': 'nope'}
        emitter, _ = _with_history(make_emitter, monkeypatch, devices={'111': {'24Hrs': bad}})
        for _ in range(5):
            emitter._build_payload()
        assert bad.reads == 1                            # a bad payload is read once, not every tick
    emitter._build_payload()
    today = _today(emitter)
    assert today['obs'] is None and today['lede'].endswith('for the rest of today.')


# ---------------------------------------------------------------- the parser's window
def test_the_parsers_rebuild_window_does_not_flip_the_revision(make_emitter, monkeypatch):
    """ Live on the Pi 4 (2026-11-29) fcDetailRev went X -> Y -> X a minute
    apart, the open plate re-fetching and redrawing each time. The parser
    replaces api_data[device] with a fresh dict on every obs_st (its own
    thread) and sets '24Hrs' again only when its REST call returns; a tick in
    between saw no record, so today's plate lost it and got it back. """
    emitter, response = _with_history(make_emitter, monkeypatch)
    revs = [emitter._build_payload()['fcDetailRev']]
    api = emitter.app.obsParser.api_data
    api['111'] = {'flagAPI': 0}                                   # the parser's fresh dict, fetch in flight
    revs.append(emitter._build_payload()['fcDetailRev'])
    api['111'] = {'flagAPI': 0, '24Hrs': None}                    # ... and the fetch failed
    revs.append(emitter._build_payload()['fcDetailRev'])
    api['111'] = {'flagAPI': 0, '24Hrs': response}                # ... back
    revs.append(emitter._build_payload()['fcDetailRev'])
    assert len(set(revs)) == 1
    assert _today(emitter)['obs'] is not None


def test_a_record_is_not_held_forever(make_emitter, monkeypatch):
    emitter, _ = _with_history(make_emitter, monkeypatch)
    emitter._build_payload()
    emitter.app.obsParser.api_data['111'] = {'flagAPI': 0}
    real = time.time
    monkeypatch.setattr(ae.time, 'time', lambda: real() + ae.HISTORY_HOLD_SEC + 120)
    emitter._build_payload()
    assert _today(emitter)['obs'] is None


def test_the_barograph_is_held_across_the_same_window(make_emitter, monkeypatch):
    from lib import derived_variables as derive
    emitter, response = _with_history(make_emitter, monkeypatch)
    del emitter._baro_series                                     # the real one this time
    monkeypatch.setattr(derive, 'SLP', lambda p, device, config: [p[0], 'mb'], raising=False)
    series = emitter._baro_series()
    assert series
    emitter._baro_series_t = 0.0                                 # due for a re-read
    emitter.app.obsParser.api_data['111'] = {'flagAPI': 0}
    assert emitter._baro_series() == series                      # not [] for a tick
