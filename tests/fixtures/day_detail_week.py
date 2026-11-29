""" A Seattle week in Open-Meteo's own shape, for the day-detail plate's tests
and the local preview (tools/preview_day_detail.py). Anchored on any start
date, so the same week can be "now" whenever it runs.

The response is built the way Open-Meteo sends it under timezone=auto: local
wall times at ONE fixed offset (utc_offset_seconds), precipitation,
precipitation_probability and wind_gusts_10m describing the hour BEFORE each
stamp, everything else an instant at the stamp. km/h wind, the console's
temperature and rain units.

Day 2 is the windy, rainy day from the design mockups: code 63, hi 49, lo 45,
94 %, 0.60 in, gusts to 61 km/h (38 mph) in the hour ending 5 PM.
"""

from datetime import datetime, timedelta

# Each day: 24 hourly temperatures (00..23), 24 interval rain amounts (the hour
# ENDING at 01..24), 24 interval chances, 24 sustained km/h (instants 00..23),
# 24 gusts km/h (intervals ending 01..24), 24 directions, 24 codes (instants).
_DRY = dict(P=[0] * 24, POP=[0] * 24)


def _ramp(a, b, n=24):
    return [round(a + (b - a) * i / (n - 1), 1) for i in range(n)]


def _diurnal(lo, hi, peak=15, low=6):
    """ A plain day's temperature: low near dawn, high mid-afternoon. """
    out = []
    for h in range(24):
        if h <= low:
            v = hi - (hi - lo) * (0.55 + 0.45 * h / max(1, low))
        elif h <= peak:
            v = lo + (hi - lo) * (h - low) / (peak - low)
        else:
            v = hi - (hi - lo) * 0.6 * (h - peak) / (24 - peak)
        out.append(round(v, 1))
    return out


MPH = 1 / 0.621371

WINDY_RAIN = dict(
    code=63,
    T=[46.0, 45.6, 45.3, 45.1, 45.0, 45.2, 45.4, 45.8, 46.3, 46.9, 47.5, 48.1, 48.6, 49.0, 48.9, 48.3,
       47.6, 47.0, 46.6, 46.2, 45.9, 45.6, 45.3, 45.1],
    P=[.01, .01, 0, .01, .01, .02, .02, .03, .03, .03, .04, .04, .05, .06, .07, .06, .04, .02, .01, .01, .01, .01, 0, .01],
    POP=[55, 55, 50, 60, 65, 75, 80, 85, 88, 90, 92, 93, 94, 94, 94, 94, 90, 80, 70, 65, 60, 55, 50, 50],
    W=[round(v * MPH) for v in [8, 8, 9, 9, 10, 10, 11, 12, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21, 19, 17, 15, 13, 12, 11]],
    G=[round(v * MPH) for v in [15, 15, 16, 17, 18, 19, 20, 21, 22, 24, 25, 27, 28, 30, 32, 35, 38, 36, 33, 29, 26, 23, 21, 21]],
    D=[160, 160, 165, 165, 170, 170, 175, 175, 180, 185, 185, 190, 195, 200, 200, 205, 210, 215, 225, 235, 240, 245, 250, 250],
    C=[61] * 10 + [63] * 7 + [61] * 3 + [80] * 4,
)

