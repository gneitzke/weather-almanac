""" The day-detail plate, page side (console_live.html), under node: the
shipped functions run as they ship against a forecast.json built by the real
lib/almanac_day_detail.py. Pins where the strip draws things (a gust at the
middle of the hour it blew in, its label above the peak, rain bars spanning
their hours, a 25-hour day scaled as 25 hours, nothing before now on today),
the daily-only fallback sentence, unit handling, the station's own calendar
date whatever the viewer's zone, and the wiring the plate depends on.
"""
import json
import os
import re
import shutil
import subprocess
from datetime import date, datetime
from pathlib import Path

import pytest
import pytz

from lib import almanac_day_detail as dd
from tests.fixtures import day_detail_week as wk

HTML = Path('design/almanac/console_live.html').read_text()
TZ = pytz.timezone('America/Los_Angeles')
needs_node = pytest.mark.skipif(shutil.which('node') is None, reason='node not installed')


def js_function(name):
    start = HTML.index('function ' + name + '(')
    depth = 0
    for i in range(HTML.index('{', start), len(HTML)):
        depth += {'{': 1, '}': -1}.get(HTML[i], 0)
        if depth == 0:
            return HTML[start:i + 1]
    raise AssertionError('unbalanced ' + name)


def js_var(name):
    m = re.search(r'var ' + name + r'\b.*?;\n', HTML, re.S)
    assert m, name
    return m.group(0)


PRELUDE = '\n'.join(
    [js_function(n) for n in ('isNum', 'clamp', 'smooth', '_olKind', 'ddWindFromKmh', 'ddWindLabel', 'ddGustText',
                              'ddInches', 'ddAmount', 'ddFallbackLede', 'ddDateParts', 'ddAgeText', 'ddEsc',
                              'ddValidDoc', 'ddRows', 'ddDayOf', 'ddStrip', 'ddRow', 'ddDayAlerts', 'ddAlertRefs', 'ddAlertsHTML')]
    + [js_var(n) for n in ('DD_MS', 'DD_WINDY_KMH', 'DD_WORD', 'DD_DAYS', 'DD_MONTHS', 'DD_TONE')])


def node(body, env=None):
    out = subprocess.run(['node'], input=PRELUDE + '\n' + body, text=True, capture_output=True, timeout=20,
                         env=dict(os.environ, **(env or {})))
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


def _doc(start=date(2026, 11, 28), days=None, now=None):
    om = wk.response(start, TZ, days=days)
    rows = wk.band_rows(om, start.isoformat())
    now = now if now is not None else int(TZ.localize(datetime(start.year, start.month, start.day)).timestamp()) - 60
    doc = dd.build(rows, dd.parse(om, TZ), TZ, '12 hr', {'temp': 'F', 'precip': 'in', 'wind': 'mph'}, now, now)
    doc['rev'] = 'r1'
    return doc


STRIP = r'''
var doc = DOC, day = ddDayOf(doc, DATE), W = 882, H = 260, svg = ddStrip(day, W, H, NOW);
var x0 = 58, x1 = W - 4;
function X(t) { return x0 + (t - day.start) / (day.end - day.start) * (x1 - x0); }
function nums(re) { var out = [], m; while ((m = re.exec(svg))) out.push(m.slice(1).map(Number)); return out; }
var pk = nums(/<circle class="dd-pk" cx="([\d.]+)" cy="([\d.]+)"/g);
var lw = nums(/<text class="dd-lw dd-knock" x="([\d.]+)" y="([\d.]+)"/g);
var bars = nums(/<rect class="dd-bar" x="([\d.]+)" y="[\d.]+" width="([\d.]+)"/g);
var temps = nums(/<text class="dd-t" x="([\d.]+)"/g);
var gust = day.marks.gust;
console.log(JSON.stringify({
  svgOk: svg.indexOf("<svg") === 0 && svg.slice(-6) === "</svg>",
  peak: pk[0] || null, label: lw[0] || null,
  gustMid: gust ? X((gust.t0 + gust.t1) / 2) : null,
  bars: bars, wet: day.intv.filter(function (p) { return p[1] > 0; }).map(function (p) { return [X(p[0] - 3600), X(p[0])]; }),
  temps: temps.map(function (t) { return t[0]; }),
  tickX: day.ticks.map(function (k) { return X(k[0]); }),
  nowX: isNum(NOW) ? X(NOW) : null,
  dry: svg.indexOf("No rain expected") >= 0, now: svg.indexOf('class="dd-now"') >= 0,
  hatch: svg.indexOf("dd-hatch") >= 0, span: (day.end - day.start) / 3600
}));
'''


