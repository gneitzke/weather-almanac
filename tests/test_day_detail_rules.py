""" The day-detail plate's data and words (lib/almanac_day_detail.py).

Pins the two clocks that would each move things by an hour: Open-Meteo's
precipitation, probability and gusts describe the hour BEFORE their stamp
(so a calendar day owns the intervals ending 01:00..24:00), and timezone=auto
stamps sit at one fixed offset (so a daylight-saving day is turned into true
epochs, 23 or 25 hours long). Then the rules that write the sentence: every
claim comes from the numbers the plate draws, and each kind of day (dry,
calm, all day, brief, on and off, snow, storm, flat, today) reads right.
"""
import json
from datetime import date, datetime, timedelta

import pytest
import pytz

from lib import almanac_day_detail as dd
from tests.fixtures import day_detail_week as wk

TZ = pytz.timezone('America/Los_Angeles')
START = date(2026, 11, 28)
UNITS = {'temp': 'F', 'precip': 'in', 'wind': 'mph'}


def _at(y, m, d, h=0, mi=0):
    return int(TZ.localize(datetime(y, m, d, h, mi)).timestamp())


def _doc(days=None, start=START, now=None, style='12 hr', units=UNITS, hi_lo_today=None, rain_unit='in'):
    if days is not None:
        days = list(days) + [_plain(len(days))]     # the next day's 00:00 slot closes the last one
    om = wk.response(start, TZ, days=days, rain_unit=rain_unit)
    parsed = dd.parse(om, TZ)
    rows = wk.band_rows(om, start.isoformat(), hi_lo_today)
    now = now if now is not None else _at(start.year, start.month, start.day) - 3600   # the evening before
    return dd.build(rows, parsed, TZ, style, units, now, now - 600), rows


def _day(doc, iso):
    return next(d for d in doc['days'] if d['date'] == iso)


def _plain(day, **kw):
    """ A quiet day to vary one thing at a time. """
    base = dict(code=3, T=[45.0] * 24, P=[0] * 24, POP=[5] * 24, W=[8] * 24, G=[24] * 24, D=[180] * 24, C=[3] * 24)
    base.update(kw)
    return base


# ---------------------------------------------------------------- the clocks
def test_preceding_hour_values_belong_to_the_hour_before_their_stamp():
    """ Rain stamped 00:00 fell between 11 PM and midnight: it is the previous
    day's last hour, not the next day's first. """
    late = _plain(0, P=[0] * 23 + [0.05], POP=[5] * 23 + [80], C=[3] * 23 + [61])
    doc, _ = _doc(days=[late, _plain(1), _plain(2)])
    d0, d1 = _day(doc, '2026-11-28'), _day(doc, '2026-11-29')
    assert d0['intv'][-1][0] == _at(2026, 11, 29) and d0['intv'][-1][1] == 0.05
    assert all(p[1] == 0 for p in d1['intv'])
    assert d0['lede'].startswith('A brief shower between 11') and 'midnight' in d0['lede']


def test_the_peak_gust_is_timed_as_the_hour_it_blew_in():
    doc, _ = _doc()
    mon = _day(doc, '2026-11-30')
    g = mon['marks']['gust']
    assert (g['t0'], g['t1']) == (_at(2026, 11, 30, 16), _at(2026, 11, 30, 17))
    assert g['value'] == 38 and g['label'] == '38 mph, 4 to 5 PM'
    assert mon['facts']['wind']['note'] == 'from the SW, strongest 4 to 5 PM'


def test_instants_run_midnight_to_midnight_and_intervals_end_one_to_twenty_four():
    doc, _ = _doc()
    mon = _day(doc, '2026-11-30')
    assert [p[0] for p in mon['inst']] == [_at(2026, 11, 30) + 3600 * i for i in range(25)]
    assert [p[0] for p in mon['intv']] == [_at(2026, 11, 30) + 3600 * i for i in range(1, 25)]


def test_fixed_offset_stamps_become_true_epochs_across_the_fall_back():
    """ Open-Meteo sends every stamp at the offset in force when asked (PDT);
    after 2 AM on 1 Nov 2026 those wall times are an hour off. The day still
    comes out as the station's real 25 hours, ticks on its real wall clock. """
    doc, _ = _doc(days=[_plain(i) for i in range(4)], start=date(2026, 10, 30))
    sun = _day(doc, '2026-11-01')
    assert sun['hourly'] is True
    assert sun['end'] - sun['start'] == 25 * 3600
    assert len(sun['intv']) == 25
    assert [datetime.fromtimestamp(t, TZ).hour for t, _ in sun['ticks'][:-1]] == [0, 3, 6, 9, 12, 15, 18, 21]
    assert [label for _, label in sun['ticks']][:3] == ['midnight', '3 AM', '6 AM']


def test_the_spring_forward_day_is_23_hours_and_skips_no_tick_it_has():
    doc, _ = _doc(days=[_plain(i) for i in range(4)], start=date(2027, 3, 13))
    sun = _day(doc, '2027-03-14')
    assert sun['end'] - sun['start'] == 23 * 3600 and len(sun['intv']) == 23
    assert all(datetime.fromtimestamp(t, TZ).minute == 0 for t, _ in sun['ticks'])


def test_epoch_stamps_and_a_missing_offset_are_both_understood():
    om = wk.response(START, TZ, days=[_plain(0), _plain(1)])
    as_epochs = dict(om, hourly=dict(om['hourly'], time=[
        dd._epoch(t, om['utc_offset_seconds'], TZ) for t in om['hourly']['time']]))
    no_offset = {k: v for k, v in om.items() if k != 'utc_offset_seconds'}
    a, b, c = dd.parse(om, TZ), dd.parse(as_epochs, TZ), dd.parse(no_offset, TZ)
    assert a[0] == b[0] == c[0]          # outside DST changes the station clock agrees