WEEK = [
    # today: fog then a dry, still day
    dict(code=45, T=_diurnal(36, 48), W=[3] * 24, G=[5, 5, 4, 4, 4, 5, 5, 6, 7, 8, 9, 10, 11, 11, 11, 10, 9, 8, 7, 7, 8, 8, 9, 9],
         D=[140] * 24, C=[45] * 12 + [3] * 12, P=[0] * 24, POP=[0] * 18 + [2, 3, 4, 5, 5, 5]),
    # showers arriving in the evening
    dict(code=51, T=_diurnal(41, 50), W=[6] * 12 + [10] * 12, G=[10] * 12 + [16, 17, 18, 19, 20, 21, 22, 23, 22, 21, 20, 19],
         D=[150] * 24, C=[3] * 17 + [51] * 7,
         P=[0] * 17 + [.01, .01, .01, .01, .01, .01, 0], POP=[5] * 12 + [20, 25, 30, 40, 50, 55, 61, 61, 60, 58, 55, 50]),
    WINDY_RAIN,
    # rain again, still blustery
    dict(code=63, T=_diurnal(42, 46, peak=13), W=[18] * 24, G=[30] * 6 + [36, 40, 44, 48, 46, 44, 40, 38] + [32] * 10,
         D=[200] * 24, C=[63] * 24,
         P=[.02] * 6 + [.03, .04, .04, .05, .05, .04, .04, .03] + [.02] * 10, POP=[81] * 24),
    # a brief drizzle mid-afternoon
    dict(code=51, T=_diurnal(37, 44), W=[5] * 24, G=[9] * 13 + [11, 11] + [9] * 9, D=[300] * 24, C=[3] * 14 + [51] + [3] * 9,
         P=[0] * 14 + [.02] + [0] * 9, POP=[10] * 12 + [40, 55, 61, 40] + [10] * 8),
    # light rain from mid-morning to late afternoon, ending in a trace of drizzle at midnight
    dict(code=61, T=_diurnal(40, 45), W=[7] * 24, G=[12] * 9 + [14] * 9 + [12] * 6, D=[190] * 24,
         C=[3] * 9 + [61] * 8 + [3] * 6 + [51],
         P=[0] * 9 + [.01, .02, .02, .02, .02, .02, .01, .01] + [0] * 6 + [.004],
         POP=[20] * 9 + [55, 66, 66, 66, 66, 60, 50, 40] + [20] * 7),
    # the trace day (Wed 2 Dec 2026 on the Pi 4): drizzle too slight to measure
    # around midnight, then a cold, calm, overcast day. Open-Meteo calls it code 51
    dict(code=3, T=_diurnal(34, 48), W=[3] * 24, G=[5] * 24, D=[20] * 24, C=[51] + [3] * 23,
         P=[.004] + [0] * 23, POP=[11] * 22 + [52, 52]),
    # spare eighth day (supplies the seventh day's 24:00 slot)
    dict(code=3, T=_diurnal(35, 47), W=[4] * 24, G=[6] * 24, D=[30] * 24, C=[2] * 24, P=[0] * 24, POP=[5] * 24),
]

SUN = [('07:36', '16:20'), ('07:37', '16:19'), ('07:39', '16:19'), ('07:40', '16:18'),
       ('07:41', '16:18'), ('07:42', '16:18'), ('07:43', '16:17'), ('07:44', '16:17')]