def _strip(doc, iso, now='null'):
    return node(STRIP.replace('DOC', json.dumps(doc)).replace('DATE', json.dumps(iso)).replace('NOW', str(now)))


@needs_node
def test_the_peak_gust_sits_mid_hour_and_its_label_above_it():
    """ Reviewer's two findings: the line ran through "38 mph at 5 PM", and the
    marker plotted half an hour late. The gust blew between 4 and 5 PM: it is
    drawn at 4:30, on the same axis as the hour labels, its label over it. """
    got = _strip(_doc(), '2026-11-30')
    assert got['svgOk']
    assert abs(got['peak'][0] - got['gustMid']) < 0.11
    assert got['label'][1] < got['peak'][1] - 6           # baseline above the marker: the line peaks here
    tick_4pm = got['tickX'][5]                             # ticks: 0,3,6,9,12,15,18,21,24 -> 3 PM is [5]
    assert tick_4pm < got['peak'][0] < got['tickX'][6]


@needs_node
def test_rain_bars_span_the_hour_they_fell_in():
    got = _strip(_doc(), '2026-11-30')
    assert len(got['bars']) == len(got['wet'])
    for (x, w), (a, b) in zip(got['bars'], got['wet']):
        assert abs(x - (a + 2)) < 0.11 and abs((x + w) - (b - 2)) < 0.11


@needs_node
def test_temperatures_sit_on_their_ticks():
    got = _strip(_doc(), '2026-11-30')
    assert got['temps'] == pytest.approx(got['tickX'][:-1], abs=0.11)


@needs_node
def test_a_25_hour_day_is_drawn_as_25_hours():
    plain = [dict(code=3, T=[45.0] * 24, P=[0] * 24, POP=[5] * 24, W=[8] * 24, G=[24] * 24, D=[180] * 24, C=[3] * 24)] * 5
    doc = _doc(start=date(2026, 10, 30), days=plain)
    got = _strip(doc, '2026-11-01')
    assert got['span'] == 25
    # 3 AM PST is four real hours after midnight PDT
    assert got['tickX'][1] - got['tickX'][0] == pytest.approx(4 / 25 * (878 - 58), abs=0.11)
    assert got['dry']


@needs_node
def test_today_draws_nothing_before_now():
    start = date(2026, 11, 28)
    now = int(TZ.localize(datetime(2026, 11, 28, 13, 30)).timestamp())
    days = list(wk.WEEK)
    days[0] = wk.WINDY_RAIN                                # rain all day today
    doc = _doc(start=start, days=days, now=now)
    got = _strip(doc, '2026-11-28', now)
    assert got['now'] and got['hatch']
    assert all(x >= got['nowX'] - 0.11 for x, _ in got['bars'])
    assert all(x >= got['nowX'] - 1 for x in got['temps'])


@needs_node
def test_the_fallback_sentence_comes_from_the_band_row_alone():
    got = node(r'''
var out = {};
out.windyRain = ddFallbackLede({ code: 63, qpf: 0.6, gust: 61, pp: 94 }, { rainUnit: "in", windUnit: "mph" });
out.metric = ddFallbackLede({ code: 73, qpf: 12, gust: 10 }, { rainUnit: "cm", windUnit: "km/h" });
out.clear = ddFallbackLede({ code: 0, qpf: 0, gust: 8 }, { rainUnit: "in", windUnit: "mph" });
out.windy = ddFallbackLede({ code: 3, qpf: 0, gust: 50 }, { rainUnit: "in", windUnit: "kts" });
out.storm = ddFallbackLede({ code: 95, qpf: 0.3, gust: 30 }, { rainUnit: "in", windUnit: "mph" });
out.bft = ddFallbackLede({ code: 61, qpf: 0.004, gust: 61 }, { rainUnit: "in", windUnit: "bft" });
out.noUnit = ddFallbackLede({ code: 63, qpf: 0.6, gust: 61 }, { rainUnit: "in", windUnit: null });
console.log(JSON.stringify(out));
''')
    assert got == {
        'windyRain': 'Rain, about 0.60 in, with gusts to 38 mph.',
        'metric': 'Snow, about 12.0 mm of water.',     # a cm console: the band's own mm, named as water
        'clear': 'Clear.',
        'windy': 'Windy, gusts to 27 kts.',
        'storm': 'Thunderstorms, about 0.30 in.',
        'bft': 'Rain, with gusts to force 7.',         # under the band's 0.01 in floor: no amount
        'noUnit': 'Rain, about 0.60 in, with gusts to 38 mph.',
    }


