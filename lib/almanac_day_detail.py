""" The day-detail plate behind the outlook band: tap a day, see what it does
and when. This module turns the emitter's Open-Meteo forecast into
forecast.json (written beside wx.json; DATA_CONTRACT.md "forecast.json"), and
writes the plate's words by fixed rules from the same numbers the plate draws.

Pure and Kivy-free, so the tests and the local preview (tools/
preview_day_detail.py) run it as it ships.

Two clocks matter here, and getting either wrong moves things by an hour:

* Open-Meteo's hourly variables are not all instants. temperature_2m,
  wind_speed_10m, wind_direction_10m and weather_code are values AT the stamped
  time; precipitation, precipitation_probability and wind_gusts_10m describe
  the hour BEFORE it (a sum, a probability, a maximum). So the slot stamped
  17:00 holds the gust that blew between 4 and 5 PM, and a calendar day owns
  the instants 00:00..24:00 and the intervals ending 01:00..24:00.
* Under timezone=auto the stamps are local wall times at ONE fixed offset
  (utc_offset_seconds, resolved when the request is made). Across a daylight
  saving change inside the forecast they are an hour off the real wall clock,
  so they are turned into true epochs with that offset, then mapped back onto
  the station's own calendar with pytz. 23- and 25-hour days come out right.
"""

import calendar
import hashlib
import json
import math
import os
from datetime import datetime, timedelta

from lib.almanac_shared import _clock

FILE_NAME = 'forecast.json'
VERSION = 1

# WMO weather codes
SNOW_CODES = frozenset((71, 72, 73, 74, 75, 76, 77, 85, 86))
FREEZING_CODES = frozenset((56, 57, 66, 67))
SNOW_MAX_F, SNOW_MAX_C = 34.0, 1.0      # snow reaches the ground at or below this (AlmanacEmitter._snowify_status)
STORM_MIN = 95

WINDY_GUST_KMH = 45     # the band's own threshold (AlmanacEmitter.WINDY_GUST_KMH): a wind story
BREEZY_GUST_KMH = 30
CALM_GUST_KMH = 20

# Smallest amount each rain unit prints (the band hides anything below it)
PRECIP_FLOOR = {'in': 0.01, 'mm': 0.1}
PRECIP_DECIMALS = {'in': 2, 'mm': 1}
# Full scale of the plate's rain lane, per hour, so a drizzle never draws as a
# downpour: about 2.5 mm, a steady moderate rain
RAIN_FULL = {'in': 0.10, 'mm': 2.5}
WIND_FULL_KMH = 64      # the wind lane's full scale unless the day blows harder (40 mph)

WIND_UNITS = {   # console Units/Wind -> (label, factor from km/h)
    'mph': ('mph', 0.621371), 'lfm': ('mph', 0.621371), 'kph': ('km/h', 1.0),
    'kts': ('kts', 0.539957), 'mps': ('m/s', 1 / 3.6), 'bft': ('bft', None),
}
# Beaufort upper bounds in m/s for forces 0..11; 12 above the last
_BEAUFORT_MS = (0.3, 1.6, 3.4, 5.5, 8.0, 10.8, 13.9, 17.2, 20.8, 24.5, 28.5, 32.7)

_COMPASS_16 = ('N', 'NNE', 'NE', 'ENE', 'E', 'ESE', 'SE', 'SSE',
               'S', 'SSW', 'SW', 'WSW', 'W', 'WNW', 'NW', 'NNW')


# ---------------------------------------------------------------- units
def wind_unit(config_value):
    return WIND_UNITS.get((config_value or 'mph').strip().lower(), WIND_UNITS['mph'])[0]


def wind_from_kmh(kmh, config_value):
    """ km/h -> the console's wind unit (whole numbers; Beaufort as a force). """
    if kmh is None:
        return None
    label, factor = WIND_UNITS.get((config_value or 'mph').strip().lower(), WIND_UNITS['mph'])
    if factor is None:
        ms = kmh / 3.6
        return next((force for force, top in enumerate(_BEAUFORT_MS) if ms < top), 12)
    return int(math.floor(kmh * factor + 0.5))     # half up, as the page's Math.round: one gust, one figure


def precip_unit(config_value):
    """ The unit the forecast is fetched in. The band asks Open-Meteo for inches
    when the console shows inches and millimetres otherwise (cm included), and
    labels its amounts the same way; the plate must say what the band says. """
    return 'in' if (config_value or 'mm').strip().lower() == 'in' else 'mm'


def fmt_amount(value, unit):
    return f'{value:.{PRECIP_DECIMALS[unit]}f}'


def cardinal(deg):
    if deg is None:
        return None
    return _COMPASS_16[int(round((deg % 360) / 22.5)) % 16]


# ---------------------------------------------------------------- parsing
def _num(value):
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value) if value == value and abs(value) != float('inf') else None
    return None


def _epoch(stamp, offset, tz):
    """ One Open-Meteo stamp -> epoch seconds, or None. ISO local-naive at the
    response's fixed offset (timezone=auto), or already epoch seconds. """
    if isinstance(stamp, (int, float)) and not isinstance(stamp, bool):
        return int(stamp)
    try:
        dt = datetime.fromisoformat(stamp)
    except (TypeError, ValueError):
        return None
    if dt.tzinfo is not None:
        return int(dt.timestamp())
    if offset is not None:
        return calendar.timegm(dt.timetuple()) - int(offset)
    if tz is None:
        return None
    try:
        return int(tz.localize(dt).timestamp())    # no offset sent: the station's own clock
    except Exception:                                                 # noqa: BLE001
        return None


