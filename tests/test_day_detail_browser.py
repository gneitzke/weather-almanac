""" The day-detail plate in a real Chromium (skipped where Playwright or its
browser is missing), driven against a scripted engine: wx.json polls and
forecast.json served from memory through request interception, no server,
no network. Open, switch, the lit day, Dismiss, the scrim and its 350 ms
guard, Escape and focus, the 20 s line (stepped from a timer, not animated)
and its auto-dismiss, a touch restarting it, data refresh NOT restarting it,
a new alert or another screen closing it, the band rebuilding under it, a day
vanishing, the rain gauge's motion held and handed back, the plate placed
above the band with the tab bar on and at 800x480, and failed, malformed or
mismatched forecast files falling back to the band's own figures.
"""
import json
import time
from datetime import datetime
from pathlib import Path

import pytest
import pytz

from lib import almanac_day_detail as dd
from tests.fixtures import day_detail_week as wk
from tests.test_radar_warnings_ux_page import BOOT, PAGE, browser  # noqa: F401

TZ = pytz.timezone('America/Los_Angeles')
BASE = json.loads(Path('tests/fixtures/radar_engine_contract_payload.json').read_text())['wx.json']
UNITS = {'temp': 'F', 'precip': 'in', 'wind': 'mph'}


def _afternoon():
    """ A station zone where it is 2:30 PM right now. The page checks every
    timestamp against the real clock, so the time of day is moved, not the
    time: a test that needs the morning's record behind it cannot depend on
    when the suite runs (it failed every night just after midnight). """
    utc = datetime.utcnow()
    offset = (14 * 60 + 30) - (utc.hour * 60 + utc.minute)
    offset = (offset + 720) % 1440 - 720
    return pytz.FixedOffset(int(round(offset / 15)) * 15)


class Feed:
    """ The scripted engine: the band rows, the file, and what goes wrong. """

    def __init__(self, tz=TZ):
        now = time.time()
        self.tz = tz
        local = datetime.fromtimestamp(now, tz)
        self.today = local.date().isoformat()
        self.om = wk.response(local.date(), tz)
        self.rows = wk.band_rows(self.om, self.today, (36, 48), tz=tz)
        self.fetched = int(now) - 1500
        self.rev = f'{self.fetched}-2026112914-a1b2c3d4'          # the engine's form: fetch-hour-hash
        self.forecast_delay = 0.0
        self.doc = dd.build(self.rows, dd.parse(self.om, tz), tz, '12 hr', UNITS, now, self.fetched)
        self.doc['rev'] = self.rev
        self.alerts, self.forecast_status, self.forecast_body = [], 200, None
        self.spans = None                                  # wx.json alertSpans, when set
        self.forecast_hits = 0

    def payload(self):
        return json.dumps(dict(BASE, ts=int(time.time()), obsTs=int(time.time()) - 30, obsAgeSec=30,
                               fcDaily=self.rows, fcStale=False, fcAgeSec=int(time.time()) - self.fetched,
                               fcDetailRev=self.rev, alerts=self.alerts, alertCount=len(self.alerts),
                               rainRateMm=6.0, rainRateInstMm=6.0, rainRate=0.24, rainUnit='in', rainToday=0.12,
                               windUnit='mph', temp=43.8, **({} if self.spans is None else {'alertSpans': self.spans})))

    def forecast(self):
        self.forecast_hits += 1
        if self.forecast_delay:
            time.sleep(self.forecast_delay)
        body = self.forecast_body if self.forecast_body is not None else json.dumps(self.doc)
        return self.forecast_status, body


def _open(browser, feed, query='?theme=paper', viewport=(1024, 600)):  # noqa: F811
    html = PAGE.read_text()
    ctx = browser.new_context(viewport=dict(width=viewport[0], height=viewport[1]))
    page = ctx.new_page()
    errors = []
    page.on('pageerror', lambda e: errors.append(str(e)))

    def route(r):
        url = r.request.url
        if url.split('?')[0] == BOOT:
            return r.fulfill(status=200, content_type='text/html', body=html)
        if '/wx.json' in url:
            return r.fulfill(status=200, content_type='application/json', body=feed.payload(),
                             headers={'X-Radar-Panel': '1', 'Cache-Control': 'no-store'})
        if '/forecast.json' in url:
            status, body = feed.forecast()
            return r.fulfill(status=status, content_type='application/json', body=body)
        return r.fulfill(status=503, body='')

    page.route('**/*', route)
    page.goto(BOOT + query)
    page.wait_for_function('document.querySelectorAll("#ol-row .od[data-date]").length >= 3', timeout=15000)
    return ctx, page, errors


def _date(feed, i):
    return feed.rows[i]['date']


def _tap_day(page, date):
    page.click(f'#ol-row .od[data-date="{date}"]')


