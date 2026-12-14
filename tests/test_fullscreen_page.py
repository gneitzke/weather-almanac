""" The full screen button (?fullscreen=1) for a browser tab or a Home Assistant
iframe. The kiosk URL never sets it, so the panel's own layout is untouched;
an iframe shows it only when the frame grants allow="fullscreen", because the
page asks the browser whether the Fullscreen API is enabled for it. """
import json
from pathlib import Path

from tests.test_radar_warnings_ux_page import BOOT, PAGE, browser  # noqa: F401

WX = json.dumps(json.loads(Path('tests/fixtures/radar_engine_contract_payload.json').read_text())['wx.json'])
HOST = 'http://ha.test/'                     # stands in for Home Assistant's origin


def _open(browser, url, frame_allow=None):  # noqa: F811
    """ The console at `url` (BOOT + query), or inside an iframe on another
    origin when frame_allow is given ('' = no permission). Returns (ctx,
    page, frame) where frame is the console's own frame. """
    html = PAGE.read_text()
    ctx = browser.new_context(viewport=dict(width=1024, height=600))
    page = ctx.new_page()

    def route(r):
        u = r.request.url
        if u.split('?')[0] == BOOT:
            return r.fulfill(status=200, content_type='text/html', body=html)
        if u == HOST:
            allow = f' allow="{frame_allow}"' if frame_allow else ''
            return r.fulfill(status=200, content_type='text/html',
                             body=f'<iframe src="{url}"{allow} style="width:100%;height:560px;border:0"></iframe>')
        if '/wx.json' in u:
            return r.fulfill(status=200, content_type='application/json', body=WX)
        return r.fulfill(status=503, body='')

    page.route('**/*', route)
    if frame_allow is None:
        page.goto(url)
        frame = page.main_frame
    else:
        page.goto(HOST)
        page.wait_for_function('document.querySelector("iframe").contentDocument !== undefined')
        frame = next(f for f in page.frames if f.url.startswith(BOOT))
    frame.wait_for_load_state('load')
    frame.wait_for_function('document.getElementById("fsbtn") !== null')
    return ctx, page, frame


def _hidden(frame):
    return frame.evaluate('(() => { const b = document.getElementById("fsbtn");'
                          ' return b.hidden && b.offsetWidth === 0; })()')


def test_the_kiosk_url_never_shows_it(browser):  # noqa: F811
    ctx, page, frame = _open(browser, BOOT + '?theme=night&tabs=1')
    try:
        assert _hidden(frame)                     # hidden and taking no room in the tab bar
    finally:
        ctx.close()


def test_a_browser_tab_goes_full_screen_and_back(browser):  # noqa: F811
    ctx, page, frame = _open(browser, BOOT + '?theme=night&tabs=1&fullscreen=1')
    try:
        btn = frame.locator('#fsbtn')
        assert btn.is_visible() and btn.inner_text().lower() == 'full screen'
        btn.click()
        frame.wait_for_function('document.fullscreenElement === document.documentElement')
        frame.wait_for_function('document.getElementById("fsbtn").getAttribute("aria-pressed") === "true"')
        assert btn.inner_text().lower() == 'exit full screen'
        btn.click()
        frame.wait_for_function('document.fullscreenElement === null')
        assert btn.get_attribute('aria-pressed') == 'false'
    finally:
        ctx.close()


def test_a_frame_with_the_fullscreen_permission_shows_it_and_one_without_does_not(browser):  # noqa: F811
    url = BOOT + '?theme=night&tabs=1&fullscreen=1'
    ctx, page, frame = _open(browser, url, frame_allow='fullscreen')
    try:
        assert frame.locator('#fsbtn').is_visible()
        frame.locator('#fsbtn').click()
        frame.wait_for_function('document.fullscreenElement === document.documentElement')
    finally:
        ctx.close()
    ctx, page, frame = _open(browser, url, frame_allow='')
    try:
        assert _hidden(frame)                     # a button that cannot work is not offered
    finally:
        ctx.close()