def parse(om, tz):
    """ The forecast response -> (hours, suns), or None when it carries no
    usable hourly block. hours: tuple of (epoch, temp, precip, pp, wind_kmh,
    gust_kmh, dir, code, liquid, snowfall) sorted by epoch, any field None when missing.
    liquid is the hour's rain plus showers, in the precipitation's own unit;
    the rest of precip is snow's water (Open-Meteo: precipitation = rain +
    showers + snowfall water equivalent, checked live 2026-12-09 in inch and
    mm). None when the response leaves either out. snowfall is the snow the
    hour lays down as depth, in inches with inch precipitation, else cm.
    suns: {iso_date: (sunrise_epoch, sunset_epoch)}. Never raises. """
    try:
        offset = _num(om.get('utc_offset_seconds'))
        hourly = om.get('hourly') or {}
        times = hourly.get('time') or []

        def col(name):
            values = hourly.get(name) or []
            return [(_num(values[i]) if i < len(values) else None) for i in range(len(times))]

        cols = [col(n) for n in ('temperature_2m', 'precipitation', 'precipitation_probability',
                                 'wind_speed_10m', 'wind_gusts_10m', 'wind_direction_10m', 'weather_code')]
        rain, showers, snowfall = col('rain'), col('showers'), col('snowfall')
        hours = []
        for i, stamp in enumerate(times):
            t = _epoch(stamp, offset, tz)
            if t is None:
                continue
            liquid = rain[i] + showers[i] if rain[i] is not None and showers[i] is not None else None
            hours.append((t,) + tuple(c[i] for c in cols) + (liquid, snowfall[i]))
        hours.sort(key=lambda h: h[0])
        daily = om.get('daily') or {}
        suns = {}
        for i, day in enumerate(daily.get('time') or []):
            rise = (daily.get('sunrise') or [None] * (i + 1))
            sets = (daily.get('sunset') or [None] * (i + 1))
            r = _epoch(rise[i], offset, tz) if i < len(rise) and rise[i] else None
            s = _epoch(sets[i], offset, tz) if i < len(sets) and sets[i] else None
            if isinstance(day, str):
                suns[day[:10]] = (r, s)
        return (tuple(hours), suns) if hours else None
    except Exception:                                                 # noqa: BLE001
        return None


# ---------------------------------------------------------------- the band, from the same hours
def daily_from_hourly(rows, parsed, tz, precip_unit='in'):
    """ The band's rain amount, chance and gust over the station's true
    calendar day, from the same hourly intervals the plate draws.

    Open-Meteo's daily precipitation_sum, precipitation_probability_max and
    wind_gusts_10m_max aggregate the hourly STAMPS 00:00..23:00 of a date
    (verified against the live API, 2026-11-28). Those values describe the
    hour BEFORE their stamp, so the daily figure covers 23:00 the evening
    before to 23:00, and a shower in the day's last hour lands on the next
    day: the band and the plate's bars disagreed. Here the day owns the hours
    ending 01:00..24:00 (23 or 25 on a DST day). The condition code comes
    from the same hours on evidence (day_code), so the band's glyph, the
    plate's header and the tomorrow hint name the day the plate draws.
    precip_unit: the unit the forecast was fetched in ('in' or 'mm'), for
    what counts as measurable. Each field falls back to Open-Meteo's own
    daily value when its hours are incomplete. The high and
    low (instants) are untouched, and so is today's WeatherFlow unification,
    which runs after this. Returns new row dicts; never raises. """
    if not parsed or tz is None:
        return rows
    hours = parsed[0]
    out = []
    for row in rows:
        row = dict(row)
        try:
            start, end = day_bounds(row['date'], tz)
            intv = [h for h in hours if start < h[0] <= end]
            whole = len(intv) == round((end - start) / 3600)
            if whole and all(h[2] is not None for h in intv):
                row['qpf'] = round(sum(h[2] for h in intv), 2)
            if whole and all(h[3] is not None for h in intv):
                row['pp'] = int(round(max(h[3] for h in intv)))
            if whole and all(h[5] is not None for h in intv):
                row['gust'] = int(round(max(h[5] for h in intv)))       # km/h, the band's fixed unit
            if whole and all(h[2] is not None for h in intv):
                # The phase is the water's, whatever the codes say; the code
                # needs only the hours that carry evidence (day_code). Both
                # are what the plate computes from the same hours.
                floor = PRECIP_FLOOR[precip_unit]
                code = day_code(intv, parsed[1].get(row['date']), floor)
                if code is not None:
                    row['code'] = code
                ph = phase([h for h in intv if h[2] >= floor - 1e-9])
                if ph is not None:
                    row['phase'] = ph
        except Exception:                                             # noqa: BLE001
            pass
        out.append(row)
    return out


# The same intensity in the other phase, for a day whose water says one
# phase while every one of its wet hours is coded the other
_AS_RAIN = {71: 61, 73: 63, 75: 65, 77: 51, 85: 80, 86: 81}
_AS_SNOW = {51: 71, 53: 71, 55: 73, 56: 71, 57: 73, 61: 71, 63: 73, 65: 75, 66: 71, 67: 73,
            80: 85, 81: 86, 82: 86}


# A day is snow or rain when that phase carries at least this share of its
# water, and a mix between. Sun 20 Dec 2026: 0.74 in of snow's water to 0.41 in
# of rain (64 %) at 32-36 F read "Snow all day" while the NWS said "rain and
# snow, little or no accumulation".
PHASE_CLEAR = 0.75
# Shares are float sums: 0.01 / 0.04 is 0.25000000000000006, so the inclusive
# boundaries compare with this slack.
_SHARE_EPS = 1e-9