def _state(page):
    return page.evaluate('''(() => ({
      open: dd.open, date: dd.date, hidden: document.getElementById("dd").hidden,
      lit: [...document.querySelectorAll(".od.dd-lit")].map(e => e.dataset.date),
      title: document.getElementById("dd-day").textContent,
      lede: (document.querySelector(".dd-lede") || {}).textContent,
      strip: !!document.querySelector("#dd-strip svg"), gone: (document.querySelector(".dd-gone .big") || {}).textContent || null,
      focus: document.activeElement && (document.activeElement.id || document.activeElement.dataset.date || document.activeElement.tagName),
      t0: dd.t0, scale: document.getElementById("dd-count").style.transform
    }))()''')


def _until(page, js, timeout=8):
    page.wait_for_function(js, timeout=timeout * 1000)


def test_open_switch_lit_day_and_dismiss(browser):  # noqa: F811
    feed = Feed()
    ctx, page, errors = _open(browser, feed)
    try:
        mon, tue = _date(feed, 2), _date(feed, 3)
        _tap_day(page, mon)
        _until(page, 'dd.open && !!document.querySelector("#dd-strip svg")')
        s = _state(page)
        assert s['lit'] == [mon] and not s['hidden'] and s['focus'] == 'dd-dismiss'
        assert s['lede'].startswith('Rain all day, heaviest from noon to 4')
        assert page.get_attribute(f'.od[data-date="{mon}"]', 'aria-expanded') == 'true'
        assert feed.forecast_hits == 1

        t0 = s['t0']
        page.wait_for_timeout(300)
        _tap_day(page, tue)                                  # another day: switch in place, restart
        s = _state(page)
        assert s['open'] and s['date'] == tue and s['lit'] == [tue] and s['t0'] > t0
        assert feed.forecast_hits == 1                       # same revision: no second fetch

        _tap_day(page, tue)                                  # the lit day again: close
        _until(page, '!dd.open && document.getElementById("dd").hidden')
        assert _state(page)['lit'] == []

        _tap_day(page, mon)
        _until(page, 'dd.open')
        page.click('#dd-dismiss')
        _until(page, '!dd.open')
        assert not errors
    finally:
        ctx.close()


def test_scrim_guard_escape_and_focus(browser):  # noqa: F811
    feed = Feed()
    ctx, page, errors = _open(browser, feed)
    try:
        mon = _date(feed, 2)
        _tap_day(page, mon)
        page.mouse.click(20, 300)                            # within 350 ms: the opening tap's echo
        assert _state(page)['open']
        page.wait_for_timeout(400)
        page.mouse.click(20, 300)
        _until(page, '!dd.open')

        page.focus(f'.od[data-date="{mon}"]')
        page.keyboard.press('Enter')
        _until(page, 'dd.open')
        page.keyboard.press('Tab')                           # focus stays on the plate
        assert _state(page)['focus'] == 'dd-dismiss'
        page.keyboard.press('Escape')
        _until(page, '!dd.open')
        assert _state(page)['focus'] == mon                  # back where the keyboard was
        assert not errors
    finally:
        ctx.close()


def test_the_line_steps_from_a_timer_and_closes_the_plate(browser):  # noqa: F811
    feed = Feed()
    ctx, page, errors = _open(browser, feed)
    try:
        _tap_day(page, _date(feed, 2))
        _until(page, 'dd.open')
        changes = page.evaluate('''new Promise(res => {
          var n = 0, el = document.getElementById("dd-count");
          var mo = new MutationObserver(() => n++); mo.observe(el, { attributes: true, attributeFilter: ["style"] });
          setTimeout(() => { mo.disconnect(); res(n); }, 2000);
        })''')
        assert 8 <= changes <= 12                                    # about 5 Hz, not 60
        assert page.evaluate('getComputedStyle(document.getElementById("dd-count")).animationName') == 'none'
        frac = float(_state(page)['scale'][7:-1])
        assert 0.08 < frac < 0.2

        page.evaluate('dd.t0 -= 15000')                              # 17 s in
        page.click('#dd-body')                                       # a touch inside restarts
        assert float(_state(page)['scale'][7:-1]) < 0.05

        page.evaluate('dd.t0 = performance.now() - 19700')
        _until(page, '!dd.open', timeout=3)                          # 20 s: back to the console
        assert not errors
    finally:
        ctx.close()


