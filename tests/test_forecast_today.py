""" lib/forecast.py takes today's high, low and precipitation chance from the
daily forecast for the station's own date. It used to take them from the day of
the next hourly forecast, so in the last hour before midnight the console showed
tomorrow's figures as today's (seen live: "High 54°" at 11:26 PM on a day that
peaked at 48.6°).

Drives the real parse_forecast against a BetterForecast-shaped response with
the clock pinned; Kivy is stubbed by conftest.
"""

from datetime import datetime as real_datetime

import pytest
import pytz

from lib import forecast as fc
from tests.fixtures.config import make_config

TZ = pytz.timezone('America/Los_Angeles')


def _response(today):
    """ Hourly forecasts start each hour from 1 AM today; daily rows for today
    and tomorrow with distinct highs and lows (degrees C). """
    start = int(TZ.localize(real_datetime(today.year, today.month, today.day, 1)).timestamp())
    hourly = []
    for h in range(36):
        t = start + h * 3600
        local = real_datetime.fromtimestamp(t, TZ)
        hourly.append({'time': t, 'local_day': local.day, 'air_temperature': 8.0,
                       'wind_avg': 2.0, 'wind_gust': 4.0, 'wind_direction': 180,
                       'icon': 'cloudy', 'conditions': 'Cloudy',
                       'precip_probability': 10, 'precip': 0.0, 'precip_type': 'rain'})
    tomorrow = real_datetime.fromtimestamp(start + 86400, TZ)
    daily = [{'day_num': today.day, 'air_temp_high': 9.0, 'air_temp_low': 2.0, 'precip_probability': 5},
             {'day_num': tomorrow.day, 'air_temp_high': 12.0, 'air_temp_low': 5.0, 'precip_probability': 70}]
    return {'forecast': {'hourly': hourly, 'daily': daily}}


def _parse_at(monkeypatch, local_dt, response):
    now = TZ.localize(local_dt)

    class FixedDatetime(real_datetime):
        @classmethod
        def now(cls, tz=None):
            return now.astimezone(tz) if tz else now.replace(tzinfo=None)

    monkeypatch.setattr(fc, 'datetime', FixedDatetime)
    monkeypatch.setattr(fc.UNIX, 'time', lambda: now.timestamp())
    f = fc.forecast.__new__(fc.forecast)
    f.app = type('App', (), {})()
    f.app.config = make_config(Units={'Temp': 'c', 'Precip': 'mm', 'Wind': 'mps', 'Direction': 'degrees'},
                               Display={'TimeFormat': '24 hr'}, System={'Hardware': 'Pi4'})
    f.met_data = {'Response': response}
    f.update_display = lambda: None
    f.parse_forecast()
    return f.met_data


@pytest.mark.parametrize('hour, minute', [(14, 0), (23, 0), (23, 30), (23, 59)])
def test_today_keeps_its_own_high_and_low_until_midnight(monkeypatch, hour, minute):
    day = real_datetime(2026, 11, 28)
    met = _parse_at(monkeypatch, real_datetime(2026, 11, 28, hour, minute), _response(day))
    assert met['highTemp'][0] == '9' and met['lowTemp'][0] == '2'
    assert met['PrecipDay'][0] == '5'


def test_after_midnight_today_is_the_new_day(monkeypatch):
    day = real_datetime(2026, 11, 28)
    met = _parse_at(monkeypatch, real_datetime(2026, 11, 29, 0, 30), _response(day))
    assert met['highTemp'][0] == '12' and met['lowTemp'][0] == '5'


def test_a_response_without_today_falls_back_to_the_next_forecast_day(monkeypatch):
    day = real_datetime(2026, 11, 28)
    response = _response(day)
    response['forecast']['daily'] = response['forecast']['daily'][1:]   # only tomorrow's row
    met = _parse_at(monkeypatch, real_datetime(2026, 11, 28, 23, 30), response)
    assert met['highTemp'][0] == '12'