@needs_node
def test_every_wind_unit_converts_like_the_engine():
    cases = {'mph': 'mph', 'km/h': 'kph', 'kts': 'kts', 'm/s': 'mps', 'bft': 'bft'}
    got = node('console.log(JSON.stringify([0, 12, 45, 61, 100].map(function (k) { return '
               + json.dumps(list(cases)) + '.map(function (u) { return ddWindFromKmh(k, u); }); })));')
    want = [[dd.wind_from_kmh(k, cfg) for cfg in cases.values()] for k in (0, 12, 45, 61, 100)]
    assert got == want


@needs_node
def test_the_date_is_the_stations_whatever_the_viewers_zone():
    for zone in ('UTC', 'Pacific/Kiritimati', 'Pacific/Pago_Pago'):
        got = node('console.log(JSON.stringify(ddDateParts("2026-11-30")));', env={'TZ': zone})
        assert got == {'weekday': 'Monday', 'label': '30 November'}


@needs_node
def test_only_the_named_revision_with_a_whole_day_is_drawn():
    doc = _doc()
    got = node('var doc = ' + json.dumps(doc) + r''';
var bad = JSON.parse(JSON.stringify(doc)); bad.days[2].inst = "x";
console.log(JSON.stringify({
  ok: ddValidDoc(doc, "r1"), otherRev: ddValidDoc(doc, "r2"), noDays: ddValidDoc({ version: 1, rev: "r1" }, "r1"),
  v2: ddValidDoc(Object.assign({}, doc, { version: 2 }), "r1"), nul: ddValidDoc(null, "r1"),
  day: !!ddDayOf(doc, "2026-11-30"), absent: ddDayOf(doc, "2030-01-01"), broken: ddDayOf(bad, "2026-11-30"),
  dailyOnly: ddDayOf({ days: [{ date: "2026-11-30", hourly: false }] }, "2026-11-30")
}));''')
    assert got == {'ok': True, 'otherRev': False, 'noDays': False, 'v2': False, 'nul': False,
                   'day': True, 'absent': None, 'broken': None, 'dailyOnly': None}


@needs_node
def test_text_from_the_file_is_escaped():
    doc = _doc()
    doc['days'][2]['marks']['gust']['label'] = '<img src=x onerror=alert(1)>'
    got = _strip(doc, '2026-11-30')
    assert got['svgOk']
    out = node('var d = ' + json.dumps(doc) + '; console.log(JSON.stringify(ddStrip(ddDayOf(d, "2026-11-30"), 882, 260, null)));')
    assert '<img' not in out and '&lt;img' in out


def test_wiring():
    css = re.sub(r'/\*.*?\*/', '', HTML, flags=re.S)
    # the plate holds the rain gauge's motion through the motion budget, both places it decides
    assert '$("s-obs").classList.contains("active") && !ddCovers();' in HTML
    assert '!_reduceMotion && !ddCovers();' in HTML
    assert 'if (typeof motionSync === "function") motionSync();   /* hand the rain back' in HTML
    # another screen, every render, the band rebuild
    assert 'if (id !== "s-obs" && typeof ddCovers === "function" && ddCovers()) ddClose();' in HTML
    assert '    ddOnData(data);\n  }' in HTML
    assert "ddSyncBand();                      /* the lit day survives the rebuild */" in HTML
    assert 'data-date="\' + d.date + \'" role="button" tabindex="0"' in HTML
    assert '$("ol-row").addEventListener("click"' in HTML           # delegated: survives innerHTML
    # the countdown steps from a timer (no 20 s animation for Blink to draw at 60 fps)
    assert 'var DD_MS = 20000, DD_TICK_MS = 200, DD_GUARD_MS = 350' in HTML
    assert 'dd.timer = setTimeout(ddTick, DD_TICK_MS);' in HTML
    block = css[css.index('.outlook .od[data-date]'):css.index('.dd-knock')]
    assert 'animation' not in block and 'backdrop-filter' not in block and 'filter:' not in block
    # tokens: paper, night, and the night media query
    for token in ('--dd-surface', '--dd-soft', '--dd-scrim', '--dd-scrim-band', '--dd-lift'):
        assert css.count(token + ':') == 3, token
    assert '@media (prefers-reduced-motion: reduce) {\n    .dd, .dd.off, .dd-scrim { transition: opacity 120ms linear; transform: none; }' in css
    # fetched only by revision, never cached
    assert 'fetch("forecast.json?rev=" + encodeURIComponent(rev)' in HTML and 'cache: "no-store"' in HTML