def test_refresh_redraws_in_place_and_alerts_screens_and_vanishing_days_close(browser):  # noqa: F811
    feed = Feed()
    feed.alerts = [{'event': 'Wind Advisory', 'tone': 'brass', 'level': 'advisory', 'priority': 2}]
    ctx, page, errors = _open(browser, feed)
    try:
        mon = _date(feed, 2)
        _tap_day(page, mon)
        _until(page, 'dd.open && !!document.querySelector("#dd-strip svg")')
        t0 = _state(page)['t0']
        feed.rows = [dict(r, hi=r['hi'] + 1) if r['date'] == mon else r for r in feed.rows]   # the band rebuilds
        _until(page, f'[...document.querySelectorAll(".dd-fig b")].pop().textContent === "{feed.rows[2]["hi"]}°"')
        s = _state(page)
        assert s['open'] and s['t0'] == t0 and s['lit'] == [mon]     # redrawn, not restarted; still lit

        feed.alerts = feed.alerts + [{'event': 'Flood Watch', 'tone': 'water', 'level': 'watch', 'priority': 3}]
        _until(page, '!dd.open')                                      # a NEW alert takes the screen back

        _tap_day(page, mon)
        _until(page, 'dd.open')
        page.evaluate('activate("s-moon")')                           # another screen takes over
        _until(page, '!dd.open')
        page.evaluate('activate("s-obs")')

        _tap_day(page, mon)
        _until(page, 'dd.open')
        feed.rows = [r for r in feed.rows if r['date'] != mon]        # the day leaves the band
        _until(page, '!dd.open')
        assert not errors
    finally:
        ctx.close()


def test_the_rain_gauge_holds_still_under_the_plate_and_moves_again_after(browser):  # noqa: F811
    feed = Feed()
    ctx, page, errors = _open(browser, feed)
    try:
        moving = '''(() => { const a = document.getElementById("raingauge").getAnimations({ subtree: true });
          return { raf: !!motion.raf, n: a.length, running: a.filter(x => x.playState === "running").length,
                   clocked: a.filter(x => x._motion && x.playState === "paused").length }; })()'''
        page.wait_for_function('!!motion.raf', timeout=15000)
        _tap_day(page, _date(feed, 2))
        _until(page, 'dd.open')
        held = page.evaluate(moving)
        assert not held['raf'] and held['running'] == 0              # nothing ticks behind the plate
        before = page.evaluate('document.getElementById("raingauge").getAnimations({subtree:true})'
                               '.map(a => a.currentTime)')
        page.wait_for_timeout(1000)
        after = page.evaluate('document.getElementById("raingauge").getAnimations({subtree:true})'
                              '.map(a => a.currentTime)')
        assert before == after
        page.click('#dd-dismiss')
        page.wait_for_function('!!motion.raf', timeout=5000)        # handed back to the motion budget
        assert not errors
    finally:
        ctx.close()


@pytest.mark.parametrize('status, body, why', [
    (404, '{"error":"no forecast yet"}', 'missing'),
    (200, '{"version":1,"rev":"another","days":[]}', 'another revision'),
    (200, '{"version":1,"rev":', 'malformed'),
])
def test_a_bad_forecast_file_falls_back_to_the_bands_figures(browser, status, body, why):  # noqa: F811
    feed = Feed()
    feed.forecast_status, feed.forecast_body = status, body
    ctx, page, errors = _open(browser, feed)
    try:
        _tap_day(page, _date(feed, 2))
        _until(page, 'dd.open && !!document.querySelector(".dd-gone")')
        s = _state(page)
        assert s['gone'] == 'The hour-by-hour forecast isn’t available right now.', why
        assert s['lede'] == 'Rain, about 0.60 in, with gusts to 38 mph.'
        assert not s['strip'] and not errors
    finally:
        ctx.close()


def test_a_day_past_the_hourly_horizon_says_so(browser):  # noqa: F811
    feed = Feed()
    feed.doc['days'][-1] = {'date': feed.doc['days'][-1]['date'], 'hourly': False}
    ctx, page, errors = _open(browser, feed)
    try:
        _tap_day(page, _date(feed, len(feed.rows) - 1))
        _until(page, 'dd.open && !!document.querySelector(".dd-gone")')
        assert _state(page)['gone'].startswith('No hour-by-hour forecast for ')
    finally:
        ctx.close()


@pytest.mark.parametrize('query, viewport', [('?theme=night&tabs=1', (1024, 600)), ('?theme=paper', (800, 480)),
                                             ('?theme=paper&tabs=1', (800, 480))])
def test_the_plate_sits_above_the_band_wherever_the_band_is(browser, query, viewport):  # noqa: F811
    feed = Feed()
    feed.alerts = [{'event': 'Wind Advisory', 'tone': 'brass', 'level': 'advisory', 'priority': 2}]
    ctx, page, errors = _open(browser, feed, query, viewport)
    try:
        _tap_day(page, _date(feed, 2))
        _until(page, 'dd.open && !!document.querySelector("#dd-strip svg")')
        box = page.evaluate('''(() => { const d = document.getElementById("dd").getBoundingClientRect(),
          b = document.getElementById("outlook").getBoundingClientRect(),
          s = document.querySelector("#dd-strip svg").getBoundingClientRect(),
          body = document.getElementById("dd-body").getBoundingClientRect();
          return { dBottom: d.bottom, bTop: b.top, sBottom: s.bottom, bodyBottom: body.bottom, right: d.right, vw: innerWidth }; })()''')
        assert box['dBottom'] < box['bTop']                          # never over the band
        assert box['sBottom'] <= box['bodyBottom'] + 0.5             # the strip fits its plate
        assert box['right'] <= box['vw']
        assert not errors
    finally:
        ctx.close()