def test_junk_is_skipped_and_an_empty_block_is_none():
    assert dd.parse({}, TZ) is None
    assert dd.parse({'hourly': {'time': ['nonsense', None]}}, TZ) is None
    om = wk.response(START, TZ, days=[_plain(0), _plain(1)])
    om['hourly']['temperature_2m'][5] = 'warm'
    om['hourly']['wind_gusts_10m'][6] = float('nan')
    hours, _ = dd.parse(om, TZ)
    assert hours[5][1] is None and hours[6][5] is None


def test_a_day_the_hourly_forecast_does_not_cover_is_daily_only():
    """ The last listed day needs the NEXT day's 00:00 slot; without it the
    plate shows the band's figures alone rather than a short day. """
    om = wk.response(START, TZ, days=[_plain(0), _plain(1), _plain(2)])
    rows = wk.band_rows(om, START.isoformat())
    for key in om['hourly']:
        om['hourly'][key] = om['hourly'][key][:60]       # ends at 11 AM on the third day
    doc = dd.build(rows, dd.parse(om, TZ), TZ, '12 hr', UNITS, _at(2026, 11, 28), 0)
    assert [d['hourly'] for d in doc['days']] == [True, True, False]
    assert set(doc['days'][2]) == {'date', 'hourly'}


def test_a_hole_in_the_hourly_data_makes_that_day_daily_only():
    om = wk.response(START, TZ, days=[_plain(0), _plain(1), _plain(2)])
    om['hourly']['precipitation'][30] = None
    rows = wk.band_rows(om, START.isoformat())
    doc = dd.build(rows, dd.parse(om, TZ), TZ, '12 hr', UNITS, _at(2026, 11, 27, 23), 0)
    assert [d['hourly'] for d in doc['days']] == [True, False, False]


# ---------------------------------------------------------------- the band and the plate agree
def test_drawn_temperatures_stay_inside_the_bands_high_and_low():
    """ Today's band row carries WeatherFlow's figures (_unify_today); an
    Open-Meteo hour above them would contradict the band on the same screen. """
    doc, rows = _doc(hi_lo_today=(38, 46))
    today = _day(doc, '2026-11-28')
    temps = [p[1] for p in today['inst'] if p[1] is not None]
    assert min(temps) >= 38 and max(temps) <= 46


def test_the_rows_listed_are_the_bands_rows():
    doc, rows = _doc()
    assert [d['date'] for d in doc['days']] == [r['date'] for r in rows]


# ---------------------------------------------------------------- the words
@pytest.mark.parametrize('kw, lede', [
    (dict(), 'Dry.'),
    (dict(G=[10] * 24), 'Dry and calm.'),
    (dict(POP=[40] * 24), 'Mostly dry.'),
    (dict(G=[38] * 24), 'Dry. Breezy, gusts to 24 mph.'),
    (dict(G=[70] * 24), 'Dry. Windy, gusts to 43 mph overnight.'),
])
def test_dry_days(kw, lede):
    doc, _ = _doc(days=[_plain(0), _plain(1, **kw), _plain(2)])
    assert _day(doc, '2026-11-29')['lede'] == lede


def test_all_day_rain_with_a_real_peak():
    doc, _ = _doc()
    mon = _day(doc, '2026-11-30')
    assert mon['lede'] == 'Rain all day, heaviest from noon to 4 PM. Windy, gusts to 38 mph in the afternoon.'
    assert mon['marks']['rain']['label'] == '0.24 in, noon to 4 PM'
    assert mon['facts']['rain']['note'] == '94% chance · 0.24 in between noon and 4 PM'


def test_steady_drizzle_has_no_heaviest():
    doc, _ = _doc(days=[_plain(0), _plain(1, P=[0.01] * 24, C=[51] * 24), _plain(2)])
    d = _day(doc, '2026-11-29')
    assert d['lede'] == 'Rain all day.' and d['marks']['rain'] is None


def test_a_brief_shower_says_exactly_the_hour_it_falls():
    P = [0] * 24
    P[14] = 0.03                     # the hour ending 3 PM
    doc, _ = _doc(days=[_plain(0), _plain(1, P=P), _plain(2)])
    d = _day(doc, '2026-11-29')
    assert d['lede'] == 'A brief shower between 2 and 3 PM.'
    wet = [p for p in d['intv'] if p[1] > 0]
    assert [p[0] for p in wet] == [_at(2026, 11, 29, 15)]        # the bar the chart draws


@pytest.mark.parametrize('P, lede', [
    ([0] * 9 + [0.02] * 8 + [0] * 7, 'Rain from 9 AM to 5 PM.'),
    ([0.02] * 6 + [0] * 18, 'Rain until 6 AM.'),
    ([0] * 18 + [0.02] * 6, 'Rain from 6 PM on.'),
    ([0.02, 0.02, 0, 0, 0, 0.02, 0.02, 0.02] + [0] * 8 + [0.02] * 3 + [0] * 5, 'Rain on and off.'),
])
def test_spells(P, lede):
    doc, _ = _doc(days=[_plain(0), _plain(1, P=P), _plain(2)])
    assert _day(doc, '2026-11-29')['lede'] == lede


