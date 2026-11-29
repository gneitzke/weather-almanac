#!/usr/bin/env python3
""" Click through the day-detail plate on this machine, with a Seattle week of
sample data and the real page, server and day-detail module.

    venv-test/bin/python tools/preview_day_detail.py

opens the console in your browser at the panel's own 1024x600 with the tab bar
on (the kiosk default). Tap a day in the forecast band at the bottom. Today is
mid-afternoon after a wet, gusty morning, so its plate shows the station's own
record up to now and the forecast after it. Monday-style wind and rain is two
days out; a dry day, a brief shower and a calm day are in the same week.
Ctrl-C stops it.

Options: --theme paper|night, --no-tabs, --alert (NWS alerts: a Dense Fog
Advisory today and a Wind Advisory on the windy day, through the engine's own
alert code, so the strip and the plates show them), --alerts-many (also a High
Wind Watch across two days and an open-ended Flood Watch), --alerts-stale (the
alert fetch is 2 hours old),
--stale (the last good forecast is 9 hours old), --missing (no forecast.json:
daily figures only), --no-history (no station record for today), --gap (the
station was offline 2 to 4 AM), --clock HH:MM (the sample station's local
time, default 14:30; its clock is a fixed offset chosen so that it is that
time now), --real-clock (Seattle's actual time instead), --24h (24-hour
clock), --wind kph|kts|mps|bft|mph, --mm (metric rain), --port N, --no-open.

Everything is written to a temporary directory and deleted on exit. Nothing
leaves the machine: the server listens on 127.0.0.1 only.
"""
import argparse
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import webbrowser
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import pytz                                                           # noqa: E402

from lib import almanac_day_detail as dd                              # noqa: E402
from tests.fixtures import day_detail_week as week                    # noqa: E402
import tests.conftest                                                 # noqa: E402,F401  (the Kivy stand-ins the emitter imports)
from lib.almanac_emit import AlmanacEmitter                           # noqa: E402
from tests.fixtures.config import make_config                         # noqa: E402

SEATTLE = pytz.timezone('America/Los_Angeles')
PAGE = ROOT / 'design/almanac/console_live.html'
SERVER = ROOT / 'design/almanac/kiosk/serve.py'
BASE = json.loads((ROOT / 'design/almanac/wx.json').read_text())


def _free_port():
    with socket.socket() as s:
        s.bind(('127.0.0.1', 0))
        return s.getsockname()[1]


def _clock(dt, style):
    if style != '12 hr':
        return dt.strftime('%H:%M')
    return f'{dt.hour % 12 or 12}:{dt.minute:02d} {"AM" if dt.hour < 12 else "PM"}'


def _station_clock(args):
    """ The sample station's time zone: Seattle's own, or a fixed offset that
    makes it args.clock right now (the page checks every timestamp against the
    server's real clock, so the time of day is moved, not the time). """
    if args.real_clock:
        return SEATTLE
    hh, mm = (int(x) for x in args.clock.split(':'))
    utc = datetime.utcnow()
    offset = (hh * 60 + mm) - (utc.hour * 60 + utc.minute)
    offset = (offset + 720) % 1440 - 720                  # -12:00 .. +11:59
    return pytz.FixedOffset(int(round(offset / 15)) * 15)