def test_today_shows_the_record_with_the_main_screens_own_figures(browser):  # noqa: F811
    """ Rain so far, peak gust and the high and low so far are the main
    screen's live wx.json values; the record's peak time shows only while it
    is that same gust; a refreshed record redraws without restarting the 20 s. """
    feed = Feed(tz=_afternoon())
    TZ = feed.tz
    now = time.time()
    local = datetime.fromtimestamp(now, TZ)
    midnight = int(TZ.localize(datetime(local.year, local.month, local.day)).timestamp())
    rows = wk.station_rows(local.date(), TZ, now)
    history = {'rows': rows, 'nc_rain': False, 'stamp': [len(rows), rows[-1][0]]}
    feed.doc = dd.build(feed.rows, dd.parse(feed.om, TZ), TZ, '12 hr', UNITS, now, feed.fetched, history)
    feed.doc['rev'] = feed.rev
    shown = wk.so_far(rows, midnight, now, TZ)
    extra = {'rainToday': shown['rainToday'], 'windMax': shown['windMax'], 'obsHigh': shown['obsHigh'],
             'obsHighTime': '2:01 PM', 'obsLow': shown['obsLow'], 'obsLowTime': '4:01 AM'}
    base_payload = feed.payload
    feed.payload = lambda: json.dumps(dict(json.loads(base_payload()), **extra))
    ctx, page, errors = _open(browser, feed)
    try:
        _tap_day(page, feed.today)
        _until(page, 'dd.open && !!document.querySelector("#dd-strip svg")')
        figs = page.evaluate('[...document.querySelectorAll(".dd-fig")].map(f => f.textContent)')
        notes = page.evaluate('[...document.querySelectorAll(".dd-note")].map(n => n.textContent)')
        assert figs[0].startswith(f'{shown["rainToday"]:.2f}') and 'so far' in figs[0]
        assert figs[1].startswith(str(shown['windMax'])) and figs[1].endswith('mph gusts so far')
        assert notes[1].startswith('at 7:31')                       # the record's peak is the main screen's
        assert notes[2] == f'so far {round(shown["obsLow"])}° at 4:01 AM to {round(shown["obsHigh"])}° at 2:01 PM'
        assert page.evaluate('!!document.querySelector(\'#dd-strip text.dd-legend\')') or local.hour < 1

        t0 = page.evaluate('dd.t0')
        extra['windMax'] = shown['windMax'] + 2                     # a newer, stronger gust on the main screen
        _until(page, '[...document.querySelectorAll(".dd-note")][1].textContent.startsWith("the day")')
        assert page.evaluate('dd.t0') == t0                         # redrawn, not restarted

        feed.rev = feed.rev + '-b'                                  # the engine re-read the record
        feed.doc = dict(feed.doc, rev=feed.rev)
        _until(page, f'dd.doc && dd.doc.rev === "{feed.rev}"')
        assert page.evaluate('dd.t0') == t0 and page.evaluate('dd.open')
        assert not errors
    finally:
        ctx.close()


def test_the_days_alerts_and_what_counts_as_a_new_one(browser):  # noqa: F811
    """ The plate lists the alerts whose window touches its day. An Update of
    an alert already seen (it references the message it supersedes), or an
    alert crossing its onset, redraws in place without restarting the 20 s; a
    new alert, sharing no message with any seen, takes the screen back. """
    feed = Feed()
    mon = _date(feed, 2)
    day0 = int(TZ.localize(datetime.strptime(mon, '%Y-%m-%d')).timestamp())

    def span(refs, when, event='Wind Advisory', days=(mon,), start=day0 + 10 * 3600):
        return {'event': event, 'tone': 'water', 'level': 'advisory', 'priority': 2, 'start': start,
                'end': start + 8 * 3600, 'startKnown': True, 'days': list(days), 'refs': list(refs), 'whenText': when}

    feed.spans = [span(['m1'], 'Mon 10 AM to 6 PM')]
    feed.alerts = [{'event': 'Wind Advisory', 'tone': 'water', 'level': 'advisory', 'priority': 2}]
    ctx, page, errors = _open(browser, feed)
    chips = 'document.querySelectorAll(".dd-al").length'
    try:
        _tap_day(page, _date(feed, 3))                               # Tuesday: the advisory is Monday's
        _until(page, 'dd.open')
        assert page.evaluate(chips) == 0
        _tap_day(page, mon)
        _until(page, 'dd.open && !!document.querySelector("#dd-strip svg")')
        assert page.evaluate(chips) == 1
        assert page.evaluate('document.querySelector(".dd-al").textContent') == 'Wind AdvisoryMon 10 AM to 6 PM'
        assert page.evaluate('document.querySelectorAll("#dd-strip .dd-rail").length') == 1
        t0 = page.evaluate('dd.t0')

        feed.spans = [span(['m2', 'm1'], 'Mon 11 AM to 7 PM', start=day0 + 11 * 3600)]   # an Update
        _until(page, '[...document.querySelectorAll(".dd-al span")].pop().textContent === "Mon 11 AM to 7 PM"')
        feed.spans = [span(['m2', 'm1'], 'until Mon 7 PM', start=day0 + 11 * 3600)]      # crossing its onset
        _until(page, '[...document.querySelectorAll(".dd-al span")].pop().textContent === "until Mon 7 PM"')
        assert page.evaluate('dd.open') and page.evaluate('dd.t0') == t0

        feed.spans = feed.spans + [span(['m9'], 'Tue 4 AM to 4 PM', event='High Wind Warning', days=(_date(feed, 3),))]
        _until(page, '!dd.open')                                     # a new alert, even for another day
        assert not errors
    finally:
        ctx.close()