def test_snow_is_called_snow():
    doc, _ = _doc(days=[_plain(0), _plain(1, code=73, T=[30.0] * 24, P=[0.03] * 24, C=[73] * 24), _plain(2)])
    assert _day(doc, '2026-11-29')['lede'] == 'Snow all day.'
    P = [0] * 24
    P[8] = 0.02
    doc, _ = _doc(days=[_plain(0), _plain(1, code=71, P=P, C=[71] * 24), _plain(2)])
    assert _day(doc, '2026-11-29')['lede'] == 'A brief snow shower between 8 and 9 AM.'


def test_freezing_rain_is_named():
    doc, _ = _doc(days=[_plain(0), _plain(1, P=[0.02] * 24, C=[66] * 24), _plain(2)])
    assert _day(doc, '2026-11-29')['lede'] == 'Freezing rain all day.'


def test_a_storm_leads_with_thunder_and_when():
    C = [3] * 24
    C[15:18] = [95, 95, 95]
    P = [0] * 24
    P[15:18] = [0.10, 0.20, 0.05]
    doc, _ = _doc(days=[_plain(0), _plain(1, code=95, P=P, C=C, G=[50] * 24), _plain(2)])
    d = _day(doc, '2026-11-29')
    assert d['lede'].startswith('Thunderstorms possible in the afternoon. Rain from 3 to 6 PM.')
    assert 'Windy, gusts to 31 mph' in d['lede']


def test_a_flat_day_says_so_and_a_swinging_day_does_not():
    doc, _ = _doc(days=[_plain(0), _plain(1, T=[45, 45, 46, 46] * 6), _plain(2, T=wk._diurnal(34, 52))])
    assert _day(doc, '2026-11-29')['facts']['temp']['note'].endswith('little change all day')
    assert 'little change' not in _day(doc, '2026-11-30')['facts']['temp']['note']
    assert _day(doc, '2026-11-30')['facts']['temp']['note'] == 'high around 3 PM'


def test_today_speaks_only_for_the_rest_of_the_day():
    """ At 2:30 PM, rain that fell this morning is history (the station's own
    "so far" figure covers it); the words and figures are about what is left. """
    P = [0.04] * 10 + [0] * 14
    G = [60] * 10 + [12] * 14
    now = _at(2026, 11, 28, 14, 30)
    doc, _ = _doc(days=[_plain(0, P=P, G=G, POP=[90] * 10 + [5] * 14), _plain(1), _plain(2)], now=now)
    t = _day(doc, '2026-11-28')
    assert t['today'] is True and t['nowTs'] == now
    assert t['lede'] == 'Dry and calm for the rest of today.'
    assert t['facts']['rain']['note'] == '5% chance for the rest of today'
    assert t['facts']['wind']['value'] == 7 and t['facts']['wind']['note'].startswith('rest of today: light')
    assert t['facts']['temp']['note'].endswith('for the rest of today')
    assert t['marks']['gust'] is None


def test_today_rain_still_to_come():
    P = [0] * 18 + [0.03] * 6
    doc, _ = _doc(days=[_plain(0, P=P), _plain(1), _plain(2)], now=_at(2026, 11, 28, 10))
    assert _day(doc, '2026-11-28')['lede'] == 'Rain from 6 PM on.'


def test_24_hour_clock():
    doc, _ = _doc(style='24 hr')
    mon = _day(doc, '2026-11-30')
    assert mon['lede'] == 'Rain all day, heaviest from 12:00 to 16:00. Windy, gusts to 38 mph in the afternoon.'
    assert mon['marks']['gust']['label'] == '38 mph, 16:00 to 17:00'
    assert [label for _, label in mon['ticks']][:2] == ['00:00', '03:00']
    assert mon['sun']['riseLabel'] == '07:39'


@pytest.mark.parametrize('cfg, value, label', [
    ('mph', 38, 'mph'), ('lfm', 38, 'mph'), ('kph', 61, 'km/h'), ('kts', 33, 'kts'), ('mps', 17, 'm/s'), ('bft', 7, 'bft'),
])
def test_every_wind_unit_the_console_offers(cfg, value, label):
    """ lib/settings.py Units/Wind: mph, kph, kts, bft, mps, lfm. """
    doc, _ = _doc(units=dict(UNITS, wind=cfg))
    mon = _day(doc, '2026-11-30')
    assert (mon['facts']['wind']['value'], mon['facts']['wind']['unit']) == (value, label)
    assert doc['units']['wind'] == label
    word = f'force {value}' if cfg == 'bft' else f'{value} {label}'
    assert f'gusts to {word}' in mon['lede']


def test_metric_rain_prints_like_the_band():
    doc, _ = _doc(units=dict(UNITS, precip='mm'), rain_unit='mm')
    mon = _day(doc, '2026-11-30')
    assert mon['marks']['rain']['label'] == '6.1 mm, noon to 4 PM'
    assert mon['scale']['rain'] == dd.RAIN_FULL['mm']
    assert dd.precip_unit('cm') == 'mm' and dd.precip_unit('in') == 'in'


def test_beaufort_bounds():
    # m/s: 20 km/h = 5.6 (force 4 starts at 5.5), 61 km/h = 16.9 (7 runs to 17.1), 75 km/h = 20.8 (9)
    assert [dd.wind_from_kmh(k, 'bft') for k in (0, 5, 20, 40, 61, 75, 120, 130)] == [0, 1, 4, 6, 7, 9, 12, 12]