def response(start, tz, days=None, rain_unit='in'):
    """ The Open-Meteo forecast response for `days` (default WEEK) starting at
    station-local `start` (a date). Rain in inches, or mm when rain_unit='mm'. """
    days = days or WEEK
    midnight = datetime(start.year, start.month, start.day)
    offset = int(tz.utcoffset(midnight).total_seconds())
    scale = 1.0 if rain_unit == 'in' else 25.4
    n = len(days) * 24
    hourly = {k: [] for k in ('time', 'temperature_2m', 'precipitation', 'precipitation_probability',
                              'wind_speed_10m', 'wind_gusts_10m', 'wind_direction_10m', 'weather_code')}
    for k in range(n):
        d, h = divmod(k, 24)
        day = days[d]
        prev_d, prev_h = divmod(k - 1, 24)
        prev = days[prev_d] if k > 0 else None
        hourly['time'].append((midnight + timedelta(hours=k)).strftime('%Y-%m-%dT%H:%M'))
        hourly['temperature_2m'].append(day['T'][h])
        hourly['precipitation'].append(round(prev['P'][prev_h] * scale, 2) if prev else 0.0)
        hourly['precipitation_probability'].append(prev['POP'][prev_h] if prev else 0)
        hourly['wind_speed_10m'].append(day['W'][h])
        hourly['wind_gusts_10m'].append(prev['G'][prev_h] if prev else day['G'][0])
        hourly['wind_direction_10m'].append(day['D'][h])
        # the code travels with the preceding hour's precipitation, as Open-Meteo
        # sends it (Wed 2 Dec 2026: code 51 and 0.004 in, both stamped 00:00)
        hourly['weather_code'].append(prev['C'][prev_h] if prev else day['C'][0])
    daily = {k: [] for k in ('time', 'weather_code', 'temperature_2m_max', 'temperature_2m_min',
                             'precipitation_sum', 'precipitation_probability_max', 'wind_gusts_10m_max',
                             'sunrise', 'sunset')}
    for d, day in enumerate(days):
        date = (start + timedelta(days=d)).isoformat()
        daily['time'].append(date)
        daily['weather_code'].append(max(hourly['weather_code'][k] for k in range(d * 24, d * 24 + 24)))
        daily['temperature_2m_max'].append(max(day['T']))
        daily['temperature_2m_min'].append(min(day['T']))
        # as the live API does (verified 2026-11-28): the daily aggregates run
        # over the date's hourly STAMPS 00:00..23:00, so they include the
        # previous evening's last hour and miss this day's own last hour
        stamps = range(d * 24, d * 24 + 24)
        daily['precipitation_sum'].append(round(sum(hourly['precipitation'][k] for k in stamps), 2))
        daily['precipitation_probability_max'].append(max(hourly['precipitation_probability'][k] for k in stamps))
        daily['wind_gusts_10m_max'].append(max(hourly['wind_gusts_10m'][k] for k in stamps))
        rise, sset = SUN[d % len(SUN)]
        daily['sunrise'].append(f'{date}T{rise}')
        daily['sunset'].append(f'{date}T{sset}')
    return {'utc_offset_seconds': offset, 'timezone': tz.zone, 'hourly': hourly, 'daily': daily}


def band_rows(om, today_iso, hi_lo_today=None, tz=None, rain_unit='in'):
    """ The band's rows as the emitter publishes them (AlmanacEmitter.
    _fc_daily_from, almanac_day_detail.daily_from_hourly, then
    _fc_daily_current and _unify_today), for callers that cannot import the
    Kivy-bound emitter (the preview). """
    import pytz
    from lib import almanac_day_detail as dd
    tz = tz or pytz.timezone(om.get('timezone') or 'America/Los_Angeles')
    d = om['daily']
    rows = []
    for i, t in enumerate(d['time'][:7]):
        if t < today_iso:
            continue
        rows.append({'day': datetime.fromisoformat(t).strftime('%a').upper(), 'date': t,
                     'hi': int(round(d['temperature_2m_max'][i])), 'lo': int(round(d['temperature_2m_min'][i])),
                     'code': d['weather_code'][i], 'pp': int(round(d['precipitation_probability_max'][i])),
                     'qpf': round(d['precipitation_sum'][i], 2), 'gust': int(round(d['wind_gusts_10m_max'][i])),
                     'today': t == today_iso})
    rows = dd.daily_from_hourly(rows, dd.parse(om, tz), tz, rain_unit)
    if hi_lo_today:
        for r in rows:
            if r['today']:
                r['lo'], r['hi'] = int(round(hi_lo_today[0])), int(round(hi_lo_today[1]))
    return rows


