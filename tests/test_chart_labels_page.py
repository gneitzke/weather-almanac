"""Chart labels stay whole and readable.

Barograph: the svg clips at its 42-unit viewBox, so every glyph must sit
inside it, and the 24 h high label must not sit on its own trace. A big
storm-day drop (1013.9 -> 988 mb, 2026-12-20) put the crest right under the
label, and the -24H / NOW captions always hung a unit past the bottom.

Temperature curve: a day that has only cooled since midnight peaks at x=0,
where the observed-high label (drawn up-left of its point) ran off the chart
and showed only a stray "M".

Both run the page's own code in node."""
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

HTML = Path('design/almanac/console_live.html').read_text()
HELPERS = HTML[HTML.index('  function isNum(v)'):HTML.index('  function clamp(v, lo, hi)')]
HELPERS += re.search(r'  function clamp\(v, lo, hi\).*\n', HTML).group(0)
BARO = HTML[HTML.index('  var baroGraph = {};'):HTML.index('/* ———— lightning range rings')]
SPARK = HTML[HTML.index('/* ———— Temperature sparkline'):]
SPARK = SPARK[:SPARK.index('el("circle", { class: "spark-now"')] + '}\n'

VIEW_H = float(re.search(r'<svg id="barograph" viewBox="0 0 250 ([\d.]+)"', HTML).group(1))
# Ink extents of the page's fonts, measured in Chromium with the embedded
# Source Sans 3 (800 weight): 10.5px digits rise 6.79 above the baseline,
# 11px caps 7.29; both descend 0.13. Rounded up for safety.
EXT_ASCENT, CAP_ASCENT, DESCENT = 7.0, 7.5, 0.3
LINE_HALF = 1.4          # .bg-line stroke-width 2.8

needs_node = pytest.mark.skipif(shutil.which('node') is None, reason='node not installed')

DOM = r'''
function Node(name) { this.name = name; this.attrs = {}; this.children = []; this.textContent = ""; this.style = {}; }
Node.prototype.setAttribute = function (k, v) { this.attrs[k] = String(v); };
Node.prototype.getAttribute = function (k) { return this.attrs[k]; };
Node.prototype.appendChild = function (c) { this.children.push(c); return c; };
Node.prototype.removeChild = function (c) { this.children.splice(this.children.indexOf(c), 1); };
Object.defineProperty(Node.prototype, "firstChild", { get: function () { return this.children[0] || null; } });
Node.prototype.getComputedTextLength = function () { return this.textContent.length * 6.2; };
var ids = { "barograph": new Node("svg"), "spark-dyn": new Node("g"), "temptone": new Node("linearGradient") };
var document = { createElementNS: function (ns, n) { return new Node(n); },
                 getElementById: function (id) { return ids[id] || null; } };
var NS = "";
function el(name, attrs, parent) {
  var e = document.createElementNS(NS, name);
  for (var k in attrs) e.setAttribute(k, attrs[k]);
  if (parent) parent.appendChild(e);
  return e;
}
function $(id) { return document.getElementById(id); }
'''


def node(body):
    r = subprocess.run(['node'], input=DOM + HELPERS + body, text=True, capture_output=True, timeout=10)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


def baro(values, unit='mb'):
    """Render a 24 h series (evenly spaced, oldest first) through renderBarograph."""
    end = 1_800_000_000
    step = 24 * 3600 / (len(values) - 1)
    series = [[end - 24 * 3600 + i * step, v] for i, v in enumerate(values)]
    data = {'ts': end, 'slpSeries': series, 'slpUnit': unit}
    return node(BARO + r'''
      renderBarograph(DATA);
      var t = baroGraph;
      function pts(d) { return d.replace(/[ML]/g, " ").trim().split(/\s+/).map(Number); }
      var p = pts(t.line.attrs.d), xs = [], ys = [];
      for (var i = 0; i < p.length; i += 2) { xs.push(p[i]); ys.push(p[i + 1]); }
      var caps = ids.barograph.children.filter(function (c) { return c.attrs["class"] === "bg-cap"; });
      console.log(JSON.stringify({
        xs: xs, ys: ys,
        hi: { x: +t.hi.attrs.x, y: +t.hi.attrs.y, shown: t.hi.style.opacity !== "0" },
        lo: { x: +t.lo.attrs.x, y: +t.lo.attrs.y, shown: t.lo.style.opacity !== "0" },
        caps: caps.map(function (c) { return +c.attrs.y; }),
        dot: { cy: +t.dot.attrs.cy, r: +t.dot.attrs.r }
      }));
    '''.replace('DATA', json.dumps(data)))