# ---------------------------------------------------------------- the file
def test_revision_follows_what_the_file_depends_on():
    rows = [{'date': '2026-11-28', 'hi': 48, 'lo': 36, 'today': True}]
    now = _at(2026, 11, 28, 10, 5)
    a = dd.revision(1000, now, TZ, '12 hr', UNITS, rows)
    assert a == dd.revision(1000, now + 600, TZ, '12 hr', UNITS, rows)               # same hour
    assert a != dd.revision(1000, now + 3600, TZ, '12 hr', UNITS, rows)              # "rest of today" moved on
    assert a != dd.revision(1001, now, TZ, '12 hr', UNITS, rows)                     # a new fetch
    assert a != dd.revision(1000, now, TZ, '24 hr', UNITS, rows)
    assert a != dd.revision(1000, now, TZ, '12 hr', dict(UNITS, wind='kph'), rows)
    assert a != dd.revision(1000, now, TZ, '12 hr', UNITS, [dict(rows[0], hi=49)])  # WeatherFlow moved today's high


def test_the_document_is_json_and_written_whole(tmp_path):
    doc, _ = _doc()
    path = tmp_path / 'forecast.json'
    dd.write_atomic(str(path), doc)
    assert json.loads(path.read_text()) == json.loads(json.dumps(doc))
    assert [p.name for p in tmp_path.iterdir()] == ['forecast.json']
    assert len(path.read_bytes()) < 40000           # a week, fetched once per open at most


# ---------------------------------------------------------------- the band's own day
def _rows_for(days):
    days = list(days) + [_plain(len(days))]          # the last listed day needs the next 00:00 slot
    om = wk.response(START, TZ, days=days)
    return om, wk.band_rows(om, START.isoformat())


def test_rain_only_in_the_days_last_hour_belongs_to_that_day():
    """ Open-Meteo's daily sum (stamps 00:00..23:00) would put this shower on
    the NEXT date; the band, like the plate's bar, keeps it on its own day. """
    P = [0] * 24
    P[23] = 0.05                                     # 11 PM to midnight on the 28th
    om, rows = _rows_for([_plain(0, P=P, POP=[5] * 23 + [70]), _plain(1), _plain(2)])
    assert om['daily']['precipitation_sum'][:2] == [0.0, 0.05]      # the API's own reading, an hour off
    assert (rows[0]['qpf'], rows[0]['pp']) == (0.05, 70)
    assert (rows[1]['qpf'], rows[1]['pp']) == (0.0, 5)
    doc = dd.build(rows, dd.parse(om, TZ), TZ, '12 hr', UNITS, _at(2026, 11, 27, 22), 0)
    sat = _day(doc, '2026-11-28')
    assert sat['lede'].startswith('A brief shower between 11') and sat['facts']['rain']['hourlyTotal'] == '0.05'


def test_rain_only_in_the_previous_days_last_hour_is_not_this_days():
    P = [0] * 24
    P[23] = 0.05
    om, rows = _rows_for([_plain(0), _plain(1, P=P), _plain(2)])    # 11 PM to midnight on the 29th
    assert rows[2]['qpf'] == 0.0 and rows[1]['qpf'] == 0.05
    assert om['daily']['precipitation_sum'][2] == 0.05              # the API would give it to the 30th


def test_the_days_gust_and_windy_glyph_follow_the_same_hours():
    G = [24] * 24
    G[23] = 50                                       # the only windy hour ends at midnight
    om, rows = _rows_for([_plain(0, G=G), _plain(1), _plain(2)])
    assert om['daily']['wind_gusts_10m_max'][:2] == [24, 50]
    assert (rows[0]['gust'], rows[1]['gust']) == (50, 24)


def test_incomplete_hours_keep_open_meteos_daily_value():
    om = wk.response(START, TZ, days=[_plain(0, P=[0.01] * 24), _plain(1), _plain(2)])
    om['hourly']['precipitation'][7] = None          # one missing hour on the 28th
    om['hourly']['wind_gusts_10m'] = om['hourly']['wind_gusts_10m'][:40]   # gusts stop on the 29th
    rows = wk.band_rows(om, START.isoformat())
    assert rows[0]['qpf'] == om['daily']['precipitation_sum'][0]     # fallback, not a short sum
    assert rows[0]['gust'] == 24 and rows[1]['gust'] == om['daily']['wind_gusts_10m_max'][1]
    assert rows[0]['pp'] == 5                                         # a complete field is still reconciled


def test_a_25_hour_day_sums_25_hours():
    P = [0.01] * 24
    om = wk.response(date(2026, 10, 31), TZ, days=[_plain(0), _plain(1, P=P), _plain(2), _plain(3)])
    rows = wk.band_rows(om, '2026-10-31')
    nov1 = next(r for r in rows if r['date'] == '2026-11-01')
    s, e = dd.day_bounds('2026-11-01', TZ)
    hours = [h for h in dd.parse(om, TZ)[0] if s < h[0] <= e]
    assert len(hours) == 25                          # the real local day, not 24 fixed-offset stamps
    assert nov1['qpf'] == round(sum(h[2] for h in hours), 2) == 0.24


# ---------------------------------------------------------------- the day's condition, on evidence
def _coded(changes, codes_daily=None, unit='in'):
    """ Three plain days and a spare from START; `changes` sets hourly
    (stamp index -> (code, precip in the unit)) exactly as Open-Meteo stamps
    them: index 24 is 00:00 on the second day, the hour BEFORE it. """
    om = wk.response(START, TZ, days=[_plain(i) for i in range(4)], rain_unit=unit)
    for k, (code, p) in changes.items():
        om['hourly']['weather_code'][k] = code
        om['hourly']['precipitation'][k] = p
    for d in range(4):                      # Open-Meteo's own daily code: the worst stamp 00:00..23:00
        om['daily']['weather_code'][d] = max(om['hourly']['weather_code'][d * 24:d * 24 + 24])
    return om, wk.band_rows(om, START.isoformat(), rain_unit=unit)