WATCH = '''(() => {
  window.__writes = []; window.__loading = 0;
  const note = (what) => {
    const strip = document.querySelector(".dd-strip");
    if (strip && !strip.querySelector("svg")) window.__loading++;      // a strip with nothing drawn in it
    window.__writes.push([what, performance.now()]);
  };
  new MutationObserver(() => note("body")).observe(document.getElementById("dd-body"), { childList: true });
  new MutationObserver(() => note("cond")).observe(document.getElementById("dd-cond"), { childList: true });
})()'''


def _revise(feed, tag, doc=None):
    feed.forecast_body = None
    feed.doc = json.loads(json.dumps(doc if doc is not None else feed.doc))
    feed.rev = f'{feed.fetched}-2026112914-{tag}'
    feed.doc['rev'] = feed.rev


def test_revisions_that_do_not_change_the_open_day_never_redraw_it(browser):  # noqa: F811
    """ Live on the Pi 4 the revision changed every minute or two (and flipped
    back), and each change rebuilt the plate twice, the first time as an empty
    loading strip: the owner's flash. A revision only redraws the day it
    changes, once, and never through a loading frame. """
    feed = Feed()
    feed.forecast_delay = 0.3                                    # a loading window wide enough to be caught
    first = json.loads(json.dumps(feed.doc))
    ctx, page, errors = _open(browser, feed)
    try:
        wed = _date(feed, 4)
        _tap_day(page, wed)
        _until(page, 'dd.open && !!document.querySelector("#dd-strip svg")')
        page.evaluate(WATCH)
        t0 = page.evaluate('dd.t0')
        for tag in ('d0b6fd86', 'f4936125', 'd0b6fd86', '90b66314'):   # including the flip back
            _revise(feed, tag, first)
            _until(page, f'dd.doc && dd.doc.rev === "{feed.rev}"')
            page.evaluate('dd.t0 = performance.now()')               # hold the plate open across the run
        assert page.evaluate('window.__writes') == [] and page.evaluate('window.__loading') == 0

        changed = json.loads(json.dumps(first))
        day = next(d for d in changed['days'] if d['date'] == wed)
        day['lede'] = 'Showers return in the evening.'
        _revise(feed, 'c4a9e001', changed)
        _until(page, 'document.querySelector(".dd-lede").textContent === "Showers return in the evening."')
        page.wait_for_timeout(2500)                                 # another poll: no second draw
        writes = page.evaluate('window.__writes')
        assert [w[0] for w in writes].count('body') == 1, writes
        assert page.evaluate('window.__loading') == 0
        assert page.evaluate('dd.open') and not errors
    finally:
        ctx.close()


def test_todays_plate_follows_its_record_without_a_loading_frame(browser):  # noqa: F811
    feed = Feed()
    feed.forecast_delay = 0.3
    now = time.time()
    local = datetime.fromtimestamp(now, TZ)
    rows = wk.station_rows(local.date(), TZ, now - 600)

    def doc_with(record_rows):
        hist = {'rows': record_rows, 'nc_rain': False, 'stamp': [len(record_rows), record_rows[-1][0]]}
        d = dd.build(feed.rows, dd.parse(feed.om, TZ), TZ, '12 hr', UNITS, now, feed.fetched, hist)
        return d

    _revise(feed, 'aaaa0001', doc_with(rows))
    ctx, page, errors = _open(browser, feed)
    try:
        _tap_day(page, feed.today)
        _until(page, 'dd.open && !!document.querySelector("#dd-strip svg")')
        page.evaluate(WATCH)
        t0 = page.evaluate('dd.t0')
        _revise(feed, 'aaaa0002', doc_with(rows))                    # same record, new revision
        _until(page, f'dd.doc && dd.doc.rev === "{feed.rev}"')
        assert page.evaluate('window.__writes') == []
        newer = wk.station_rows(local.date(), TZ, now)              # the record refreshed
        _revise(feed, 'aaaa0003', doc_with(newer))
        _until(page, f'dd.doc && dd.doc.rev === "{feed.rev}" && window.__writes.length > 0')
        page.wait_for_timeout(500)
        assert [w[0] for w in page.evaluate('window.__writes')].count('body') == 1
        assert page.evaluate('window.__loading') == 0
        assert page.evaluate('dd.t0') == t0                          # redrawn, never restarted
        assert not errors
    finally:
        ctx.close()