class Sample:
    """ The engine's two files, rebuilt as the clock moves. """

    def _alert_features(self, midnight, now):
        """ NWS alert properties as api.weather.gov sends them (ISO times with
        the station's offset), placed on the sample week. """
        def iso(day, h, m=0):
            t = midnight + timedelta(days=day, hours=h, minutes=m)
            return t.isoformat()

        def alert(n, event, onset, ends, severity='Moderate', urgency='Expected', refs=()):
            return {'id': f'urn:oid:2.49.0.1.840.0.preview.{n}', 'event': event, 'messageType': 'Alert',
                    'status': 'Actual', 'urgency': urgency, 'severity': severity, 'sent': iso(0, 6),
                    'effective': iso(0, 6), 'onset': onset, 'ends': ends,
                    'expires': iso(0, 23, 45), 'areaDesc': 'Seattle and Vicinity, WA',
                    'headline': f'{event} issued for Seattle', 'description': '', 'references': list(refs)}

        feats = [alert(1, 'Dense Fog Advisory', iso(0, 4), iso(0, 18)),
                 alert(2, 'Wind Advisory', iso(2, 10), iso(2, 18))]
        if self.args.alerts_many:
            feats += [alert(3, 'High Wind Watch', iso(2, 14), iso(3, 6), severity='Severe', urgency='Future'),
                      alert(4, 'Flood Watch', iso(3, 4), None, severity='Severe', urgency='Future')]
        return feats

    def __init__(self, args, data_dir):
        self.args, self.data_dir = args, Path(data_dir)
        self.style = '24 hr' if args.h24 else '12 hr'
        self.units = {'temp': 'F', 'precip': 'mm' if args.mm else 'in', 'wind': args.wind}
        self.tz = _station_clock(args)
        self.start = datetime.now(self.tz).date()
        self.om = week.response(self.start, self.tz, rain_unit=self.units['precip'])
        self.parsed = dd.parse(self.om, self.tz)
        self.fetched = time.time() - (9 * 3600 if args.stale else 1500)
        self.rev = None
        self.history, self.history_at = None, 0.0

    def write(self):
        TZ = self.tz
        now = time.time()
        local = datetime.fromtimestamp(now, TZ)
        today_iso = local.date().isoformat()
        midnight = TZ.localize(datetime(local.year, local.month, local.day))
        rows = week.band_rows(self.om, today_iso, hi_lo_today=(36, 48), tz=TZ, rain_unit=self.units['precip'])
        # the station record, re-read as the engine does: at most every 120 s
        if not self.args.no_history and now - self.history_at >= 120:
            obs = week.station_rows(self.start, TZ, now, gaps=[(2, 4)] if self.args.gap else ())
            self.history = {'rows': obs, 'nc_rain': False, 'stamp': [len(obs), obs[-1][0]]}
            self.history_at = now
        record = week.so_far(self.history['rows'], int(midnight.timestamp()), now, TZ,
                             rain_unit=self.units['precip'], wind=self.units['wind']) if self.history else {}
        rev = dd.revision(self.fetched, now, TZ, self.style, self.units, rows,
                          self.history and self.history['stamp'])
        if rev != self.rev and not self.args.missing:
            doc = dd.build(rows, self.parsed, TZ, self.style, self.units, now, self.fetched, self.history)
            doc['rev'] = rev
            dd.write_atomic(str(self.data_dir / dd.FILE_NAME), doc)
        self.rev = rev
        hourly = [[int(h[0]), round(h[1], 1)] for h in self.parsed[0]
                  if h[1] is not None and local.replace(minute=0, second=0, microsecond=0).timestamp() <= h[0]
                  < (midnight + timedelta(days=2)).timestamp()][:48]
        wind_label = dd.wind_unit(self.units['wind'])
        payload = dict(BASE)
        payload.update({
            'ts': int(now), 'obsTs': int(now) - 40, 'obsAgeSec': 40, 'dayStartTs': int(midnight.timestamp()),
            'station': 'Seattle', 'date': local.strftime('%a, %d %b %Y'), 'time': _clock(local, self.style),
            'temp': 43.8, 'feelsLike': 41, 'feelsDesc': 'Cool', 'tempTrendPerHr': 1.6, 'temp24hDelta': -3.1,
            'obsLow': 36.4, 'obsLowTime': _clock(local.replace(hour=7, minute=10), self.style),
            'obsHigh': 43.9, 'obsHighTime': _clock(local.replace(hour=10, minute=48), self.style),
            'fcLow': 36, 'fcHigh': 48, 'humidity': 93, 'dewPoint': 41.9,
            'conditions': 'Fog', 'conditionsNote': 'Rain tomorrow',
            'windSpd': dd.wind_from_kmh(4.3, self.units['wind']), 'windAvg': dd.wind_from_kmh(3.5, self.units['wind']),
            'windGust': dd.wind_from_kmh(7.9, self.units['wind']), 'windMax': dd.wind_from_kmh(9.8, self.units['wind']),
            'windUnit': wind_label, 'windDir': 140, 'windCardinal': 'SE', 'windStatus': 'Light air',
            'slp': 1019.4, 'slpTrendPerHr': -0.6, 'slpTrendDesc': 'Falling', 'slpOutlook': 'Rain likely',
            'rainToday': 0.0, 'rainUnit': 'mm' if self.args.mm else 'in', 'rainRate': 0, 'rainStatus': 'Currently Dry',
            'sunrise': _clock(local.replace(hour=7, minute=36), self.style),
            'sunset': _clock(local.replace(hour=16, minute=20), self.style),
            'sunFrac': None, 'uvIndex': 0.4, 'uvDesc': 'Low', 'radiation': 61,
            'fcDaily': rows, 'fcHourly': hourly, 'fcStale': False,
            'fcAgeSec': int(now - self.fetched), 'fcDetailRev': None if self.args.missing else rev,
            'alerts': [], 'alertCount': 0, 'alertsStale': False,
        })
        if record:            # the main screen's so-far figures, from the same record
            at = lambda ts: _clock(datetime.fromtimestamp(ts, TZ), self.style)   # noqa: E731
            payload.update({'rainToday': record['rainToday'], 'windMax': record['windMax'], 'temp': record['temp'],
                            'obsHigh': record['obsHigh'], 'obsHighTime': at(record['obsHighTs']),
                            'obsLow': record['obsLow'], 'obsLowTime': at(record['obsLowTs'])})
        if self.args.alert or self.args.alerts_many:
            feats = self._alert_features(midnight, now)
            engine = AlmanacEmitter.__new__(AlmanacEmitter)          # the engine's own alert code, no engine
            engine.app = SimpleNamespace(config=make_config(Display={'TimeFormat': self.style}))
            payload['alerts'] = engine._process_alerts(feats, now, TZ)
            payload['alertCount'] = len(payload['alerts'])
            payload['alertSpans'] = AlmanacEmitter._alert_spans(feats, now, TZ, self.style)
            fetched = now - (7200 if self.args.alerts_stale else 300)
            payload['alertsStale'] = bool(self.args.alerts_stale)
            payload['alertsAgeSec'] = int(now - fetched)
            payload['alertsAsOf'] = _clock(datetime.fromtimestamp(fetched, TZ), self.style)
        tmp = self.data_dir / 'wx.json.tmp'
        tmp.write_text(json.dumps(payload))
        os.replace(tmp, self.data_dir / 'wx.json')