def test_a_trace_of_drizzle_stamped_midnight_is_not_a_rain_day():
    """ Wed 2 Dec 2026 on the Pi 4: code 51 and 0.004 in stamped 00:00 (the
    evening before) made Open-Meteo's daily code 51, the band and the plate's
    header said Rain, the plate drew none. """
    om, rows = _coded({24: (51, 0.004), 25: (51, 0.004)})
    assert om['daily']['weather_code'][1] == 51                     # what the API says
    assert rows[1]['code'] == 3 and rows[0]['code'] == 3             # what the hours say: overcast, both days
    assert E_tomorrow(rows) is None                                  # and no "Rain tomorrow" either


def E_tomorrow(rows):
    import tests.conftest  # noqa: F401
    from lib.almanac_emit import AlmanacEmitter
    return AlmanacEmitter._tomorrow_hint(rows)


def test_drizzle_in_measurable_hours_is_drizzle():
    om, rows = _coded({k: (53, 0.02) for k in range(34, 40)})
    assert rows[1]['code'] == 53
    assert E_tomorrow(rows) == 'Rain tomorrow'


def test_a_storm_with_real_rain_is_a_storm_and_a_dry_storm_code_is_not():
    om, rows = _coded({40: (95, 0.15), 41: (95, 0.0), 42: (61, 0.03)})
    assert rows[1]['code'] == 95
    om, rows = _coded({40: (95, 0.0), 41: (3, 0.0)})
    assert rows[1]['code'] == 3
    om, rows = _coded({40: (95, 0.0), 41: (61, 0.05)})               # its rain stamped the hour after
    assert rows[1]['code'] == 95


def test_a_snow_day_is_snow():
    om, rows = _coded({k: (73, 0.04) for k in range(30, 44)})
    assert rows[1]['code'] == 73


def test_a_dry_cloudy_day_and_a_fair_one():
    om, rows = _coded({})
    assert rows[1]['code'] == 3
    om, rows = _coded({k: (1, 0.0) for k in range(24, 49)})
    assert rows[1]['code'] == 1


def test_metric_rain_judges_measurable_in_millimetres():
    om, rows = _coded({k: (51, 0.06) for k in range(34, 40)}, unit='mm')    # under 0.1 mm an hour
    assert rows[1]['code'] == 3
    om, rows = _coded({k: (51, 0.2) for k in range(34, 40)}, unit='mm')
    assert rows[1]['code'] == 51


def test_a_wet_hour_without_a_code_keeps_the_daily_code():
    om, _ = _coded({24: (51, 0.004), 30: (61, 0.05)})
    om['hourly']['weather_code'][30] = None                           # wet, and nothing says what fell
    rows = wk.band_rows(om, START.isoformat())
    assert rows[1]['code'] == om['daily']['weather_code'][1] == 61 and rows[0]['code'] == 3


def test_a_dry_hour_without_a_code_is_no_evidence():
    om, _ = _coded({24: (51, 0.004)})
    om['hourly']['weather_code'][30] = None                           # dry: says nothing either way
    rows = wk.band_rows(om, START.isoformat())
    assert rows[1]['code'] == 3 and rows[0]['code'] == 3


def test_the_plate_and_the_band_agree_on_a_trace_day():
    om, rows = _coded({24: (51, 0.004), 25: (51, 0.004)})
    doc = dd.build(rows, dd.parse(om, TZ), TZ, '12 hr', UNITS, _at(2026, 11, 27, 22), 0)
    sun = _day(doc, '2026-11-29')
    assert rows[1]['code'] == 3 and not sun['lede'].startswith(('Rain', 'A brief'))


# ---------------------------------------------------------------- rain or snow, by the water
def _split(changes):
    """ Like _coded, with Open-Meteo's rain/showers split: `changes` maps a
    stamp to (code, precip, liquid); every other hour's water is all rain. """
    om, _ = _coded({k: (c, p) for k, (c, p, _) in changes.items()})
    om['hourly']['rain'] = list(om['hourly']['precipitation'])
    om['hourly']['showers'] = [0.0] * len(om['hourly']['precipitation'])
    om['hourly']['snowfall'] = [0.0] * len(om['hourly']['precipitation'])
    for k, (_, p, liquid) in changes.items():
        om['hourly']['rain'][k] = liquid
        om['hourly']['snowfall'][k] = round((p - liquid) * 7, 3)     # Open-Meteo's 7:1 in inches
    return om, wk.band_rows(om, START.isoformat())


# Thu 10 Dec 2026, as the live API sent it (GFS/HRRR): a wet afternoon of rain,
# then one 'heavy snow' hour at 36 F that was mostly rain by its own split
THURSDAY = {35: (61, 0.087, 0.087), 36: (63, 0.098, 0.098), 37: (63, 0.213, 0.213), 38: (63, 0.114, 0.114),
            39: (55, 0.043, 0.043), 41: (75, 0.339, 0.15), 42: (73, 0.126, 0.102), 43: (71, 0.071, 0.067),
            47: (73, 0.126, 0.102)}


def test_one_heavy_snow_hour_does_not_make_a_rain_day_snow():
    om, rows = _split(THURSDAY)
    assert om['daily']['weather_code'][1] == 75                     # what the API says
    assert rows[1]['code'] == 63                                     # what the water says: moderate rain
    doc = dd.build(rows, dd.parse(om, TZ), TZ, '12 hr', UNITS, _at(2026, 11, 27, 22), 0)
    assert 'snow' not in _day(doc, '2026-11-29')['lede'].lower()