def snow_share(hours):
    """ Snow's share of these hours' water, 0..1, or None when it cannot tell
    (no amount, or a forecast without the rain/showers split). """
    if not hours or any(len(h) < 9 or h[2] is None or h[8] is None for h in hours):
        return None
    total = sum(h[2] for h in hours)
    if total <= 0:
        return None
    liquid = sum(min(h[8], h[2]) for h in hours)
    return (total - liquid) / total


def snow_leads(hours):
    """ True when snow's water is most of these hours' precipitation, False
    when rain's is, None when it cannot tell. """
    share = snow_share(hours)
    return None if share is None else share > 0.5 + _SHARE_EPS


def phase(hours):
    """ 'snow', 'rain' or 'mix' for these (wet) hours, by snow's share of
    their water; None when it cannot tell. """
    share = snow_share(hours)
    if share is None:
        return None
    if share >= PHASE_CLEAR - _SHARE_EPS:
        return 'snow'
    return 'rain' if share <= 1 - PHASE_CLEAR + _SHARE_EPS else 'mix'


WET_CODES = frozenset(range(51, 68)) | frozenset(range(71, 78)) | frozenset((80, 81, 82, 85, 86))
SKY_CODES = (0, 1, 2, 3, 45, 48)


def day_code(intv, sun, floor):
    """ The day's WMO condition code from its own hours (stamps ending
    01:00..24:00), on evidence: a wet code (drizzle, rain, freezing, snow,
    showers) only where its hour carries a measurable amount in the console's
    unit; a thunderstorm code where its hour or a neighbouring one does (a
    storm's rain may land an hour either side of the code); the most severe
    such code wins, as Open-Meteo's daily code does. Without one, the sky:
    the most frequent of 0-3, 45, 48 over the daylight hours (sunrise to
    sunset, else 08:00-17:00), any code without measurable rain counting as
    overcast, the cloudier on a tie.

    Open-Meteo's daily code is the most severe HOURLY code over the stamps
    00:00..23:00, whatever the amount, so a trace of drizzle stamped 00:00
    (the previous evening's last hour) named a dry day "Rain" (Wed 2 Dec 2026,
    live: code 51, 0.004 in, the plate dry). Returns None when it cannot tell. """
    if not intv or any(h[2] is None for h in intv):
        return None
    wet = [h[2] >= floor - 1e-9 for h in intv]
    # A dry hour's missing code is no evidence either way. A wet hour's
    # missing code hides only what fell in that hour: the hazards found in
    # the other hours (below) still stand, and the water split still says
    # rain or snow. Only when nothing else can decide does the day fall back.
    uncoded_wet = any(w and h[7] is None for h, w in zip(intv, wet))
    storms = set(storm_hours(intv, floor))
    found = []
    for i, h in enumerate(intv):
        if h[7] is None:
            continue
        code = int(h[7])
        if code >= STORM_MIN:
            if h[0] in storms:
                found.append(code)
        elif code in WET_CODES and wet[i]:
            found.append(code)
    if found:
        if max(found) >= STORM_MIN:
            return max(found)
        # Rain or snow: whichever carries most of the day's water names it,
        # then its most severe code. Open-Meteo's worst hour does not:
        # Thu 10 Dec 2026 (GFS/HRRR, 36 F, freezing level ~8,500 ft) had one
        # 'heavy snow' hour and the band drew a snow day, while the same hours
        # held 0.99 in of rain to 0.24 in of snow's water, and ECMWF, GEM,
        # ICON and the NWS all said rain.
        # Ice outranks the phase: freezing rain or drizzle with a measurable
        # amount is the day's hazard however little of the day it is.
        ice = [c for c in found if c in FREEZING_CODES]
        if ice:
            return max(ice)
        snowy = snow_leads([h for h, w in zip(intv, wet) if w])
        if snowy is None:
            return max(found)     # no split: the wet codes that survive say it
        same = [c for c in found if (c in SNOW_CODES) == snowy]
        if same:
            return max(same)
        swap = _AS_SNOW if snowy else _AS_RAIN
        return max(swap.get(c, 73 if snowy else 63) for c in found)
    if any(wet):
        # Measurable water and no wet code to name it (codes missing, or a
        # sky code on a wet hour): the split still says rain or snow (a
        # moderate one: the intensity went with the codes). Without the split
        # a missing code leaves nothing to decide by.
        snowy = snow_leads([h for h, w in zip(intv, wet) if w])
        if snowy is not None:
            return 73 if snowy else 63
        if uncoded_wet:
            return None
    if sun and sun[0] and sun[1]:
        light = [h for h in intv if sun[0] < h[0] <= sun[1] + 3600]
    else:
        light = []
    if not light:
        light = intv[8:17] if len(intv) >= 17 else intv
    counts = {}
    for h in light:
        if h[7] is None:
            continue
        c = int(h[7])
        c = c if c in SKY_CODES else 3
        counts[c] = counts.get(c, 0) + 1
    if not counts:
        return None
    return max(counts, key=lambda c: (counts[c], SKY_CODES.index(c)))


def storm_hours(intv, floor):
    """ The stamps of the hours (ending at the stamp) whose thunderstorm code
    has evidence: a measurable amount in that hour or a neighbouring one (a
    storm's rain may land an hour either side of its code). The band's code
    (day_code) and the plate's sentence (story) both use this, so they cannot
    disagree about a storm. """
    wet = [h[2] is not None and h[2] >= floor - 1e-9 for h in intv]
    return [h[0] for i, h in enumerate(intv)
            if h[7] is not None and int(h[7]) >= STORM_MIN
            and any(wet[j] for j in (i - 1, i, i + 1) if 0 <= j < len(intv))]


# ---------------------------------------------------------------- the clock
def day_bounds(iso_date, tz):
    """ Station-local midnight to the next midnight, as epochs (23, 24 or 25 h). """
    d = datetime.strptime(iso_date, '%Y-%m-%d')
    start = tz.localize(d, is_dst=False)
    end = tz.localize(d + timedelta(days=1), is_dst=False)
    return int(start.timestamp()), int(end.timestamp())