def main():
    ap = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    ap.add_argument('--theme', choices=('paper', 'night'), default=None)
    ap.add_argument('--no-tabs', action='store_true')
    ap.add_argument('--alert', action='store_true')
    ap.add_argument('--stale', action='store_true')
    ap.add_argument('--missing', action='store_true')
    ap.add_argument('--no-history', action='store_true')
    ap.add_argument('--alerts-many', action='store_true')
    ap.add_argument('--alerts-stale', action='store_true')
    ap.add_argument('--gap', action='store_true')
    ap.add_argument('--clock', default='14:30')
    ap.add_argument('--real-clock', action='store_true')
    ap.add_argument('--24h', dest='h24', action='store_true')
    ap.add_argument('--wind', choices=sorted(dd.WIND_UNITS), default='mph')
    ap.add_argument('--mm', action='store_true')
    ap.add_argument('--port', type=int, default=0)
    ap.add_argument('--no-open', action='store_true')
    args = ap.parse_args()

    root = Path(tempfile.mkdtemp(prefix='almanac-preview-'))
    web, data = root / 'web', root / 'data'
    web.mkdir(); data.mkdir()
    shutil.copy(PAGE, web / 'index.html')
    sample = Sample(args, data)
    sample.write()
    os.symlink(data / 'wx.json', web / 'wx.json')

    port = args.port or _free_port()
    env = dict(os.environ, WFP_PORT=str(port), WFP_WEB=str(web), WFP_DATA=str(data / 'wx.json'), WFP_BIND='127.0.0.1')
    server = subprocess.Popen([sys.executable, str(SERVER)], cwd=str(web), env=env)
    for _ in range(100):                      # announce the page only once it is served
        try:
            socket.create_connection(('127.0.0.1', port), timeout=0.2).close()
            break
        except OSError:
            time.sleep(0.1)
    stop = threading.Event()

    def tick():
        while not stop.wait(2.0):
            sample.write()

    threading.Thread(target=tick, daemon=True).start()
    query = []
    if args.theme:
        query.append(f'theme={args.theme}')
    if not args.no_tabs:
        query.append('tabs=1')
    url = f'http://127.0.0.1:{port}/index.html' + ('?' + '&'.join(query) if query else '')
    print(f'Seattle sample console at {url}\nTap a day in the forecast band. Ctrl-C stops the preview.', flush=True)
    if not args.no_open:
        time.sleep(0.8)
        webbrowser.open(url)

    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    try:
        while not stop.is_set() and server.poll() is None:
            stop.wait(0.5)
    except KeyboardInterrupt:
        pass
    stop.set()
    server.terminate()
    try:
        server.wait(5)
    except subprocess.TimeoutExpired:
        server.kill()
    shutil.rmtree(root, ignore_errors=True)


if __name__ == '__main__':
    main()