def test_a_day_whose_water_is_mostly_snow_is_still_snow():
    om, rows = _split({k: (73, 0.04, 0.0) for k in range(30, 44)})
    assert rows[1]['code'] == 73
    doc = dd.build(rows, dd.parse(om, TZ), TZ, '12 hr', UNITS, _at(2026, 11, 27, 22), 0)
    assert _day(doc, '2026-11-29')['lede'].startswith('Snow')


def test_a_rain_coded_day_that_falls_as_snow_is_named_snow_at_the_same_intensity():
    om, rows = _split({k: (63, 0.04, 0.005) for k in range(30, 44)})
    assert rows[1]['code'] == 73


def test_without_the_split_the_codes_still_decide():
    om, rows = _coded({k: (c, p) for k, (c, p, _) in THURSDAY.items()})
    assert rows[1]['code'] == 75                                     # older responses keep the old rule


def test_a_storm_still_outranks_the_phase():
    om, rows = _split({40: (95, 0.15, 0.15), 41: (75, 0.4, 0.0)})
    assert rows[1]['code'] == 95



# ---------------------------------------------------------------- mixed days, ice and rime
# Sun 20 Dec 2026, as the live API sent it: 0.74 in of snow's water to 0.41 in
# of rain at 32-36 F. The NWS: "rain and snow, little or no accumulation".
SUNDAY = {k: (73, 0.06, 0.02) for k in range(25, 37)} | {k: (63, 0.09, 0.07) for k in range(37, 43)}


def _plate(om, rows, iso='2026-11-29'):
    return _day(dd.build(rows, dd.parse(om, TZ), TZ, '12 hr', UNITS, _at(2026, 11, 27, 22), 0), iso)


def test_a_day_of_both_is_a_mix_and_says_so():
    om, rows = _split(SUNDAY)
    assert rows[1]['phase'] == 'mix'
    day = _plate(om, rows)
    assert day['phase'] == 'mix' and day['lede'].startswith('Rain and snow')
    snow = day['facts']['snow']
    assert snow['unit'] == 'in' and snow['water'] == '0.60' and snow['rain'] == '0.66'
    assert snow['depth'] == '4'                                       # 0.60 in of water at 7:1
    assert all(p[4] is not None for p in day['intv'])                 # each hour carries its snow's water


def test_a_day_that_is_five_sixths_snow_is_snow():
    om, rows = _split({k: (73, 0.06, 0.01) for k in range(25, 43)})
    assert rows[1]['phase'] == 'snow' and rows[1]['code'] == 73
    day = _plate(om, rows)
    assert day['lede'].startswith('Snow') and day['facts']['snow']['depth'] == '6'


def test_rain_days_carry_no_snow_figure():
    om, rows = _split(THURSDAY)
    day = _plate(om, rows)
    assert rows[1]['phase'] == 'rain' and day['facts']['snow'] is None


def test_freezing_rain_outranks_heavier_rain_and_snow():
    om, rows = _split({k: (61, 0.05, 0.05) for k in range(30, 36)} | {36: (56, 0.02, 0.02)})
    assert rows[1]['code'] == 56                                      # freezing drizzle beats light rain
    om, rows = _split({k: (73, 0.06, 0.0) for k in range(25, 40)} | {40: (66, 0.03, 0.03)})
    assert rows[1]['code'] == 66
    assert _plate(om, rows)['lede'] == 'Snow until 3\u00a0PM, a brief spell of freezing rain between 3 and 4\u00a0PM.'
    assert E_tomorrow(rows) == 'Freezing rain tomorrow'


def test_freezing_fog_is_named():
    om, rows = _coded({k: (48, 0.0) for k in range(25, 49)})
    assert rows[1]['code'] == 48
    assert E_tomorrow(rows) == 'Freezing fog tomorrow'
    om, rows = _coded({k: (45, 0.0) for k in range(25, 49)})
    assert E_tomorrow(rows) == 'Fog tomorrow'


def test_a_mixed_tomorrow_says_rain_and_snow():
    om, rows = _split(SUNDAY)
    assert E_tomorrow(rows) == 'Rain and snow tomorrow'


def test_metric_snowfall_is_in_centimetres():
    om, rows = _split({k: (73, 1.5, 0.2) for k in range(25, 43)})
    for k in range(25, 43):
        om['hourly']['snowfall'][k] = 0.9                             # cm, as Open-Meteo sends with mm
    rows = wk.band_rows(om, START.isoformat(), rain_unit='mm')
    day = _day(dd.build(rows, dd.parse(om, TZ), TZ, '12 hr', dict(UNITS, precip='mm'), _at(2026, 11, 27, 22), 0),
               '2026-11-29')
    assert day['facts']['snow']['unit'] == 'cm' and day['facts']['snow']['depth'] == '16'


# ---------------------------------------------------------------- 2026-12-16 review (Astra, verified by Opus)
def _depth(om, depths):
    """ Snowfall depth set independently of any water ratio. """
    for k, v in depths.items():
        om['hourly']['snowfall'][k] = v
    return om


def test_one_freezing_hour_does_not_make_a_day_of_freezing_rain():
    om, rows = _split({k: (61, 0.05, 0.05) for k in range(25, 48)} | {48: (66, 0.02, 0.02)})
    day = _plate(om, rows)
    assert rows[1]['code'] == 66                                      # the hazard still names the glyph
    assert day['lede'] == 'Rain all day, a brief spell of freezing rain between 11\u00a0PM and midnight.'
    assert day['facts']['ice'] == '0.02'


