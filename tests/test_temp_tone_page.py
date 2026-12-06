"""The temperature curve takes its colour from the temperature: the line, the
dotted forecast and the fill under the observed curve all paint with
#temptone, a gradient anchored to fixed temperatures (32 °F water blue, 60 °F
ink, 85 °F vermilion). renderSpark pins the gradient's ends in each day's
chart space, so a colour means the same temperature on every day even though
the chart rescales. These tests run the page's own renderSpark in node."""
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

HTML = Path('design/almanac/console_live.html').read_text()
HELPERS = HTML[HTML.index('  function isNum(v)'):HTML.index('  function clamp(v, lo, hi)')]
HELPERS += re.search(r'  function clamp\(v, lo, hi\).*\n', HTML).group(0)
SPARK = HTML[HTML.index('/* ———— Temperature sparkline'):]
SPARK = SPARK[:SPARK.index('el("circle", { class: "spark-now"')]
SPARK += '}\n'   # close renderSpark after the now dot

needs_node = pytest.mark.skipif(shutil.which('node') is None, reason='node not installed')

DOM = r'''
function Node(name) { this.name = name; this.attrs = {}; this.children = []; this.textContent = ""; }
Node.prototype.setAttribute = function (k, v) { this.attrs[k] = String(v); };
Node.prototype.getAttribute = function (k) { return this.attrs[k]; };
Node.prototype.appendChild = function (c) { this.children.push(c); return c; };
Node.prototype.removeChild = function (c) { this.children.splice(this.children.indexOf(c), 1); };
Object.defineProperty(Node.prototype, "firstChild", { get: function () { return this.children[0] || null; } });
Node.prototype.getComputedTextLength = function () { return this.textContent.length * 6.2; };
var ids = { "spark-dyn": new Node("g"), "temptone": new Node("linearGradient") };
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


def run(data):
    script = DOM + HELPERS + SPARK + r'''
      renderSpark(DATA);
      var g = ids["spark-dyn"], t = ids["temptone"];
      console.log(JSON.stringify({
        y1: +t.attrs.y1, y2: +t.attrs.y2,
        paths: g.children.filter(function (c) { return c.name === "path"; })
                         .map(function (c) { return c.attrs["class"] || ""; })
      }));
    '''.replace('DATA', json.dumps(data))
    r = subprocess.run(['node'], input=script, text=True, capture_output=True, timeout=10)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


def day(unit, low, high, now):
    return {'time': '2:15 PM', 'temp': now, 'tempUnit': unit,
            'obsLow': low, 'obsLowTime': '8:01 AM', 'obsHigh': high, 'obsHighTime': '2:10 PM'}


def inverse_y(y, low, high):
    """Chart y back to a temperature: the scale spans exactly low..high here."""
    yBot, yTop = 84, 20
    return low + (yBot - y) / (yBot - yTop) * (high - low)


@needs_node
def test_the_ramp_is_pinned_to_32_and_85_fahrenheit_whatever_the_day():
    for low, high in [(32.7, 51.1), (64.2, 94.0), (12.4, 27.0)]:
        got = run(day('°F', low, high, high))
        assert inverse_y(got['y1'], low, high) == pytest.approx(32, abs=0.05)
        assert inverse_y(got['y2'], low, high) == pytest.approx(85, abs=0.05)


@needs_node
def test_a_celsius_console_gets_the_same_temperatures():
    low, high = 0.4, 10.6
    got = run(day('°C', low, high, high))
    assert inverse_y(got['y1'], low, high) == pytest.approx(0, abs=0.05)
    assert inverse_y(got['y2'], low, high) == pytest.approx((85 - 32) * 5 / 9, abs=0.05)


@needs_node
def test_fill_and_line_both_draw():
    got = run(day('°F', 32.7, 51.1, 51.0))
    assert 'spark-fill' in got['paths'] and 'spark-obs' in got['paths']


def test_line_forecast_and_fill_paint_with_the_temperature_tone():
    css = re.sub(r'/\*.*?\*/', '', HTML, flags=re.S)
    assert re.search(r'\.spark-obs\s*\{[^}]*stroke: url\(#temptone\)', css)
    assert re.search(r'\.spark-fx\s*\{[^}]*stroke: url\(#temptone\)', css)
    assert re.search(r'\.spark-fill\s*\{[^}]*fill: url\(#temptone\)', css)
    grad = re.search(r'<linearGradient id="temptone"[^>]*>(.*?)</linearGradient>', HTML, re.S)
    assert grad and 'gradientUnits="userSpaceOnUse"' in grad.group(0)
    stops = re.findall(r'offset="([\d.]+)"\s+style="stop-color:var\(--(\w+)\)', grad.group(1))
    assert [s[1] for s in stops] == ['water', 'ink', 'accent']
    assert float(stops[1][0]) == pytest.approx((60 - 32) / (85 - 32), abs=0.001)
    assert 'tempfill' not in HTML   # the old vermilion fade is gone