def _hours_of(feed, d):
    """ The hourly indices of day d's intervals (stamps ending 01:00..24:00),
    by epoch: 23 or 25 of them on a DST day, so the count is never assumed. """
    h = feed.om['hourly']
    start, end = dd.day_bounds(feed.rows[d]['date'], feed.tz)
    off = feed.om.get('utc_offset_seconds')
    return [k for k, t in enumerate(h['time']) if start < dd._epoch(t, off, feed.tz) <= end]


def _split_ready(feed):
    h = feed.om['hourly']
    n = len(h['precipitation'])
    h.setdefault('rain', list(h['precipitation']))
    h.setdefault('showers', [0.0] * n)
    h.setdefault('snowfall', [0.0] * n)
    return h


def _rebuild(feed):
    feed.rows = wk.band_rows(feed.om, feed.today, (36, 48), tz=feed.tz)
    feed.doc = dd.build(feed.rows, dd.parse(feed.om, feed.tz), feed.tz, '12 hr', UNITS, time.time(), feed.fetched)
    feed.doc['rev'] = feed.rev


def _wintry(feed, d, liquid, depth_per_hour=None):
    """ Day d of the feed (0 = today) becomes 0.06 in an hour of code-73
    precipitation, `liquid` of it rain, with Open-Meteo's rain/showers/
    snowfall split; the rows and the file are rebuilt from it. Returns the
    number of hours changed. """
    h = _split_ready(feed)
    ks = _hours_of(feed, d)
    for k in ks:
        h['weather_code'][k], h['precipitation'][k], h['rain'][k] = 73, 0.06, liquid
        h['snowfall'][k] = depth_per_hour if depth_per_hour is not None else round((0.06 - liquid) * 9, 3)
    _rebuild(feed)
    return len(ks)


@pytest.mark.parametrize('liquid, key, unit, lane', [
    (0.0, 'Snow', 'in snowfall', 'SNOW'),            # all snow: the figure is its depth, never its water
    (0.03, 'Rain & snow', 'in of water', 'MIX'),     # half and half: the water, with the snow beside it
])
def test_a_wintry_day_names_its_figure_and_draws_snow_pale(browser, liquid, key, unit, lane):  # noqa: F811
    feed = Feed()
    n = _wintry(feed, 2, liquid)
    ctx, page, errors = _open(browser, feed)
    try:
        _tap_day(page, _date(feed, 2))
        _until(page, 'document.querySelector("#dd-strip svg") !== null')
        got = page.evaluate('''(() => ({
          key: document.querySelector(".dd-facts .dd-k").textContent,
          unit: document.querySelector(".dd-facts .dd-fig .u").textContent,
          lanes: [...document.querySelectorAll("#dd-strip .dd-lane")].map(t => t.textContent),
          hollow: document.querySelectorAll("#dd-strip .dd-snow").length,
          tex: document.querySelectorAll("#dd-strip .dd-snowtex").length,
          solid: document.querySelectorAll("#dd-strip .dd-bar:not(.dd-snow)").length
        }))()''')
        assert got['key'] == key and got['unit'] == unit and lane in got['lanes']
        assert got['hollow'] == n and got['tex'] == n                 # every snowy hour pale and hatched
        assert got['solid'] == (0 if liquid == 0 else n)              # the rain beneath it solid
        assert errors == []
    finally:
        ctx.close()



def test_freezing_rain_draws_plum_and_its_amount_is_named(browser):  # noqa: F811
    feed = Feed()
    h = _split_ready(feed)
    for k in _hours_of(feed, 2)[10:16]:                              # six hours of freezing rain, 0.30 in
        h['weather_code'][k], h['precipitation'][k], h['rain'][k] = 66, 0.05, 0.05
    _rebuild(feed)
    ctx, page, errors = _open(browser, feed)
    try:
        _tap_day(page, _date(feed, 2))
        _until(page, 'document.querySelector("#dd-strip svg") !== null')
        got = page.evaluate('''(date) => ({
          ice: document.querySelectorAll("#dd-strip .dd-ice").length,
          note: document.querySelector(".dd-facts .dd-note").textContent,
          word: document.querySelector(".dd-head").textContent,
          glyph: !!document.querySelector('#ol-row .od[data-date="' + date + '"] .ol-glyph.ice')
        })''', feed.rows[2]['date'])
        assert got['ice'] == 6 and got['note'].startswith('0.30 in freezing rain')
        assert 'Freezing rain' in got['word'] and got['glyph']
        assert errors == []
    finally:
        ctx.close()