def test_a_mixed_day_with_ice_keeps_its_rain_and_snow():
    # snow early, rain midday, freezing rain in the afternoon: all three named
    changes = ({k: (73, 0.05, 0.0) for k in range(25, 31)} | {k: (61, 0.04, 0.04) for k in range(31, 36)}
               | {k: (66, 0.03, 0.03) for k in range(36, 40)})
    om, rows = _split(changes)
    day = _plate(om, rows)
    assert day['lede'].startswith('Rain and snow')
    assert 'freezing rain from 11\u00a0AM to 3\u00a0PM' in day['lede']
    snow = day['facts']['snow']
    assert snow['water'] == '0.30' and snow['rain'] == '0.20' and day['facts']['ice'] == '0.12'


def test_a_brief_icy_spell_reads_as_a_spell():
    om, rows = _split({30: (66, 0.03, 0.03)})
    assert _plate(om, rows)['lede'].startswith('A brief spell of freezing rain between')


def test_a_snow_day_without_every_snowfall_depth_still_says_snow():
    om, rows = _split({k: (73, 0.04, 0.0) for k in range(25, 49)})
    om['hourly']['snowfall'][30] = None
    rows = wk.band_rows(om, START.isoformat())
    day = _plate(om, rows)
    snow = day['facts']['snow']
    assert day['phase'] == 'snow' and snow is not None
    assert snow['depth'] is None and snow['water'] == '0.96'


def test_snow_depth_comes_from_the_forecast_not_a_ratio():
    om, rows = _split({k: (73, 0.04, 0.0) for k in range(25, 37)})
    _depth(om, {k: 0.5 for k in range(25, 37)})                       # 12:1, not 7:1
    rows = wk.band_rows(om, START.isoformat())
    assert _plate(om, rows)['facts']['snow']['depth'] == '6'


def test_traces_of_snow_are_not_counted_as_rain():
    changes = {30: (73, 0.02, 0.0), 31: (61, 0.02, 0.02)} | {k: (71, 0.008, 0.0) for k in range(32, 42)}
    om, rows = _split(changes)
    snow = _plate(om, rows)['facts']['snow']
    assert snow['rain'] == '0.02' and snow['water'] == '0.10'


@pytest.mark.parametrize('snow_w,rain_w,n,expect', [
    (0.01, 0.03, 1, 'rain'),          # 0.25000000000000006 by float division
    (0.39, 0.13, 3, 'snow'),          # 0.7499999999999999
    (0.03, 0.01, 1, 'snow'),
    (0.02, 0.02, 1, 'mix'),
])
def test_phase_boundaries_are_inclusive(snow_w, rain_w, n, expect):
    hours = [(i, 0, snow_w + rain_w, 0, 0, 0, 0, 73, rain_w, 0) for i in range(n)]
    assert dd.phase(hours) == expect


def test_a_dry_hour_missing_its_code_cannot_split_band_and_plate():
    om, rows = _split(THURSDAY)
    om['hourly']['weather_code'][27] = None                           # a dry early hour
    rows = wk.band_rows(om, START.isoformat())
    day = _plate(om, rows)
    assert rows[1]['code'] == 63 and E_tomorrow(rows) == 'Rain tomorrow'
    assert 'snow' not in day['lede'].lower()


def test_freezing_fog_on_a_windy_day_is_still_freezing_fog():
    om, rows = _coded({k: (48, 0.0) for k in range(25, 49)})
    for k in range(25, 49):
        om['hourly']['wind_gusts_10m'][k] = 50.0
    rows = wk.band_rows(om, START.isoformat())
    assert rows[1]['gust'] >= 45 and E_tomorrow(rows) == 'Freezing fog tomorrow'


def test_a_storm_in_the_hour_before_midnight_belongs_to_the_day_before():
    # code 95 with rain stamped 00:00 Sunday: the hour 11 PM-midnight Saturday
    om, rows = _coded({24: (95, 0.1)})
    day = _plate(om, rows)
    assert rows[1]['code'] == 3 and E_tomorrow(rows) is None
    assert 'Thunderstorm' not in day['lede']
    assert rows[0]['code'] == 95


# ---------------------------------------------------------------- 2026-12-16 re-review: each type its own hours
def test_a_day_mostly_of_ice_leads_with_the_ice():
    om, rows = _split({k: (66, 0.03, 0.03) for k in range(25, 48)} | {48: (73, 0.03, 0.0)})
    assert _plate(om, rows)['lede'] == ('Freezing rain all day, '            # 23 of 24 hours
                                        'a brief snow shower between 11\u00a0PM and midnight.')


def test_separate_spells_each_keep_their_own_times():
    om, rows = _split({31: (66, 0.03, 0.03), 44: (73, 0.02, 0.0)})
    lede = _plate(om, rows)['lede']
    assert lede == ('A brief spell of freezing rain between 6 and 7\u00a0AM, '
                    'a brief snow shower between 7 and 8\u00a0PM.')


def test_heaviest_names_the_hours_of_what_the_sentence_names():
    # heavy ice midnight-4 AM, then lighter snow 4 AM-4 PM, heaviest snow 10 AM-2 PM
    # the ice hours (0.14 each) are heavier than any four of snow, though
    # snow is the larger total: the old whole-day peak would say midnight-4 AM
    changes = ({k: (67, 0.14, 0.14) for k in range(25, 29)}
               | {k: (73, 0.03, 0.0) for k in range(29, 41)}
               | {k: (75, 0.12, 0.0) for k in range(35, 39)})
    om, rows = _split(changes)
    lede = _plate(om, rows)['lede']
    assert lede.startswith('Snow from 4\u00a0AM to 4\u00a0PM, heaviest from 10\u00a0AM to 2\u00a0PM, '
                           'freezing rain until 4\u00a0AM')


