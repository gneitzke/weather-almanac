""" Layout in a real Chromium at the panel's 1024x600, tab bar on (skipped where
Playwright or its browser is missing). 2026-12-23 review: figures ran past their
columns, the temperature chart shrank its labels to 8 px whenever a second
forecast line showed, and the week strip's bars went full width when the strip
was rebuilt behind another tab. """
import json

import pytest

from tests.test_day_detail_browser import Feed, _open
from tests.test_radar_warnings_ux_page import browser  # noqa: F401

NOTE = dict(conditions='Partly cloudy until 11 AM today', conditionsNote='Wind-driven rain tomorrow')
CASES = {
    'usual': {},
    'gale': dict(windSpd=68.4, windAvg=52.1, windGust=88.8, windMax=101.3, rainToday=12.48, rainYear=112.6),
    'metric': dict(windUnit='km/h', windSpd=108.4, windAvg=88.2, windGust=144.7, windMax=151.2, tempUnit='°C',
                   temp=-12.4, rainUnit='mm', rainToday=112.4, rainMonth=412.3, rainYear=2214.8),
    'inhg': dict(slpUnit='inHg', slp=29.18, slpTrendPerHr=-0.07, slpTrendDesc='Falling rapidly'),
    'heat': dict(temp=104.6, feelsLike=112.3),
    'storm': dict(lightningActive=True, lightningDist='3-5', lightningDistNum=4, lightningSinceSec=42,
                  lightningRate=14.2, lightning3hr=1284, lightningToday=2210),
}
SPILL = r'''() => { const out = [];
  for (const p of document.querySelectorAll('.panel, .hero, .tile:not(.hidden)')) {
    const pad = parseFloat(getComputedStyle(p).paddingRight), R = p.getBoundingClientRect().right - pad;
    const w = document.createTreeWalker(p, NodeFilter.SHOW_TEXT); let n;
    while (n = w.nextNode()) { if (!n.data.trim() || n.parentElement.closest('.tile.hidden, [hidden], svg')) continue;
      const r = document.createRange(); r.selectNodeContents(n);
      for (const b of r.getClientRects()) if (b.width && b.right > R + 3) out.push(n.data.trim() + ' +' + Math.round(b.right - R)); } }
  const rain = document.querySelector('#tile-rain .p-value').getBoundingClientRect(), u = document.querySelector('#tile-rain .p-value .u').getBoundingClientRect();
  if (u.right > document.getElementById('raingauge').getBoundingClientRect().left) out.push('rain over the gauge');
  return out; }'''


class Dressed(Feed):
    def __init__(self, **extra):
        super().__init__()
        self.extra = extra

    def payload(self):
        return json.dumps(dict(json.loads(super().payload()), **self.extra))


@pytest.mark.parametrize('case', CASES)
def test_every_figure_stays_in_its_column(browser, case):  # noqa: F811
    ctx, page, errors = _open(browser, Dressed(**NOTE, **CASES[case]), '?theme=night&tabs=1')
    try:
        page.wait_for_timeout(400)
        assert page.evaluate(SPILL) == [] and errors == []
    finally:
        ctx.close()


def test_a_figure_that_jumps_while_shown_still_fits(browser):  # noqa: F811
    """ Wind and temperature count up over 0.6 s; the size must follow the
    figure they are counting to, and come back when it narrows again. """
    calm = dict(windUnit='km/h', windSpd=8.0)
    feed = Dressed(**calm)
    ctx, page, _ = _open(browser, feed, '?theme=night&tabs=1')
    size = '() => parseFloat(getComputedStyle(document.querySelector(".wind-spd")).fontSize)'
    shows = 'document.querySelector(".wind-spd").textContent === "%s"'
    try:
        page.wait_for_timeout(300)
        usual = page.evaluate(size)
        feed.extra = dict(calm, windSpd=108.4)
        page.wait_for_function(shows % '108.4', timeout=15000)
        assert page.evaluate(SPILL) == [] and page.evaluate(size) < usual
        feed.extra = calm
        page.wait_for_function(f'({size})() === {usual} && ' + shows % '8.0', timeout=15000)
    finally:
        ctx.close()


def test_the_temperature_chart_keeps_its_labels_and_width(browser):  # noqa: F811
    ctx, page, _ = _open(browser, Dressed(**NOTE, obsLow=32.4, obsLowTime='3:00\u00a0AM', obsHigh=44.0,
                                          obsHighTime='1:00\u00a0PM'), '?theme=night&tabs=1')
    try:
        page.wait_for_timeout(400)
        scale, height = page.evaluate('''() => { const s = document.querySelector(".hero .spark");
          return [document.querySelector("#spark-dyn .spark-lbl").getScreenCTM().a, s.clientHeight]; }''')
        assert scale > 0.97 and height < 104          # drawn for the height it got, not scaled down to it
    finally:
        ctx.close()


def test_the_week_strip_survives_a_rebuild_behind_another_tab(browser):  # noqa: F811
    feed = Dressed()
    ctx, page, _ = _open(browser, feed, '?theme=night&tabs=1')
    bars = '() => [...document.querySelectorAll("#ol-row .fill")].map(f => Math.round(f.getBoundingClientRect().width))'
    try:
        before = page.evaluate(bars)
        page.click('.tab[data-screen="s-moon"]')
        feed.extra = dict(temp=45.4)                  # a new rounded temperature rebuilds the strip
        page.wait_for_function('document.querySelector("[data-k=temp]").textContent === "45.4"', timeout=15000)
        page.click('.tab[data-screen="s-obs"]')
        assert page.evaluate(bars) == before and len(set(before)) > 1
    finally:
        ctx.close()