STORM = [1013.9 - 25.6 * (i / 96) ** 1.4 for i in range(97)]        # 2026-12-20: steady, then a 25 mb fall
FLAT = [1016.2 + 0.15 * ((i % 7) - 3) / 3 for i in range(97)]         # a still day: +/- 0.15 mb
RISING = [998.0 + 14 * i / 96 for i in range(97)]                     # recovery after a front
PEAK_MID = [1008 + 6 * (1 - abs(i - 48) / 48) for i in range(97)]    # crest in the middle of the day
INHG = [29.92 - 0.75 * i / 96 for i in range(97)]                     # an inHg station's storm


@needs_node
@pytest.mark.parametrize('values,unit', [(STORM, 'mb'), (FLAT, 'mb'), (RISING, 'mb'),
                                         (PEAK_MID, 'mb'), (INHG, 'inHg')],
                         ids=['storm', 'flat', 'rising', 'peak-mid', 'inhg'])
def test_every_barograph_glyph_stays_inside_the_viewbox(values, unit):
    got = baro(values, unit)
    for lbl in (got['hi'], got['lo']):
        if lbl['shown']:
            assert lbl['y'] - EXT_ASCENT >= 0, lbl
            assert lbl['y'] + DESCENT <= VIEW_H, lbl
    for y in got['caps']:
        assert y - CAP_ASCENT >= 0 and y + DESCENT <= VIEW_H, got['caps']
    assert min(got['ys']) - LINE_HALF >= 0 and max(got['ys']) + LINE_HALF <= VIEW_H


@needs_node
@pytest.mark.parametrize('values,unit', [(STORM, 'mb'), (PEAK_MID, 'mb'), (INHG, 'inHg')],
                         ids=['storm', 'peak-mid', 'inhg'])
def test_the_high_label_sits_clear_above_its_trace(values, unit):
    got = baro(values, unit)
    hi = got['hi']
    assert hi['shown']
    # the trace under the label's footprint (digits ~6 units wide each side
    # of x for a 6-character value at 10.5px)
    under = [y for x, y in zip(got['xs'], got['ys']) if abs(x - hi['x']) <= 18]
    assert under, 'label is not over the trace'
    assert hi['y'] + DESCENT <= min(under) - LINE_HALF, (hi['y'], min(under))


@needs_node
def test_captions_clear_the_now_dot_when_pressure_ends_at_its_low():
    got = baro(STORM)                       # the last sample is the 24 h low
    dot_bottom = got['dot']['cy'] + got['dot']['r']
    assert dot_bottom <= min(got['caps']) - CAP_ASCENT


@needs_node
def test_a_flat_day_is_not_stretched_to_full_height():
    got = baro(FLAT)
    assert max(got['ys']) - min(got['ys']) < 8     # 0.3 mb of wiggle stays a small wiggle


def spark(data):
    return node(SPARK + r'''
      renderSpark(DATA);
      var labels = ids["spark-dyn"].children.filter(function (c) { return c.name === "text"; });
      console.log(JSON.stringify(labels.map(function (t) {
        var w = t.textContent.length * 6.2, x = +t.attrs.x, a = t.attrs["text-anchor"];
        var x0 = a === "end" ? x - w : a === "start" ? x : x - w / 2;
        return { text: t.textContent, x0: x0, x1: x0 + w };
      })));
    '''.replace('DATA', json.dumps(data)))


@needs_node
def test_a_midnight_high_reads_inside_the_chart():
    # 2026-12-20: 35.4 at midnight, cooling all day to 32.5 at 3:14 PM
    got = spark({'time': '3:57\u00a0PM', 'temp': 32.5, 'tempUnit': '°F',
                 'obsHigh': 35.4, 'obsHighTime': '12:00\u00a0AM',
                 'obsLow': 32.5, 'obsLowTime': '3:14\u00a0PM'})
    high = [l for l in got if l['text'].startswith('35.4')]
    assert high, got
    assert high[0]['x0'] >= 0 and high[0]['x1'] <= 350, high


@needs_node
def test_an_afternoon_high_keeps_its_place_up_and_left():
    got = spark({'time': '6:00\u00a0PM', 'temp': 48.0, 'tempUnit': '°F',
                 'obsHigh': 51.1, 'obsHighTime': '2:10\u00a0PM',
                 'obsLow': 32.7, 'obsLowTime': '8:01\u00a0AM'})
    high = [l for l in got if l['text'].startswith('51.1')][0]
    peak_x = 350 * (14 + 10 / 60) / 24
    assert high['x1'] <= peak_x                    # still to the left of its point
