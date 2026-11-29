""" lib/forecast.py takes today's high, low and precipitation chance from the
daily forecast for the station's own date.

What the BetterForecast API really sends (checked against the live API at
11:55 PM station time, 2026-11-28): in the last hour before midnight the
response no longer contains today at all. Its first daily row is tomorrow and
its first hourly forecast starts at midnight. The old code took the day of that
first hourly forecast, so the console showed tomorrow's figures as today's
("High 54°" on a day that peaked at 48.6°). The fix keeps today's row from the
last response that carried it, and leaves the figures unknown when there was
none, never tomorrow's.

Drives the real parse_forecast with the clock pinned; Kivy is stubbed by conftest.
"""

from datetime import datetime as real_datetime, timedelta

import pytz

from lib import forecast as fc
from tests.fixtures.config import make_config

TZ = pytz.timezone('America/Los_Angeles')
DAY = real_datetime(2026, 11, 28)
# (high, low, chance) per local date, degrees C
DAILY = {28: (9.0, 2.0, 5), 29: (12.0, 4.0, 80), 30: (9.0, 7.0, 90)}


def _response(local_now):
    """ A response as the API builds it at `local_now`: hourly forecasts from the
    next whole hour, daily rows from the day of the first hourly forecast. """
    first = (local_now.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1))
    start = int(TZ.localize(first).timestamp())
    hourly = []
    for h in range(36):
        t = start + h * 3600
        local = real_datetime.fromtimestamp(t, TZ)
        hourly.append({'time': t, 'local_day': local.day, 'air_temperature': 8.0,
                       'wind_avg': 2.0, 'wind_gust': 4.0, 'wind_direction': 180,
                       'icon': 'cloudy', 'conditions': 'Cloudy',
                       'precip_probability': 10, 'precip': 0.0, 'precip_type': 'rain'})
    first_day = first.day
    daily = [{'day_num': d, 'air_temp_high': hi, 'air_temp_low': lo, 'precip_probability': pp}
             for d, (hi, lo, pp) in DAILY.items() if d >= first_day]
    return {'forecast': {'hourly': hourly, 'daily': daily}}


def _console():
    f = fc.forecast.__new__(fc.forecast)
    f.app = type('App', (), {})()
    f.app.config = make_config(Units={'Temp': 'c', 'Precip': 'mm', 'Wind': 'mps', 'Direction': 'degrees'},
                               Display={'TimeFormat': '24 hr'}, System={'Hardware': 'Pi4'})
    f.met_data = {}
    f.update_display = lambda: None
    return f


def _parse_at(monkeypatch, f, local_dt, response=None):
    now = TZ.localize(local_dt)

    class FixedDatetime(real_datetime):
        @classmethod
        def now(cls, tz=None):
            return now.astimezone(tz) if tz else now.replace(tzinfo=None)

    monkeypatch.setattr(fc, 'datetime', FixedDatetime)
    monkeypatch.setattr(fc.UNIX, 'time', lambda: now.timestamp())
    f.met_data['Response'] = response if response is not None else _response(local_dt)
    f.parse_forecast()
    return f.met_data['highTemp'][0], f.met_data['lowTemp'][0], f.met_data['PrecipDay'][0]


def test_the_api_drops_today_in_its_last_hour():
    """ The fixture follows the live API: at 11:30 PM there is no row for today. """
    r = _response(DAY.replace(hour=23, minute=30))
    assert [d['day_num'] for d in r['forecast']['daily']][0] == 29
    assert r['forecast']['hourly'][0]['local_day'] == 29


def test_today_keeps_its_own_figures_through_its_last_hour(monkeypatch):
    f = _console()
    assert _parse_at(monkeypatch, f, DAY.replace(hour=14)) == ('9', '2', '5')
    assert _parse_at(monkeypatch, f, DAY.replace(hour=22)) == ('9', '2', '5')
    # the 11 PM fetch no longer carries today: the row kept from 10 PM stands
    assert _parse_at(monkeypatch, f, DAY.replace(hour=23, minute=5)) == ('9', '2', '5')
    assert _parse_at(monkeypatch, f, DAY.replace(hour=23, minute=59)) == ('9', '2', '5')


def test_after_midnight_today_is_the_new_day(monkeypatch):
    f = _console()
    _parse_at(monkeypatch, f, DAY.replace(hour=22))
    assert _parse_at(monkeypatch, f, real_datetime(2026, 11, 29, 0, 30)) == ('12', '4', '80')


def test_without_a_row_for_today_the_figures_are_unknown_not_tomorrows(monkeypatch):
    """ Started at 11:30 PM: no earlier response ever carried today. """
    assert _parse_at(monkeypatch, _console(), DAY.replace(hour=23, minute=30)) == ('-', '-', '-')


def test_a_kept_row_never_outlives_its_day(monkeypatch):
    """ Yesterday's kept row cannot stand in for a later day with no row. """
    f = _console()
    _parse_at(monkeypatch, f, DAY.replace(hour=22))
    late = _response(real_datetime(2026, 11, 29, 23, 30))
    late['forecast']['daily'] = [d for d in late['forecast']['daily'] if d['day_num'] != 29]
    assert _parse_at(monkeypatch, f, real_datetime(2026, 11, 29, 23, 30), late) == ('-', '-', '-')