# ---------------------------------------------------------------- 2026-12-16 review (Astra, verified by Opus)
def _fact(page):
    return page.evaluate('''(() => ({
      key: document.querySelector(".dd-facts .dd-k").textContent,
      value: document.querySelector(".dd-facts .dd-fig b").textContent,
      unit: document.querySelector(".dd-facts .dd-fig .u").textContent,
      note: document.querySelector(".dd-facts .dd-note").textContent,
      head: document.getElementById("dd-day").textContent
    }))()''')


def test_a_snow_day_without_its_depth_shows_water_never_rain(browser):  # noqa: F811
    feed = Feed()
    n = _wintry(feed, 2, 0.0)
    feed.om['hourly']['snowfall'][_hours_of(feed, 2)[5]] = None
    _rebuild(feed)
    ctx, page, errors = _open(browser, feed)
    try:
        _tap_day(page, _date(feed, 2))
        _until(page, 'document.querySelector("#dd-strip svg") !== null')
        got = _fact(page)
        assert got['key'] == 'Snow' and got['unit'] == 'in of water'
        assert got['value'] == f'{0.06 * n:.2f}'
        assert errors == []
    finally:
        ctx.close()


def test_a_mixed_day_with_ice_states_rain_ice_and_snow(browser):  # noqa: F811
    feed = Feed()
    h = _split_ready(feed)
    ks = _hours_of(feed, 2)
    for k in ks:                                                      # a dry day to start from
        h['weather_code'][k], h['precipitation'][k], h['rain'][k], h['snowfall'][k] = 3, 0.0, 0.0, 0.0
    for k in ks[2:8]:
        h['weather_code'][k], h['precipitation'][k], h['rain'][k], h['snowfall'][k] = 73, 0.05, 0.0, 0.4
    for k in ks[8:12]:
        h['weather_code'][k], h['precipitation'][k], h['rain'][k] = 61, 0.04, 0.04
    for k in ks[12:16]:
        h['weather_code'][k], h['precipitation'][k], h['rain'][k] = 66, 0.03, 0.03
    _rebuild(feed)
    ctx, page, errors = _open(browser, feed)
    try:
        _tap_day(page, _date(feed, 2))
        _until(page, 'document.querySelector("#dd-strip svg") !== null')
        got = _fact(page)
        assert got['key'] == 'Rain & snow'
        assert got['note'] == '0.16 in as rain · 0.12 in freezing rain · up to 2 in of snow'
        assert errors == []
    finally:
        ctx.close()


@pytest.mark.parametrize('theme', ['paper', 'night'])
def test_todays_faded_ice_keeps_a_full_strength_edge(browser, theme):  # noqa: F811
    feed = Feed()
    ctx, page, errors = _open(browser, feed, query=f'?theme={theme}')
    try:
        got = page.evaluate('''(() => {
          const ns = "http://www.w3.org/2000/svg", svg = document.createElementNS(ns, "svg");
          const ice = document.createElementNS(ns, "rect"), rain = document.createElementNS(ns, "rect");
          ice.setAttribute("class", "dd-bar dd-ice fc"); rain.setAttribute("class", "dd-bar fc");
          svg.append(ice, rain); document.body.append(svg);
          const i = getComputedStyle(ice), r = getComputedStyle(rain);
          const token = getComputedStyle(document.documentElement).getPropertyValue("--ice").trim();
          return { op: i.opacity, fillOp: i.fillOpacity, stroke: i.stroke, strokeW: i.strokeWidth,
                   rainOp: r.opacity, token };
        })()''')
        assert got['op'] == '1' and got['fillOp'] == '0.45' and got['rainOp'] == '0.45'
        assert got['strokeW'] == '1.5px' and got['stroke'] not in ('none', '')
        assert errors == []
    finally:
        ctx.close()


def test_a_malformed_day_falls_back_instead_of_leaving_the_last_one_up(browser):  # noqa: F811
    feed = Feed()
    _wintry(feed, 2, 0.0)
    del feed.doc['days'][3]['facts']['wind']                          # Monday's file is malformed
    ctx, page, errors = _open(browser, feed)
    try:
        _tap_day(page, _date(feed, 2))
        _until(page, 'document.querySelector("#dd-strip svg") !== null')
        assert _fact(page)['key'] == 'Snow'
        _tap_day(page, _date(feed, 3))
        _until(page, 'dd.date === %r' % _date(feed, 3))
        got = _fact(page)
        assert got['key'] != 'Snow'                                    # Sunday's snowfall is gone
        assert got['head'] == datetime.strptime(_date(feed, 3), '%Y-%m-%d').strftime('%A')  # the new day's heading
        assert page.evaluate('document.querySelector("#dd-strip svg")') is None
        assert errors == []
    finally:
        ctx.close()