def hour_label(epoch, tz, style):
    """ A tick or clock-hour label in the console's own clock format (the
    shared _clock, sparse: "3 AM", "4:19 PM", "15:00"), with the two words a
    12-hour reader uses for the hours that have them: "noon", "midnight". """
    dt = datetime.fromtimestamp(epoch, tz)
    if style == '12 hr' and dt.minute == 0 and dt.hour in (0, 12):
        return 'midnight' if dt.hour == 0 else 'noon'
    return _clock(dt, style, sparse=True)


def span_label(t0, t1, tz, style, joiner=' to '):
    """ "4 to 5 PM", "noon to 4 PM", "11 AM to 2 PM", "14:00 to 16:00";
    joiner ' and ' gives "between 4 and 5 PM" its second half. """
    a, b = hour_label(t0, tz, style), hour_label(t1, tz, style)
    if style == '12 hr' and a.endswith(b[-2:]) and a[-2:] in ('AM', 'PM') and b[-2:] in ('AM', 'PM'):
        a = a[:-3]
    return f'{a}{joiner}{b}'


def period_word(epoch, tz):
    """ Where in the day an hour falls, in the plain words a forecast uses. """
    h = datetime.fromtimestamp(epoch, tz).hour
    if h < 5:
        return 'overnight'
    if h < 12:
        return 'in the morning'
    if h < 17:
        return 'in the afternoon'
    if h < 21:
        return 'in the evening'
    return 'late in the evening'


# ---------------------------------------------------------------- the day
def _slots(hours, start, end):
    """ (instants, intervals) of one calendar day: instants stamped start..end
    inclusive, intervals ending in (start, end]. """
    inst = [h for h in hours if start <= h[0] <= end]
    intv = [h for h in hours if start < h[0] <= end]
    return inst, intv


def _complete(inst, intv, start, end):
    n = round((end - start) / 3600)
    if len(intv) < n or len(inst) < n + 1:
        return False
    if any(h[1] is None for h in inst) or any(h[2] is None or h[4] is None for h in intv):
        return False
    return True


def _spells(wet):
    """ Consecutive wet intervals -> [(t0, t1)], each covering (t0, t1]. """
    out = []
    for t in wet:
        if out and out[-1][1] == t - 3600:
            out[-1][1] = t
        else:
            out.append([t - 3600, t])
    return [tuple(s) for s in out]


def _noun(codes, row_code, ph=None):
    """ What falls, in words. ph: phase() over the wet hours ('snow', 'rain',
    'mix'); None falls back to the codes. Freezing rain is always named: it
    is the hazard. """
    ice = any(c is not None and int(c) in FREEZING_CODES for c in codes)
    if ph is None:
        if any(c is not None and int(c) in SNOW_CODES for c in codes) or (row_code in SNOW_CODES and not codes):
            ph = 'snow'
        else:
            ph = 'rain'
    if ph == 'rain':
        return 'freezing rain' if ice else 'rain'
    if ice:
        return 'snow and freezing rain'
    return 'snow' if ph == 'snow' else 'rain and snow'


# ---------------------------------------------------------------- what the station saw
# The core's cached REST history (app.obsParser.api_data[device]['24Hrs'],
# weatherflow_api.last_24h: 24 h ending at the latest obs_st, re-fetched with
# every obs_st). Tempest obs_st rows, SI units, the same columns the core
# reads (lib/observation_parser.py, lib/derived_variables.py):
ST_TIME, ST_WIND_AVG, ST_GUST, ST_DIR, ST_TEMP, ST_RAIN, ST_RAIN_NC, ST_INTERVAL = 0, 2, 3, 4, 7, 12, 19, 17
COVERED = 0.5          # an hour is on the record when its rows cover at least half of it
MAX_ROW_SEC = 1800     # report intervals beyond this are not a bucket size the plate trusts