# ---------------------------------------------------------------- the station's own record
# Today as the Tempest saw it, for the plate's history: a wet, gusty morning
# that clears by midday. Same hourly shape as the forecast days (rain in inches
# for the hour ENDING at h+1, km/h wind), turned into obs_st rows below.
OBSERVED_TODAY = dict(
    T=[41.5, 41.2, 41.0, 40.8, 40.6, 40.9, 41.3, 41.8, 42.6, 43.5, 44.6, 45.8, 46.9, 47.8, 48.4, 48.6,
       48.1, 47.0, 45.9, 45.0, 44.3, 43.8, 43.4, 43.1],
    P=[0, 0, 0, 0, 0, .02, .04, .06, .05, .03, .01, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0],
    W=[10, 10, 11, 12, 16, 22, 26, 28, 26, 22, 18, 14, 12, 11, 10, 9, 8, 8, 7, 7, 6, 6, 6, 6],
    G=[16, 17, 18, 22, 30, 41, 52, 58, 50, 40, 30, 24, 20, 18, 16, 15, 14, 13, 12, 12, 11, 11, 10, 10],
    D=[170, 170, 175, 180, 190, 200, 205, 210, 220, 235, 250, 260, 270, 280, 290, 300, 300, 300, 310, 310, 320, 320, 320, 320],
)


def station_rows(start, tz, now, day=None, before=None, step=60, gaps=(), nc_rain_lag=None):
    """ The core's '24Hrs' payload rows (weatherflow_api.last_24h, Tempest
    obs_st, SI): every `step` seconds over the 24 h ending at `now`. `day`
    shapes today (default OBSERVED_TODAY), `before` yesterday evening. gaps:
    station-local (h0, h1) hours with no rows at all (an outage). nc_rain_lag:
    seconds before `now` within which the Rain Check column [19] is still null,
    as it is until the corrected figure arrives. """
    day = day or OBSERVED_TODAY
    before = before or day
    midnight = int(tz.localize(datetime(start.year, start.month, start.day)).timestamp())
    rows = []
    t = int(now) - 24 * 3600
    t -= t % step
    while t <= now:
        t += step
        if t > now:
            break
        spec = day if t > midnight else before
        local = datetime.fromtimestamp(t - 1, tz)          # a row closes its minute: (t - step, t]
        h = local.hour
        if spec is day and any(a <= h < b for a, b in gaps):
            continue
        c = (spec['T'][h] - 32) * 5 / 9
        avg = spec['W'][h] / 3.6
        gust = spec['G'][h] / 3.6 if local.minute == 30 else (spec['W'][h] + 0.6 * (spec['G'][h] - spec['W'][h])) / 3.6
        rain = spec['P'][h] * 25.4 * step / 3600
        row = [t, avg * 0.6, round(avg, 2), round(gust, 2), spec['D'][h], 3, 1012.0, round(c, 2), 90, 5000, 0.5, 40,
               round(rain, 4), 1 if rain else 0, 0, 0, 2.6, step // 60, None, round(rain, 4), None, 0]
        if nc_rain_lag is not None and now - t < nc_rain_lag:
            row[19] = None
        rows.append(row)
    return rows


class Response:
    """ A requests.Response stand-in for api_data[device]['24Hrs']. """

    def __init__(self, rows, status=200):
        self._body, self.status_code = {'obs': rows, 'status': {'status_code': 0}}, status

    def json(self):
        return self._body


def so_far(rows, start_ts, now, tz, units_temp='F', rain_unit='in', wind='mph'):
    """ What the core would publish for today from the same rows: rain today,
    max gust, observed high and low with their times, in the console's units
    (the preview's wx.json, so the plate and the main screen agree). """
    from lib import almanac_day_detail as dd
    today = [r for r in rows if start_ts < r[0] <= now]
    if not today:
        return {}
    tf = (lambda c: c * 9 / 5 + 32) if units_temp == 'F' else (lambda c: c)
    hi = max(today, key=lambda r: r[7])
    lo = min(today, key=lambda r: r[7])
    gust = max(today, key=lambda r: r[3])
    rain_mm = sum(r[12] for r in today)
    return {'rainToday': round(rain_mm / 25.4, 2) if rain_unit == 'in' else round(rain_mm, 1),
            'windMax': dd.wind_from_kmh(gust[3] * 3.6, wind),
            'obsHigh': round(tf(hi[7]), 1), 'obsHighTs': hi[0], 'obsLow': round(tf(lo[7]), 1), 'obsLowTs': lo[0],
            'temp': round(tf(today[-1][7]), 1)}