def test_a_dry_hours_freezing_code_does_not_name_a_shower():
    om, rows = _coded({30: (61, 0.05), 40: (66, 0.0)})          # the freezing hour carries no water
    om['hourly']['weather_code'][30] = None                     # and the shower's own code is missing
    rows = wk.band_rows(om, START.isoformat())
    assert 'freezing' not in _plate(om, rows)['lede'].lower()



def test_a_missing_wet_code_does_not_hide_ice_found_elsewhere():
    om, rows = _split({k: (61, 0.05, 0.05) for k in range(30, 36)} | {48: (66, 0.03, 0.03)})
    om['hourly']['weather_code'][31] = None                           # an ordinary rainy hour, uncoded
    rows = wk.band_rows(om, START.isoformat())
    assert rows[1]['code'] == 66 and E_tomorrow(rows) == 'Freezing rain tomorrow'


def test_a_missing_wet_code_does_not_hide_a_storm_found_elsewhere():
    om, rows = _split({k: (61, 0.05, 0.05) for k in range(30, 36)} | {48: (95, 0.03, 0.03)})
    om['hourly']['weather_code'][31] = None
    rows = wk.band_rows(om, START.isoformat())
    assert rows[1]['code'] == 95 and E_tomorrow(rows) == 'Thunderstorms tomorrow'


def test_a_missing_wet_code_still_lets_the_water_decide_rain_or_snow():
    om, rows = _split(THURSDAY)
    om['hourly']['weather_code'][37] = None                           # a wet rain hour, uncoded
    rows = wk.band_rows(om, START.isoformat())
    assert rows[1]['code'] == 63 and E_tomorrow(rows) == 'Rain tomorrow'


def test_freezing_traces_stay_in_the_rain_figure():
    # ten freezing-coded hours of 0.008 in: no hour measurable, so no ice
    om, rows = _split({k: (56, 0.008, 0.008) for k in range(30, 40)})
    day = _plate(om, rows)
    assert rows[1]['code'] != 56 and E_tomorrow(rows) is None
    assert day['lede'].startswith(('Dry', 'Mostly dry')) and day['facts']['ice'] is None


def test_a_trace_of_snow_depth_is_not_printed_as_zero():
    om, rows = _split({40: (73, 0.010, 0.006)})
    om['hourly']['snowfall'][40] = 0.028
    rows = wk.band_rows(om, START.isoformat())
    snow = _plate(om, rows)['facts']['snow']
    assert snow is not None and snow['depth'] is None


def test_showers_count_as_liquid():
    om, rows = _split({k: (80, 0.05, 0.0) for k in range(30, 40)})
    for k in range(30, 40):
        om['hourly']['showers'][k] = 0.05                             # all of it convective rain
        om['hourly']['snowfall'][k] = 0.0
    rows = wk.band_rows(om, START.isoformat())
    assert rows[1]['phase'] == 'rain' and rows[1]['code'] == 80


def test_a_storm_day_publishes_its_phase_too():
    om, rows = _split({40: (95, 0.15, 0.15), 41: (61, 0.1, 0.1)})
    assert rows[1]['code'] == 95 and rows[1]['phase'] == 'rain'


@pytest.mark.parametrize('snow_w,rain_w,leads', [
    (0.02, 0.02, False),              # exactly half: rain leads
    (0.03, 0.01, True),
    (0.1, 0.2 + 0.1, False),
])
def test_snow_leads_only_past_half(snow_w, rain_w, leads):
    hours = [(0, 0, snow_w + rain_w, 0, 0, 0, 0, 73, rain_w, 0)]
    assert dd.snow_leads(hours) is leads



# ---------------------------------------------------------------- 2026-12-16 third review
TRACE_TAIL = ({k: 0.03 for k in range(25, 29)} | {k: 0.01 for k in range(29, 35)}
              | {k: 0.008 for k in range(35, 45)})


@pytest.mark.parametrize('code, liquid_share, noun', [(61, 1.0, 'Rain'), (73, 0.0, 'Snow')])
def test_one_type_days_read_exactly_as_before(code, liquid_share, noun):
    # traces count toward a one-type day's peak as they always did: no
    # "heaviest from midnight to 4 AM" on this day
    om, rows = _split({k: (code, p, round(p * liquid_share, 4)) for k, p in TRACE_TAIL.items()})
    assert _plate(om, rows)['lede'].startswith(f'{noun} until 10\u00a0AM.')


def test_a_day_whose_wet_hours_all_lost_their_codes_is_named_by_its_water():
    om, rows = _split({48: (73, 0.10, 0.0)})
    om['hourly']['weather_code'][48] = None
    rows = wk.band_rows(om, START.isoformat())
    assert rows[1]['code'] == 73 and rows[1]['phase'] == 'snow' and E_tomorrow(rows) == 'Snow tomorrow'


def test_a_wet_hour_coded_as_sky_is_named_by_its_water():
    om, rows = _split({48: (3, 0.10, 0.0)})                         # 'overcast', 0.10 in of snow's water
    assert rows[1]['code'] == 73 and E_tomorrow(rows) == 'Snow tomorrow'


def test_without_the_split_surviving_wet_codes_still_decide():
    om, _ = _coded({k: (61, 0.05) for k in range(30, 36)} | {24: (66, 0.004)})
    om['hourly']['weather_code'][31] = None
    rows = wk.band_rows(om, START.isoformat())
    assert rows[1]['code'] == 61 and E_tomorrow(rows) == 'Rain tomorrow'