def _row_seconds(rows):
    """ The bucket each row stands for: the row's own report interval
    (minutes, column 17) where it carries one, else the spacing of the rows.
    bucket=a is one minute today; a coarser bucket must not read as gaps. """
    marked = sorted(r[ST_INTERVAL] * 60 for r in rows
                    if len(r) > ST_INTERVAL and isinstance(r[ST_INTERVAL], (int, float)) and r[ST_INTERVAL] > 0)
    if marked:
        return min(MAX_ROW_SEC, max(60, marked[len(marked) // 2]))
    steps = sorted(b[0] - a[0] for a, b in zip(rows, rows[1:]) if b[0] > a[0])
    return min(MAX_ROW_SEC, max(60, steps[len(steps) // 2])) if steps else 60


def observed(history, start, end, now, tz, style, units):
    """ Today as the station recorded it, midnight to now, from the 24 h REST
    rows: per-hour rain, average wind, gust and direction, the temperature at
    each 3-hour tick, the hours with no record, and the day's peak gust. In
    the console's units. None when nothing of today is on record.

    history: {'rows': [...obs_st rows...], 'nc_rain': bool}. The rain column
    follows [System] nc_rain exactly as the core does (19 when set, else 12).
    An hour is drawn only when its rows cover at least half of it (half of the
    elapsed part for the current hour): an outage stays a gap, nothing is
    interpolated across it, and no forecast stands in for it. A 24 h window
    cannot reach back to midnight on a 25-hour day; those hours are gaps too. """
    if not history or now is None:
        return None
    rain_col = ST_RAIN_NC if history.get('nc_rain') else ST_RAIN
    cut = min(now, end)
    rows = []
    for r in history.get('rows') or ():
        if not isinstance(r, (list, tuple)) or not r or not isinstance(r[ST_TIME], (int, float)):
            continue
        if start < r[ST_TIME] <= cut:
            rows.append(r)
    rows.sort(key=lambda r: r[ST_TIME])
    if not rows:
        return None
    pu, wcfg = units['precip'], units['wind']
    per_mm = 1 / 25.4 if pu == 'in' else 1.0
    tf = (lambda c: c * 9 / 5 + 32) if units.get('temp') == 'F' else (lambda c: c)
    step = _row_seconds(rows)

    def col(r, i):
        v = r[i] if len(r) > i else None
        return _num(v)

    intv, gaps = [], []
    t = start + 3600
    while t - 3600 < cut:
        lo = t - 3600
        span = min(t, cut) - lo
        bucket = [r for r in rows if lo < r[ST_TIME] <= t]
        if span <= 0 or len(bucket) * step < COVERED * span:
            intv.append([t, None, None, None, None])
            gaps.append([lo, min(t, cut)])
        else:
            rain = [col(r, rain_col) for r in bucket]
            avg = [v for v in (col(r, ST_WIND_AVG) for r in bucket) if v is not None]
            gust = [v for v in (col(r, ST_GUST) for r in bucket) if v is not None]
            east = north = 0.0
            for r in bucket:
                d, w = col(r, ST_DIR), col(r, ST_WIND_AVG)
                if d is not None and w:
                    east += w * math.sin(math.radians(d))
                    north += w * math.cos(math.radians(d))
            intv.append([t,
                         None if any(v is None for v in rain) else round(sum(rain) * per_mm, 3),
                         wind_from_kmh(sum(avg) / len(avg) * 3.6, wcfg) if avg else None,
                         wind_from_kmh(max(gust) * 3.6, wcfg) if gust else None,
                         None if (east == 0 and north == 0) else int(round(math.degrees(math.atan2(east, north)) % 360))])
        t += 3600
    merged = []
    for g in gaps:                       # adjoining empty hours are one gap
        if merged and merged[-1][1] == g[0]:
            merged[-1][1] = g[1]
        else:
            merged.append(list(g))

    temps = []
    d = datetime.fromtimestamp(start, tz).replace(tzinfo=None)
    for hh in range(0, 24, 3):
        try:
            tick = int(tz.localize(d + timedelta(hours=hh), is_dst=None).timestamp())
        except Exception:                                             # noqa: BLE001
            continue
        if tick > cut:
            break
        near = [r for r in rows if abs(r[ST_TIME] - tick) <= max(600, step) and col(r, ST_TEMP) is not None]
        if near:
            r = min(near, key=lambda r: abs(r[ST_TIME] - tick))
            temps.append([tick, round(tf(col(r, ST_TEMP)), 1)])

    peak = None
    gusty = [r for r in rows if col(r, ST_GUST) is not None]
    if gusty:
        top = max(gusty, key=lambda r: (col(r, ST_GUST), r[ST_TIME]))
        peak = {'t': int(top[ST_TIME]), 'value': wind_from_kmh(col(top, ST_GUST) * 3.6, wcfg),
                'kmh': round(col(top, ST_GUST) * 3.6, 1), 'label': hour_label(int(top[ST_TIME]), tz, style)}
    if all(h[1] is None and h[3] is None for h in intv) and not temps:
        return None
    return {'intv': intv, 'temps': temps, 'gaps': merged, 'last': int(rows[-1][ST_TIME]), 'peak': peak}


def past_words(obs, tz, style, units, snowed=False):
    """ What the record shows, in the same plain words as the forecast: only
    hours on the record speak, and a gap is named rather than read as dry.
    snowed: it was freezing with snow forecast in hours already past. The
    Tempest's rain sensor feels drops and cannot register snow, so its zero is
    then no evidence of a dry day (the main screen's "Snow Likely" rule). """
    floor = PRECIP_FLOOR[units['precip']]
    recorded = [h for h in obs['intv'] if h[1] is not None]
    if not recorded:
        return None
    wet = [h[0] for h in recorded if h[1] >= floor - 1e-9]
    spells = _spells(wet)
    current = obs['intv'][-1][0]
    big_gaps = [g for g in obs['gaps'] if g[1] - g[0] >= 3600]
    if not wet and snowed:
        words = 'No rain so far, but the gauge cannot feel snow'
    elif not wet:
        words = 'Dry so far' if not big_gaps else 'No rain recorded so far'
    elif len(spells) > 1:
        words = 'Rain on and off so far'
    else:
        a, b = spells[0]
        if b >= current:
            words = f'Rain since {hour_label(a, tz, style)}' if a > obs['intv'][0][0] - 3600 else 'Rain since midnight'
        elif b - a <= 2 * 3600:
            words = f'A brief shower between {span_label(a, b, tz, style, " and ")}'
        elif a <= obs['intv'][0][0] - 3600:
            words = f'Rain until {hour_label(b, tz, style)}'
        else:
            words = f'Rain from {span_label(a, b, tz, style)}'
    peak = obs.get('peak')
    if peak and peak['kmh'] >= WINDY_GUST_KMH:
        words += f', windy {period_word(peak["t"], tz)}'
    out = [words]
    if len(big_gaps) == 1:
        g = big_gaps[0]
        day_start = obs['intv'][0][0] - 3600
        out.append(f'No station record until {hour_label(g[1], tz, style)}' if g[0] <= day_start
                   else f'No station record {span_label(g[0], g[1], tz, style)}')
    elif len(big_gaps) > 1:
        out.append('Gaps in the station record')
    return '. '.join(out)


def story(row, hours, sun, tz, style, units, now=None, history=None):
    """ One day's plate: the drawn series and the words, from the same numbers.
    row is the band's row for the day (already unified with WeatherFlow's
    today figures); hours the parsed forecast; units {'temp','precip','wind'}
    with the console's settings. Returns None when the hourly forecast does not
    cover the whole day (the page then shows the daily figures alone). """
    start, end = day_bounds(row['date'], tz)
    inst, intv = _slots(hours, start, end)
    if not _complete(inst, intv, start, end):
        return None
    pu, wcfg = units['precip'], units['wind']
    floor = PRECIP_FLOOR[pu]
    wlabel = wind_unit(wcfg)
    hi, lo = row.get('hi'), row.get('lo')
    today = bool(row.get('today')) and now is not None and start <= now < end

    def clamp_t(v):
        if v is None:
            return None
        if hi is not None and v > hi:
            return float(hi)
        if lo is not None and v < lo:
            return float(lo)
        return v

    # What the plate draws (temperatures held inside the band's own hi/lo, so
    # an hourly figure can never contradict the day's high or low)
    draw_inst = [[h[0], None if h[1] is None else round(clamp_t(h[1]), 1),
                  wind_from_kmh(h[4], wcfg), h[6]] for h in inst]
    def snow_water(h):
        if len(h) < 9 or h[2] is None or h[8] is None:
            return None
        return round(max(0.0, h[2] - min(h[8], h[2])), PRECIP_DECIMALS[pu] + 1)
    draw_intv = [[h[0], round(h[2], PRECIP_DECIMALS[pu] + 1), None if h[3] is None else int(round(h[3])),
                  wind_from_kmh(h[5], wcfg), snow_water(h),
                  1 if h[7] is not None and int(h[7]) in FREEZING_CODES else 0] for h in intv]

    # The window the words speak for: the whole day, or what is left of today
    live_inst = [h for h in inst if not today or h[0] >= now - 3600]
    live_intv = [h for h in intv if not today or h[0] > now]
    first, last = (max(start, (now // 3600) * 3600) if today else start), end

    wet = [h[0] for h in live_intv if (h[2] or 0) >= floor - 1e-9]
    codes = [h[7] for h in live_inst + live_intv if h[7] is not None]
    wet_hours = [h for h in live_intv if h[0] in wet]
    ph = phase(wet_hours)
    # Freezing rain is named for its own hours, and whatever else falls for
    # its own: each gets its own timing, and the one with more water leads
    # ("Rain all day, freezing rain from 11 PM on"; "Freezing rain until
    # 11 PM, a brief snow shower between 11 PM and midnight"). One icy hour in
    # a day of rain is not "Freezing rain all day".
    def is_ice(h):
        return h[7] is not None and int(h[7]) in FREEZING_CODES
    ice_hours = [h for h in wet_hours if is_ice(h)]
    other = [h for h in wet_hours if not is_ice(h)]
    total = sum(h[2] or 0 for h in live_intv)
    spells = _spells(wet)
    window_hours = max(1, round((last - first) / 3600))
    rest = ' for the rest of today' if today else ' all day'

    def noun_of(hours):
        wet_codes = [h[7] for h in hours if h[7] is not None]
        if hours is wet_hours:
            # no wet code at all: the codes of the day, but never a dry
            # hour's freezing code (that would name an ordinary shower ice)
            fallback = [c for c in codes if int(c) not in FREEZING_CODES]
            return _noun(wet_codes or fallback, row.get('code'), ph)
        return _noun(wet_codes, None, phase(hours))

    def timing(noun, stamps, lead):
        """ When this one type falls, in words, over its own hours. """
        sp = _spells(stamps)
        if len(stamps) >= 0.75 * window_hours or (len(sp) == 1 and sp[0][0] <= first and sp[0][1] >= last):
            text = noun + rest
        elif len(sp) == 1 and sp[0][1] - sp[0][0] <= 2 * 3600:
            shower = ('snow shower' if noun == 'snow' else 'shower' if noun == 'rain'
                      else 'shower of rain and snow' if noun == 'rain and snow' else f'spell of {noun}')
            text = f'a brief {shower} between {span_label(sp[0][0], sp[0][1], tz, style, " and ")}'
        elif len(sp) == 1:
            s0, s1 = sp[0]
            if s0 <= first:
                text = f'{noun} until {hour_label(s1, tz, style)}'
            elif s1 >= last:
                text = f'{noun} from {hour_label(s0, tz, style)} on'
            else:
                text = f'{noun} from {span_label(s0, s1, tz, style)}'
        elif lead:
            text = f'{noun} on and off' + (' for the rest of today' if today else '')
        else:
            text = f'{noun} at times'
        return text[0].upper() + text[1:] if lead else text

    if ice_hours and other:
        ice_amt = sum(h[2] for h in ice_hours)
        other_amt = sum(h[2] for h in other)
        lead_hours, then_hours = (ice_hours, other) if ice_amt > other_amt + 1e-9 else (other, ice_hours)
    else:
        lead_hours, then_hours = wet_hours, []
    lead_set = {h[0] for h in lead_hours}

    # heaviest four hours, when a fair share of the water falls in them. One
    # type: every hour's water, traces too, exactly as before freezing rain
    # had its own clause. Two types: only the leading type's measurable hours
    # (the other's count as none), so "heaviest" describes what the sentence
    # names.
    bracket = None
    if then_hours:
        def counts(h):
            return h[0] in lead_set
        lead_total, lead_n, lead_spells = sum(h[2] for h in lead_hours), len(lead_hours), _spells(sorted(lead_set))
    else:
        def counts(h):
            return True
        lead_total, lead_n, lead_spells = total, len(wet), spells
    if lead_n >= 4 and lead_total >= 4 * floor:
        best = None
        for i in range(len(live_intv) - 3):
            chunk = live_intv[i:i + 4]
            s = sum((h[2] or 0) for h in chunk if counts(h))
            if best is None or s > best[0] + 1e-9:
                best = (s, chunk[0][0] - 3600, chunk[-1][0])
        wet_span = lead_spells[-1][1] - lead_spells[0][0] if lead_spells else 0
        # a real peak: a fair share of the water, falling clearly harder than
        # its wet-hour average (steady drizzle has no 'heaviest')
        if best and best[0] >= 0.35 * lead_total and wet_span > 4 * 3600 and \
                best[0] / 4 >= 1.5 * lead_total / lead_n:
            bracket = {'t0': best[1], 't1': best[2], 'amount': fmt_amount(best[0], pu),
                       'when': span_label(best[1], best[2], tz, style)}
            bracket['label'] = f'{bracket["amount"]} {pu}, {bracket["when"]}'

    # the precipitation sentence; a storm only on the evidence the band's code uses
    storm_t = next((t - 1800 for t in storm_hours(intv, floor) if not today or t > now), None)
    if not wet:
        pp = row.get('pp') if not today else max([h[3] or 0 for h in live_intv] or [0])
        precip = 'Dry' if (pp or 0) < 30 else 'Mostly dry'
        if today:
            precip += ' for the rest of today'
    else:
        precip = timing(noun_of(lead_hours), [h[0] for h in lead_hours], True)
        if bracket:
            precip += f', heaviest from {bracket["when"]}'
        if then_hours:
            precip += ', ' + timing(noun_of(then_hours), [h[0] for h in then_hours], False)

    # wind: the strongest gust over the window, timed as the hour it blew in
    gusts = [h for h in live_intv if h[5] is not None]
    peak = max(gusts, key=lambda h: h[5]) if gusts else None
    gust_kmh = peak[5] if peak else None
    gust_v = wind_from_kmh(gust_kmh, wcfg)
    peak_dir = None
    if peak:
        at = next((h for h in inst if h[0] == peak[0]), None)
        peak_dir = cardinal(at[6]) if at and at[6] is not None else None
    sentences = []
    if storm_t is not None:
        sentences.append(f'Thunderstorms possible {period_word(storm_t, tz)}')
    sentences.append(precip)
    if gust_kmh is not None and gust_kmh >= WINDY_GUST_KMH:
        g = f'force {gust_v}' if wlabel == 'bft' else f'{gust_v} {wlabel}'
        sentences.append(f'Windy, gusts to {g} {period_word(peak[0] - 1800, tz)}')
    elif not wet and gust_kmh is not None and gust_kmh >= BREEZY_GUST_KMH:
        g = f'force {gust_v}' if wlabel == 'bft' else f'{gust_v} {wlabel}'
        sentences.append(f'Breezy, gusts to {g}')
    elif not wet and storm_t is None and gust_kmh is not None and gust_kmh < CALM_GUST_KMH:
        sentences[-1] = sentences[-1] + ' and calm' if not today else sentences[-1].replace(
            'for the rest of today', 'and calm for the rest of today')
    lede = '. '.join(sentences) + '.'
    obs = observed(history, start, end, now, tz, style, units) if today else None
    if obs:
        freezing = SNOW_MAX_F if units.get('temp') == 'F' else SNOW_MAX_C
        snowed = any(h[0] <= now and h[1] is not None and h[1] <= freezing
                     and ((h[7] is not None and int(h[7]) in SNOW_CODES) or (snow_water(h) or 0) >= floor)
                     for h in intv)
        said = past_words(obs, tz, style, units, snowed)
        if said:
            lede = said + '. ' + lede

    # the three figures' notes
    pp_day = row.get('pp')
    if today:
        pp_rest = max([h[3] or 0 for h in live_intv] or [0])
        rain_note = f'{int(pp_rest)}% chance for the rest of today'
    else:
        rain_note = f'{pp_day}% chance' if pp_day is not None else ''
        if bracket:
            rain_note += f' · {bracket["amount"]} {pu} between {span_label(bracket["t0"], bracket["t1"], tz, style, " and ")}'
        elif len(spells) == 1 and wet and len(wet) < 0.75 * window_hours:
            rain_note += f' · {span_label(spells[0][0], spells[0][1], tz, style)}'
    # snow: how deep it falls, and how much of the day's water it is. Snowfall
    # is what lands, not what stays: at 33-36 F much of it melts. The amounts
    # are summed unrounded over the same hours as the day's total (every hour
    # in the window, traces included), so snow water + rain is the total.
    # Measurable hours decide only the phase. The depth is null when an hour
    # with water lacks its snowfall: the figure then says water, never "Rain".
    snow = None
    damp = [h for h in live_intv if (h[2] or 0) > 0]
    # freezing rain: the water of the measurable hours coded freezing, the
    # same hours the sentence names and the band's code counts. A freezing
    # code on a trace hour is no more ice than a trace of drizzle is rain:
    # its water stays in the rain figure.
    ice_water = sum(min(h[8], h[2]) if len(h) > 8 and h[8] is not None else h[2]
                    for h in ice_hours)
    if ph in ('snow', 'mix') and all(len(h) > 8 and h[8] is not None for h in damp):
        su = 'in' if pu == 'in' else 'cm'
        water = sum(max(0.0, h[2] - min(h[8], h[2])) for h in damp)
        depth = (sum(h[9] for h in damp)
                 if all(len(h) > 9 and h[9] is not None for h in damp) else None)
        small = 1 if su == 'in' else 2
        # 'rain' is the liquid that is not freezing: snow + rain + ice = total
        shown = None
        if depth and depth > 0:
            shown = f'{depth:.1f}' if depth < small else str(int(round(depth)))
            if float(shown) == 0:
                shown = None  # a trace: "up to 0.0 in of snow" says nothing true
        snow = {'depth': shown,
                'unit': su, 'water': fmt_amount(water, pu),
                'rain': fmt_amount(max(0.0, total - water - ice_water), pu)}
    ice = fmt_amount(ice_water, pu) if ice_water >= floor - 1e-9 else None
    if peak is None:
        wind_note = ''
    elif gust_kmh < CALM_GUST_KMH:
        wind_note = 'light' + (f', from the {peak_dir}' if peak_dir else '')
    else:
        wind_note = (f'from the {peak_dir}, ' if peak_dir else '') + \
            f'strongest {span_label(peak[0] - 3600, peak[0], tz, style)}'
    if today and wind_note:
        wind_note = f'rest of today: {wind_note}'
    temps = [(h[0], clamp_t(h[1])) for h in live_inst if h[1] is not None and h[0] < end]
    if today:
        lo_r = min(v for _, v in temps) if temps else None
        hi_r = max(v for _, v in temps) if temps else None
        temp_note = f'{round(lo_r)}° to {round(hi_r)}° for the rest of today' if temps else ''
    else:
        top = max(temps, key=lambda p: p[1]) if temps else None
        temp_note = f'high around {hour_label(top[0], tz, style)}' if top else ''
        flat_span = 2 if units.get('temp') == 'C' else 4
        if hi is not None and lo is not None and hi - lo <= flat_span:
            temp_note += (', ' if temp_note else '') + 'little change all day'

    ticks = []
    d = datetime.strptime(row['date'], '%Y-%m-%d')
    for hh in range(0, 24, 3):
        try:
            t = int(tz.localize(d + timedelta(hours=hh), is_dst=None).timestamp())
        except Exception:                                             # noqa: BLE001
            continue          # 2 AM on the spring-forward day does not exist
        ticks.append([t, hour_label(t, tz, style)])
    ticks.append([end, hour_label(end, tz, style)])

    sun_out = None
    if sun and sun[0] and sun[1] and start <= sun[0] < sun[1] <= end:
        sun_out = {'rise': sun[0], 'set': sun[1],
                   'riseLabel': hour_label(sun[0], tz, style), 'setLabel': hour_label(sun[1], tz, style)}

    gust_full = max(wind_from_kmh(WIND_FULL_KMH, wcfg), max([g[3] or 0 for g in draw_intv] or [0]))
    return {
        'date': row['date'], 'start': start, 'end': end, 'today': today,
        'nowTs': int(now) if today else None,
        'obs': obs,                 # today only: what the station recorded (observed()); null without a record
        'inst': draw_inst,          # [epoch, temp, wind, dirDeg]: values AT the stamp
        'intv': draw_intv,          # [endEpoch, precip, pp, gust, snowWater, freezing 0/1]: the hour ENDING at the stamp
        'phase': ph,                # the wet hours: 'rain', 'snow', 'mix', or null (dry, or no split)
        'ticks': ticks, 'sun': sun_out,
        'scale': {'rain': RAIN_FULL[pu], 'wind': gust_full},
        'lede': lede,
        'facts': {
            'rain': {'note': rain_note, 'hourlyTotal': fmt_amount(total, pu)},
            'snow': snow,           # {depth|null, unit, water, rain (not freezing)} on a snow or mixed day, else null
            'ice': ice,             # the freezing rain's water ("0.30"), or null
            'wind': {'value': gust_v, 'unit': wlabel, 'note': wind_note},
            'temp': {'note': temp_note},
        },
        'marks': {
            'rain': bracket,
            'gust': None if peak is None or gust_kmh < CALM_GUST_KMH else {
                't0': peak[0] - 3600, 't1': peak[0], 'value': gust_v,
                'label': (f'force {gust_v}' if wlabel == 'bft' else f'{gust_v} {wlabel}') + ', '
                         + span_label(peak[0] - 3600, peak[0], tz, style)},
        },
    }


def build(rows, parsed, tz, style, units, now, fetched_ts, history=None):
    """ The whole forecast.json document for the band's current rows. Days the
    hourly forecast cannot cover are listed with hourly: false. history: the
    station's own record for today (see observed()), or None. """
    hours, suns = parsed
    days = []
    for row in rows:
        if not row.get('date'):
            continue
        try:
            s = story(row, hours, suns.get(row['date']), tz, style, units, now, history if row.get('today') else None)
        except Exception:                                             # noqa: BLE001
            s = None
        days.append(s if s is not None else {'date': row['date'], 'hourly': False})
        if s is not None:
            s['hourly'] = True
    return {'version': VERSION, 'fetchedTs': int(fetched_ts), 'builtTs': int(now),
            'units': {'temp': units['temp'], 'precip': units['precip'], 'wind': wind_unit(units['wind'])},
            'clock': style, 'days': days}


def revision(fetched_ts, now, tz, style, units, rows, history_stamp=None):
    """ What forecast.json depends on, as a short tag: a new fetch, the
    station-local hour (today's "rest of today"), the units and clock style,
    the band rows themselves (today's figures follow WeatherFlow), and the
    station record behind today's plate (history_stamp, its refresh). """
    hour = datetime.fromtimestamp(now, tz).strftime('%Y%m%d%H')
    basis = json.dumps([int(fetched_ts), hour, style, units, rows, history_stamp], sort_keys=True, default=str)
    return f'{int(fetched_ts)}-{hour}-' + hashlib.sha1(basis.encode()).hexdigest()[:8]


def write_atomic(path, doc):
    """ Temp file + os.replace: a reader never sees half a file. """
    tmp = f'{path}.tmp.{os.getpid()}'
    with open(tmp, 'w') as f:
        json.dump(doc, f, allow_nan=False, separators=(',', ':'))
    os.replace(tmp, path)