# ---------------------------------------------------------------- today's record
def _today_doc(gaps=(), history=True):
    day = date(2026, 11, 28)
    now = int(TZ.localize(datetime(2026, 11, 28, 14, 30)).timestamp())
    om = wk.response(day, TZ)
    rows = wk.band_rows(om, day.isoformat(), (36, 48), tz=TZ)
    hist = {'rows': wk.station_rows(day, TZ, now, gaps=gaps), 'nc_rain': False, 'stamp': [1, now]} if history else None
    doc = dd.build(rows, dd.parse(om, TZ), TZ, '12 hr', {'temp': 'F', 'precip': 'in', 'wind': 'mph'}, now, now, hist)
    doc['rev'] = 'r1'
    return doc, now


RECORD = r'''
var doc = __DOC__, day = ddDayOf(doc, "2026-11-28"), W = 882, H = 260, NOWTS = __NOW__;
var svg = ddStrip(day, W, H, NOWTS, __LIVE__), x0 = 58, x1 = W - 4;
function X(t) { return x0 + (t - day.start) / (day.end - day.start) * (x1 - x0); }
function all(re) { var out = [], m; while ((m = re.exec(svg))) out.push(m.slice(1)); return out; }
var bars = all(/<rect class="dd-bar( fc)?" x="([\d.]+)"/g).map(function (m) { return [!!m[0], +m[1]]; });
console.log(JSON.stringify({
  nowX: X(NOWTS), recBars: bars.filter(function (b) { return !b[0]; }).map(function (b) { return b[1]; }),
  fcBars: bars.filter(function (b) { return b[0]; }).length,
  hatch: all(/<rect fill="url\(#dd-hatch\)" x="([\d.]+)" y="[\d.]+" width="([\d.]+)"/g).map(function (m) { return [+m[0], +m[1]]; }),
  gaps: (day.obs && day.obs.gaps || []).map(function (g) { return [X(g[0]), X(g[1]) - X(g[0])]; }),
  recGust: all(/<path class="dd-gust" d=/g).length, fcGust: all(/<path class="dd-gust fc" d=/g).length,
  solidT: all(/<text class="dd-t" x="([\d.]+)"/g).map(function (m) { return +m[0]; }),
  fcT: all(/<text class="dd-t fc" x="([\d.]+)"/g).map(function (m) { return +m[0]; }),
  legend: all(/class="dd-legend dd-knock"[^>]*>([a-z]+)</g).map(function (m) { return m[0]; }),
  labels: all(/<text class="dd-lw dd-knock"[^>]*>([^<]+)</g).map(function (m) { return m[0]; })
}));
'''


def _record(doc, now, live='{ windMax: 36 }'):
    return node(RECORD.replace('__DOC__', json.dumps(doc)).replace('__NOW__', str(now)).replace('__LIVE__', live))


@needs_node
def test_the_record_is_solid_and_the_forecast_is_not():
    doc, now = _today_doc()
    got = _record(doc, now)
    assert len(got['recBars']) == 6 and all(x < got['nowX'] for x in got['recBars'])   # 5 to 11 AM, solid
    assert got['fcGust'] == 1 and got['recGust'] == 1                                  # dotted ahead, solid behind
    assert got['solidT'] and all(x <= got['nowX'] for x in got['solidT'])
    assert got['fcT'] and all(x > got['nowX'] for x in got['fcT'])
    assert got['legend'] == ['recorded', 'forecast'] and got['hatch'] == []
    assert got['labels'] == ['36 mph, 7:31 AM']


@needs_node
def test_an_outage_is_hatched_and_the_line_breaks_across_it():
    doc, now = _today_doc(gaps=[(2, 4)])
    got = _record(doc, now)
    assert len(got['hatch']) == 1 and got['hatch'][0] == pytest.approx(got['gaps'][0], abs=0.11)
    assert got['recGust'] == 2                                       # before and after the outage, never across


@needs_node
def test_the_peaks_time_shows_only_while_the_main_screen_agrees():
    doc, now = _today_doc()
    assert _record(doc, now, '{ windMax: 37 }')['labels'] == ['36 mph']       # a newer gust: no stale time
    assert _record(doc, now, 'undefined')['labels'] == ['36 mph']


