""" Regressions for the 2026-12-23 review, one per defect, engine side. """
import importlib.util
import json
import os
import subprocess
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
import pytz

from lib import almanac_day_detail as dd
from lib import almanac_emit as ae
from lib import derived_variables as derive
from lib import nws_warnings as nw
from lib import radar_http
from tests.fixtures import obs_scenarios as scn
from tests.fixtures.config import make_config

PT = pytz.timezone('America/Los_Angeles')
E = ae.AlmanacEmitter


def load_serve(tmp_path, monkeypatch):
    monkeypatch.setenv('WFP_DATA', str(tmp_path / 'wx.json'))
    monkeypatch.setenv('WFP_WEB', str(tmp_path))
    spec = importlib.util.spec_from_file_location('almanac_serve_dec23', 'design/almanac/kiosk/serve.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, 'WEB', str(tmp_path))
    return module


def at(*ymdhm, tz=PT):
    return tz.localize(datetime(*ymdhm))


# ---- hero curve -------------------------------------------------------------
def test_todays_hours_stay_inside_the_printed_high_and_low():
    now = at(2026, 12, 23, 9, 21)
    noon, six_am = at(2026, 12, 23, 12).timestamp(), at(2026, 12, 24, 6).timestamp()
    got = E._hero_hourly(((noon, 44.5), (six_am, 46.5)), now, PT, 32.0, 43.0)
    assert got[0][1:] == [43.0, 12]            # today is held to HIGH 43
    assert got[1][1:] == [46.5, 30]            # tomorrow is not today's business


@pytest.mark.parametrize('day,offset_h', [((2026, 11, 1), -7), ((2027, 3, 14), -8)], ids=['fall', 'spring'])
def test_hours_land_on_the_clock_on_a_daylight_saving_day(day, offset_h):
    """ Open-Meteo stamps the whole reply at the offset in force when asked
    (just after midnight here). 4 PM on the wall must publish as hour 16. """
    now = at(*day, 0, 30)
    peak = at(*day, 16).timestamp()
    start = datetime(*day)
    times = [(start + timedelta(hours=h)).strftime('%Y-%m-%dT%H:%M') for h in range(48)]
    temps = [70.0 if (start + timedelta(hours=h) - timedelta(hours=offset_h)).replace(tzinfo=timezone.utc).timestamp() == peak
             else 50.0 for h in range(48)]
    pts = E._fc_hourly_from({'time': times, 'temperature_2m': temps}, now.timestamp(), PT, offset_h * 3600)
    out = E._hero_hourly(pts, now, PT, None, None)
    assert [p[2] for p in out if p[1] == 70.0] == [16]
    midnight = at(*(datetime(*day) + timedelta(days=1)).timetuple()[:3]).timestamp()
    assert [p[2] for p in out if p[0] == midnight] == [24]


# ---- a station silent across midnight ----------------------------------------
def silent(make_emitter, age):
    now = time.time()
    data = scn.all_none()
    data['Obs'] = dict(data['Obs'], **{
        'obsTs': now - age, 'outTempMin': [30.0, '°F', '3:00'], 'outTempMax': [61.0, '°F', '14:00'],
        'TodayRain': [1.2, 'in'], 'MaxGust': [40.0, 'mph'], 'StrikesToday': [9, 'count'], 'peakSun': [3.0, 'hrs']})
    data['Met'] = dict(data['Met'], **{'lowTemp': [30.0, '°F'], 'highTemp': [38.0, '°F']})
    return make_emitter(data, config=make_config())._build_payload()


def test_yesterdays_extremes_are_not_todays_forecast(make_emitter):
    p = silent(make_emitter, 26 * 3600)
    assert p['fcHigh'] == 38.0 and p['obsHigh'] is None and p['obsHighTime'] is None
    assert [p[k] for k in ae.DAY_FIGURES] == [None] * len(ae.DAY_FIGURES)


def test_a_reporting_station_keeps_its_figures(make_emitter):
    p = silent(make_emitter, 0)
    assert p['fcHigh'] == 61.0 and p['obsHigh'] == 61.0 and p['rainToday'] == 1.2


def test_a_restart_does_not_carry_yesterdays_figures(make_emitter):
    e = make_emitter(scn.all_none(), config=make_config())
    noon = at(2026, 12, 23, 1)
    e._carried = {'obsTs': at(2026, 12, 22, 23).timestamp(), 'fcHigh': 61.0, 'rainToday': 1.2, 'aqi': 4}
    e._started_at = noon.timestamp()
    p = e._carry_forward({'obsTs': None, 'fcHigh': None, 'rainToday': None, 'aqi': None}, noon.timestamp(), noon, PT)
    assert p['fcHigh'] is None and p['rainToday'] is None and p['aqi'] == 4


def test_band_and_hero_round_a_half_degree_the_same_way():
    assert E._unify_today([{'today': True, 'lo': 1, 'hi': 2}], 30.5, 48.5)[0] == {'today': True, 'lo': 31, 'hi': 49}


# ---- alerts -------------------------------------------------------------------
def alert(event, onset=None, ends=None, expires=None, vtec=None, **k):
    iso = lambda t: t.isoformat() if t else None
    return dict(event=event, onset=iso(onset), ends=iso(ends), expires=iso(expires), areaDesc='King, WA',
                status='Actual', messageType='Alert', parameters={'VTEC': [vtec]} if vtec else {}, **k)


def test_every_active_type_is_counted_and_three_rotate(make_emitter):
    e = make_emitter(scn.all_none(), config=make_config())
    later = datetime.now(timezone.utc) + timedelta(hours=9)
    feats = tuple(alert(n, ends=later) for n in ('Winter Storm Warning', 'High Wind Warning', 'Flood Watch',
                                                 'Coastal Flood Advisory', 'Dense Fog Advisory'))
    e._alerts_result = ae._AlertsResult(None, feats, time.time())
    p = e._build_payload()
    assert len(p['alerts']) == 3 and p['alertCount'] == 5


def when(make_emitter, prop, now):
    got = make_emitter(scn.all_none(), config=make_config())._process_alerts([prop], now.timestamp(), PT)
    return got[0]['whenText'] if got else None


def test_an_alerts_message_expiry_is_not_the_hazards_end(make_emitter):
    now, soon = at(2026, 12, 23, 9), at(2026, 12, 23, 18, 15)
    river = alert('Flood Warning', onset=at(2026, 12, 22, 9), expires=soon,
                  vtec='/O.CON.KSEW.FL.W.0021.000000T0000Z-000000T0000Z/')
    assert when(make_emitter, river, now) == 'until further notice'
    air = alert('Air Quality Alert', onset=at(2026, 12, 22, 9), expires=soon)      # no VTEC: expires is its end
    assert when(make_emitter, air, now) == 'until Wed 6:15 PM' or when(make_emitter, air, now) == 'until Wed 18:15'


def test_an_alert_that_has_not_begun_says_when_it_does(make_emitter):
    text = when(make_emitter, alert('Wind Advisory', onset=at(2026, 12, 25, 6), ends=at(2026, 12, 25, 22),
                                    expires=at(2026, 12, 24, 2)), at(2026, 12, 23, 9))
    assert text.startswith('Fri 6') or text.startswith('Fri 06'), text


def test_a_cancelled_alert_leaves_the_strip(make_emitter):
    gone = alert('Winter Storm Warning', ends=at(2026, 12, 24, 9))
    gone['messageType'] = 'Cancel'
    assert when(make_emitter, gone, at(2026, 12, 23, 9)) is None


# ---- air quality, station record, snow ------------------------------------------
def test_the_air_quality_outlook_asks_past_midnight():
    src = Path('lib/almanac_emit.py').read_text()
    assert "&hourly=us_aqi,pm2_5&forecast_days=2&" in src
    now = at(2026, 12, 23, 20)
    times = [(datetime(2026, 12, 23) + timedelta(hours=h)).isoformat() for h in range(48)]
    vals = [40 if h < 24 else 130 for h in range(48)]
    got = E._aqi_forecast_summary({'time': times, 'us_aqi': vals}, now.timestamp(), PT, 40)
    assert got[3] == 'rising' and got[1] == 130


def test_the_mornings_record_survives_an_outage(make_emitter, monkeypatch):
    e = make_emitter(scn.all_none(), config=make_config())
    now = time.time()
    rows = [[int(now - 60 * i)] + [0] * 20 for i in range(300)]
    st = e.app.config['Station']
    blob = SimpleNamespace(json=lambda: {'obs': rows})
    e.app.obsParser = SimpleNamespace(api_data={st['TempestID'] or st['TempestSN']: {'24Hrs': blob}})
    monkeypatch.setitem(e.app.config['System'], 'rest_api', '1')
    assert e._today_history(e.app.config, now)['rows'] is rows
    late = e._today_history(e.app.config, now + 3 * 3600)      # same payload: nothing new has arrived
    assert late and late['rows'] is rows


def past(snowed, wet=False):
    t0 = at(2026, 12, 23).timestamp()
    obs = {'intv': [[t0 + 3600 * (i + 1), 0.2 if wet else 0.0, 1, 2, 90] for i in range(9)], 'gaps': [], 'peak': None}
    return dd.past_words(obs, PT, '12 hr', {'temp': 'F', 'precip': 'in', 'wind': 'mph'}, snowed)


def test_snow_the_gauge_cannot_feel_is_not_a_dry_morning():
    assert past(True) == 'No rain so far, but the gauge cannot feel snow'
    assert past(False) == 'Dry so far'
    assert 'gauge' not in past(True, wet=True)


# ---- New Year ----------------------------------------------------------------------
def test_december_ends_when_january_begins(monkeypatch):
    """ With no yearly total loaded, only the monthly rule can start January. """
    eve, new_year = at(2026, 12, 31, 23, 59), at(2027, 1, 1, 0, 1)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return new_year.astimezone(tz)
    monkeypatch.setattr(derive, 'datetime', Clock)
    monkeypatch.setattr(derive, 'time', SimpleNamespace(time=new_year.timestamp))
    config = make_config(System={'nc_rain': '0', 'stats_endpoint': '0', 'rest_api': '1'},
                         Station={'SkyID': '', 'SkySN': ''})
    was, none = eve.timestamp(), [None, 'mm', None, None]
    rain = {'today': [5.0, 'mm', 5.0, was], 'yesterday': [0.0, 'mm', 0.0, was], 'month': [105.0, 'mm', 100.0, was], 'year': none}
    got = derive.rain_accumulation([0.2, 'mm'], [0.2, 'mm'], rain, '111', {'111': {}}, config)
    assert got['month'][0] == pytest.approx(0.2)
    strikes = {'today': [4, 'count', 4, was], 'month': [12, 'count', 12, was], 'year': [None, 'count', None, None]}
    assert derive.strike_count([0, 'count'], strikes, '111', {'111': {}}, config)['month'][0] == 0


def test_a_missing_forecast_high_does_not_flatten_the_curve(make_emitter):
    """ WeatherFlow's fetch failed: HIGH is then only the warmest reading so far. """
    data, now = scn.all_none(), time.time()
    data['Obs'] = dict(data['Obs'], obsTs=now, outTempMin=[30.0, '°F', '3:00'], outTempMax=[34.0, '°F', '9:00'])
    e = make_emitter(data, config=make_config())
    e._fc_result = e._fc_result._replace(hourly=((int(now) + 60, 41.0),), ts=now)
    p = e._build_payload()
    assert p['fcHigh'] == 34.0 and p['fcHourly'][0][1] == 41.0


def test_merged_alerts_are_in_effect_once_any_of_them_is(make_emitter):
    now = at(2026, 12, 23, 9)
    active = alert('Winter Storm Warning', onset=at(2026, 12, 23, 1), ends=at(2026, 12, 26, 4))
    later = alert('Winter Storm Warning', onset=at(2026, 12, 24, 13), ends=at(2026, 12, 24, 22))
    for feats in ([active, later], [later, active]):
        got = make_emitter(scn.all_none(), config=make_config())._process_alerts(feats, now.timestamp(), PT)
        assert len(got) == 1 and got[0]['whenText'].startswith('until Thu')


def test_the_current_hour_is_kept_in_a_half_hour_zone():
    tz = pytz.timezone('Asia/Kolkata')
    now = tz.localize(datetime(2026, 12, 23, 9, 40)).timestamp()
    times = [f'2026-12-23T{h:02d}:00' for h in range(24)]
    got = E._fc_hourly_from({'time': times, 'temperature_2m': [1.0] * 24}, now, tz, 19800)
    assert got[0][0] == int(tz.localize(datetime(2026, 12, 23, 9)).timestamp())


# ---- NWS warning outlines ------------------------------------------------------------
def test_one_failed_lookup_does_not_end_the_warnings(make_emitter, monkeypatch):
    import socket
    import urllib.request
    calls = []

    def resolver(*a, **k):
        calls.append(a)
        raise socket.gaierror(-3, 'Temporary failure in name resolution')
    monkeypatch.setattr(radar_http.socket, 'getaddrinfo', resolver)
    radar = make_emitter(scn.all_none(), config=make_config()).radar
    for n in (1, 2, 3):
        with pytest.raises(OSError):
            radar._warnings_open(urllib.request.Request('https://api.weather.gov/alerts/active'))
        assert len(calls) == n                 # asked again, not refused from memory


def test_warnings_return_within_a_minute_of_the_network():
    t = nw.Tracker()
    for _ in range(8):
        t.failed(1000.0, 'no route', local=True)
    assert t.next_due(1000.0, True, 'u') == 1000.0 + nw.LOCAL_RETRY_SEC
    t.failed(1000.0, 'HTTP 503')                # the server's own first failure: its backoff starts at the start
    assert t.next_due(1000.0, True, 'u') == 1000.0 + nw.RETRY_BASE_SEC


def test_the_camera_sequence_is_compared_within_one_engine_run_only():
    html = Path('design/almanac/console_live.html').read_text()
    line = next(x for x in html.splitlines() if 'r.intent?.seq<radarView.data.intent.seq' in x)
    js = f'''function drops(held,r){{const radarView={{data:held}};{line.strip()} return false}}
      const f=(...a)=>drops(...a)===undefined;
      const h={{engineId:"a",intent:{{seq:179850000000}}}};
      console.log(JSON.stringify([f(h,{{engineId:"b",intent:{{seq:0}}}}),f(h,{{engineId:"a",intent:{{seq:5}}}})]))'''
    out = subprocess.run(['node', '-e', js], capture_output=True, text=True, timeout=10)
    assert json.loads(out.stdout) == [False, True], out.stderr


# ---- server and launcher -----------------------------------------------------------------
BROWSER = 'Mozilla/5.0 (Macintosh) Chrome/150'


@pytest.mark.parametrize('headers,foreign', [
    ({'User-Agent': BROWSER, 'Referer': 'http://evil.example/'}, True),       # <img> on plain HTTP: no Fetch metadata
    ({'User-Agent': BROWSER}, True),
    ({'User-Agent': BROWSER, 'X-Almanac-Page': '1'}, False),                  # the console's own poll
    ({'User-Agent': BROWSER, 'X-Almanac-Page': '1', 'Sec-Fetch-Site': 'cross-site'}, True),
    ({'User-Agent': 'curl/8.7'}, False), ({}, False)])
def test_a_browser_that_is_not_the_console_cannot_steer(tmp_path, monkeypatch, headers, foreign):
    assert load_serve(tmp_path, monkeypatch)._cross_site(headers) is foreign


def test_the_console_names_itself_on_every_poll():
    assert 'headers: { "X-Almanac-Page": "1" }' in Path('design/almanac/console_live.html').read_text()


def test_half_a_page_is_never_served(tmp_path, monkeypatch):
    serve = load_serve(tmp_path, monkeypatch)
    whole = Path('design/almanac/console_live.html').read_bytes()
    (tmp_path / 'index.html').write_bytes(whole[:len(whole) // 2])
    serve._load_page()
    assert serve._page[1].rstrip().endswith(b'</html>')


def test_a_failed_page_copy_keeps_the_last_good_page(tmp_path):
    sh = Path('design/almanac/kiosk/almanac-kiosk.sh').read_text()
    block = sh[sh.index('cp -f "$APP/design/almanac/console_live.html"'):]
    block = block[:block.index('ln -sf ')]
    (tmp_path / 'index.html').write_text('good')
    stub = 'cp(){ printf half > "${!#}"; return 1; }\n'
    subprocess.run(['bash', '-c', stub + block], env={**os.environ, 'APP': '.', 'WEB': str(tmp_path)}, check=True,
                   capture_output=True)
    assert (tmp_path / 'index.html').read_text() == 'good' and not (tmp_path / 'index.html.new').exists()