# ---------------------------------------------------------------- 2026-12-16 re-review
def test_a_snow_day_without_hourly_detail_is_not_labelled_rain(browser):  # noqa: F811
    feed = Feed()
    _wintry(feed, 2, 0.0)
    feed.doc['days'][2] = {'date': _date(feed, 2), 'hourly': False}   # the band row alone
    ctx, page, errors = _open(browser, feed)
    try:
        _tap_day(page, _date(feed, 2))
        _until(page, 'dd.date === %r && !!document.querySelector(".dd-facts")' % _date(feed, 2))
        got = _fact(page)
        assert feed.rows[2]['phase'] == 'snow'
        assert got['key'] == 'Snow' and got['unit'] == 'in of water'
        lede = page.evaluate('document.querySelector(".dd-lede").textContent')
        assert lede.startswith('Snow, about') and 'of water' in lede
        assert errors == []
    finally:
        ctx.close()


@pytest.mark.parametrize('break_it', ['intv_null', 'wind_partial'])
def test_malformed_hourly_data_falls_back_to_the_daily_figures(browser, break_it):  # noqa: F811
    feed = Feed()
    day = feed.doc['days'][2]
    if break_it == 'intv_null':
        day['intv'] = [None] + day['intv'][1:]
    else:
        day['facts']['wind'] = {'value': 12}                        # no unit, no note
    ctx, page, errors = _open(browser, feed)
    try:
        _tap_day(page, _date(feed, 2))
        _until(page, 'dd.date === %r && !!document.querySelector(".dd-facts")' % _date(feed, 2))
        text = page.evaluate('document.getElementById("dd-body").textContent')
        assert 'undefined' not in text
        assert page.evaluate('document.querySelector("#dd-strip svg")') is None
        assert errors == []
    finally:
        ctx.close()


@pytest.mark.parametrize('break_it', ['intv_empty', 'intv_null_amount', 'inst_short'])
def test_incomplete_hourly_series_fall_back_to_the_daily_figures(browser, break_it):  # noqa: F811
    feed = Feed()
    day = feed.doc['days'][2]
    if break_it == 'intv_empty':
        day['intv'] = []
    elif break_it == 'intv_null_amount':
        day['intv'][5][1] = None
    else:
        day['inst'] = day['inst'][:-3]
    ctx, page, errors = _open(browser, feed)
    try:
        _tap_day(page, _date(feed, 2))
        _until(page, 'dd.date === %r && !!document.querySelector(".dd-gone")' % _date(feed, 2))
        assert page.evaluate('document.querySelector("#dd-strip svg")') is None
        gone = page.evaluate('document.querySelector(".dd-gone .big").textContent')
        assert 'No hour-by-hour forecast for' in gone
        assert errors == []
    finally:
        ctx.close()


def test_a_mixed_day_without_hourly_detail_keeps_its_weekday(browser):  # noqa: F811
    feed = Feed()
    _wintry(feed, 2, 0.03)                                            # half snow: a mix
    feed.doc['days'][2] = {'date': _date(feed, 2), 'hourly': False}
    ctx, page, errors = _open(browser, feed)
    try:
        _tap_day(page, _date(feed, 2))
        _until(page, 'dd.date === %r && !!document.querySelector(".dd-gone")' % _date(feed, 2))
        weekday = datetime.strptime(_date(feed, 2), '%Y-%m-%d').strftime('%A')
        assert page.evaluate('document.querySelector(".dd-gone .big").textContent') == \
            f'No hour-by-hour forecast for {weekday} yet.'
        assert _fact(page)['key'] == 'Rain & snow'
        assert errors == []
    finally:
        ctx.close()


@pytest.mark.parametrize('break_it', ['epochs_collapsed', 'negative_amount'])
def test_hourly_series_must_be_the_days_own_hours(browser, break_it):  # noqa: F811
    feed = Feed()
    day = feed.doc['days'][2]
    if break_it == 'epochs_collapsed':
        for r in day['intv']:
            r[0] = day['start']
    else:
        day['intv'][7][1] = -0.05
    ctx, page, errors = _open(browser, feed)
    try:
        _tap_day(page, _date(feed, 2))
        _until(page, 'dd.date === %r && !!document.querySelector(".dd-gone")' % _date(feed, 2))
        assert page.evaluate('document.querySelector("#dd-strip svg")') is None
        assert errors == []
    finally:
        ctx.close()


def test_the_band_redraws_when_only_the_forecast_unit_changes(browser):  # noqa: F811
    feed = Feed()
    ctx, page, errors = _open(browser, feed)
    try:
        got = page.evaluate('''(() => {
          const d = Object.assign({}, lastData, { fcRainUnit: "in" });
          d.fcDaily = d.fcDaily.map(r => Object.assign({}, r, { qpf: 0.6, pp: 80 }));
          renderOutlook(d);
          const a = document.querySelector("#ol-row .qpf").textContent;
          renderOutlook(Object.assign({}, d, { fcRainUnit: "mm" }));
          return [a, document.querySelector("#ol-row .qpf").textContent];
        })()''')
        assert got[0].endswith('"') and got[1].endswith('mm')
        assert errors == []
    finally:
        ctx.close()