@needs_node
def test_without_a_record_the_past_is_hatched_and_nothing_is_drawn_there():
    doc, now = _today_doc(history=False)
    got = _record(doc, now)
    assert got['recBars'] == [] and got['recGust'] == 0 and got['solidT'] == []
    assert len(got['hatch']) == 1 and got['hatch'][0][0] == pytest.approx(58, abs=0.11)
    assert got['hatch'][0][0] + got['hatch'][0][1] == pytest.approx(got['nowX'], abs=0.11)


# ---------------------------------------------------------------- the day's alerts
def _span(event, tone, start, end, days, refs=('a',), when='when'):
    return {'event': event, 'tone': tone, 'level': 'advisory', 'priority': 2, 'start': start, 'end': end,
            'days': days, 'refs': list(refs), 'whenText': when, 'startKnown': True}


@needs_node
def test_only_the_days_alerts_and_at_most_two_chips():
    doc = _doc()
    mon = next(d for d in doc['days'] if d['date'] == '2026-11-30')
    spans = [_span('High Wind Warning', 'accent', mon['start'] + 14 * 3600, mon['end'] + 6 * 3600, ['2026-11-30', '2026-12-01']),
             _span('Wind Advisory', 'water', mon['start'] + 10 * 3600, mon['start'] + 18 * 3600, ['2026-11-30']),
             _span('Flood Watch', 'brass', mon['start'] + 4 * 3600, None, ['2026-11-30', '2026-12-01']),
             _span('<b>Elsewhere</b>', 'brass', mon['end'], mon['end'] + 3600, ['2026-12-01'])]
    got = node('var data = { alertSpans: ' + json.dumps(spans) + ', alertsStale: true, alertsAsOf: "1:52\\u00a0PM" };'
               r'''
var mon = ddDayAlerts(data, "2026-11-30"), tue = ddDayAlerts(data, "2026-12-01");
console.log(JSON.stringify({ mon: mon.map(function (a) { return a.event; }), tue: tue.length,
  html: ddAlertsHTML(mon, data), none: ddAlertsHTML([], data),
  tueHtml: ddAlertsHTML(tue.filter(function (a) { return a.event.indexOf("Else") >= 0; }), data) }));''')
    assert got['mon'] == ['High Wind Warning', 'Wind Advisory', 'Flood Watch']
    assert got['html'].count('class="dd-al"') == 2 and '+1 more' in got['html']
    assert 'dd-alerts stale' in got['html'] and 'as of 1:52 PM' in got['html']
    assert '--al: var(--accent)' in got['html'] and '--al: var(--water)' in got['html']
    assert got['none'] == '' and '&lt;b&gt;Elsewhere' in got['tueHtml']


@needs_node
def test_rails_mark_the_hours_each_alert_covers():
    doc = _doc()
    mon = next(d for d in doc['days'] if d['date'] == '2026-11-30')
    spans = [_span('High Wind Warning', 'accent', mon['start'] + 14 * 3600, mon['end'] + 6 * 3600, ['2026-11-30']),
             _span('Wind Advisory', 'water', mon['start'] + 10 * 3600, mon['start'] + 18 * 3600, ['2026-11-30']),
             _span('Flood Watch', 'brass', mon['start'] - 3600, None, ['2026-11-30'])]
    got = node('var doc = ' + json.dumps(doc) + ', spans = ' + json.dumps(spans) + r''';
var day = ddDayOf(doc, "2026-11-30"), svg = ddStrip(day, 882, 260, null, null, spans), x0 = 58, x1 = 878;
function X(t) { return x0 + (t - day.start) / (day.end - day.start) * (x1 - x0); }
var rails = [], m, re = /<line class="dd-rail( open)?" x1="([\d.]+)" x2="([\d.]+)"/g;
while ((m = re.exec(svg))) rails.push([!!m[1], +m[2], +m[3]]);
console.log(JSON.stringify({ rails: rails, tints: (svg.match(/class="dd-al-tint"/g) || []).length,
  want: [[X(spans[0].start), x1], [X(spans[1].start), X(spans[1].end)], [x0, x1]] }));''')
    assert [r[0] for r in got['rails']] == [False, False, True]          # the open-ended one is dashed
    for (_, a, b), (wa, wb) in zip(got['rails'], got['want']):
        assert a == pytest.approx(wa, abs=0.11) and b == pytest.approx(wb, abs=0.11)   # clipped to the day
    assert got['tints'] == 1                                             # only the most severe tints its hours
