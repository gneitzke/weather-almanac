""" Alerts on the day-detail plate: each NWS alert with the window it covers
(AlmanacEmitter._alert_spans -> wx.json alertSpans), placed on the
station-local days it touches.

The times are read as the NWS CAP v1.2 guide defines them: onset is the
hazard's expected start; ends (eventEndingTime) its expected end, absent for
alerts "in effect until further notice"; effective is the message time, the
same as sent; expires is when the MESSAGE goes stale, never the hazard's end.
The main strip's own list (_process_alerts) is left exactly as it was.
"""
import json
import time
from datetime import datetime, timedelta

import pytest
import pytz

from lib import almanac_emit as ae

TZ = pytz.timezone('America/Los_Angeles')
E = ae.AlmanacEmitter
NOW = int(TZ.localize(datetime(2026, 11, 28, 14, 30)).timestamp())      # Saturday afternoon


def _iso(y, m, d, h, mi=0, tz=TZ):
    return tz.localize(datetime(y, m, d, h, mi)).isoformat()


def _alert(n=1, event='Wind Advisory', onset=None, ends=None, expires=None, **kw):
    p = {'id': f'urn:oid:test.{n}', 'event': event, 'messageType': 'Alert', 'status': 'Actual',
         'urgency': 'Expected', 'sent': _iso(2026, 11, 28, 9), 'effective': _iso(2026, 11, 28, 9),
         'onset': onset, 'ends': ends, 'expires': expires or _iso(2026, 11, 29, 4), 'references': []}
    p.update(kw)
    return p


def _spans(feats, now=NOW, style='12 hr', tz=TZ):
    return E._alert_spans(feats, now, tz, style)


# ---------------------------------------------------------------- which days
def test_a_window_lands_on_the_days_it_covers():
    s = _spans([_alert(onset=_iso(2026, 11, 30, 10), ends=_iso(2026, 11, 30, 18))])[0]
    assert s['days'] == ['2026-11-30'] and s['whenText'] == 'Mon 10 AM to 6 PM'
    assert (s['start'], s['end'], s['startKnown']) == (
        int(TZ.localize(datetime(2026, 11, 30, 10)).timestamp()), int(TZ.localize(datetime(2026, 11, 30, 18)).timestamp()), True)


def test_ending_exactly_at_midnight_does_not_touch_the_next_day():
    s = _spans([_alert(onset=_iso(2026, 11, 30, 18), ends=_iso(2026, 12, 1, 0))])[0]
    assert s['days'] == ['2026-11-30']
    assert s['whenText'] == 'Mon 6\u00a0PM to midnight'
    two = _spans([_alert(onset=_iso(2026, 11, 29, 18), ends=_iso(2026, 12, 1, 0))])[0]
    assert two['days'] == ['2026-11-29', '2026-11-30'] and two['whenText'] == 'Sun 6\u00a0PM to Mon midnight'


def test_starting_at_2330_is_on_that_day_and_the_next():
    s = _spans([_alert(onset=_iso(2026, 11, 29, 23, 30), ends=_iso(2026, 11, 30, 6))])[0]
    assert s['days'] == ['2026-11-29', '2026-11-30']
    assert s['whenText'] == 'Sun 11:30 PM to Mon 6 AM'


def test_a_multi_day_alert_is_on_every_day():
    s = _spans([_alert(event='High Wind Watch', onset=_iso(2026, 11, 29, 14), ends=_iso(2026, 12, 2, 6))])[0]
    assert s['days'] == ['2026-11-29', '2026-11-30', '2026-12-01', '2026-12-02']


def test_already_in_effect_counts_today_from_now_and_says_until():
    s = _spans([_alert(onset=_iso(2026, 11, 27, 20), ends=_iso(2026, 11, 29, 9))])[0]
    assert s['days'] == ['2026-11-28', '2026-11-29']                   # never a day already gone
    assert s['whenText'] == 'until Sun 9 AM'


def test_no_onset_claims_no_start():
    """ Onset is left out only when urgency is Past; if it is missing anyway,
    the message time stands in for placing it and the words claim no start. """
    s = _spans([_alert(onset=None, ends=_iso(2026, 11, 28, 20))])[0]
    assert s['startKnown'] is False and s['start'] == int(TZ.localize(datetime(2026, 11, 28, 9)).timestamp())
    assert s['whenText'] == 'until Sat 8 PM'


def test_no_end_reads_open_ended_and_runs_through_the_days_shown():
    s = _spans([_alert(event='Flood Watch', onset=_iso(2026, 11, 30, 4), ends=None, expires=_iso(2026, 11, 28, 22))])[0]
    assert s['end'] is None and s['whenText'] == 'from Mon 4 AM until further notice'
    assert s['days'][0] == '2026-11-30' and s['days'][-1] == '2026-12-05'     # the band's last day
    began = _spans([_alert(onset=_iso(2026, 11, 28, 4), ends=None)])[0]
    assert began['whenText'] == 'until further notice'


def test_expires_is_not_the_end():
    """ The strip reads `ends or expires`; the plate never does. """
    s = _spans([_alert(onset=_iso(2026, 11, 30, 10), ends=None, expires=_iso(2026, 11, 28, 22))])[0]
    assert s['end'] is None


def test_a_future_onset_is_listed():
    s = _spans([_alert(onset=_iso(2026, 12, 3, 4), ends=_iso(2026, 12, 3, 16), urgency='Future')])
    assert s and s[0]['days'] == ['2026-12-03']


# ---------------------------------------------------------------- what is dropped
@pytest.mark.parametrize('kw', [
    dict(ends=_iso(2026, 11, 28, 14)),                                  # over
    dict(ends=_iso(2026, 11, 29, 6), expires=_iso(2026, 11, 28, 13)),   # stale message
    dict(ends=_iso(2026, 11, 29, 6), messageType='Cancel'),             # sent in error
    dict(ends=_iso(2026, 11, 29, 6), urgency='Past'),                   # ended for this area
    dict(ends=_iso(2026, 11, 29, 6), status='Test'),
    dict(onset=_iso(2026, 11, 29, 6), ends=_iso(2026, 11, 29, 5)),      # ends before it starts
])
def test_dropped(kw):
    base = dict(onset=_iso(2026, 11, 28, 12))
    base.update(kw)
    assert _spans([_alert(**base)]) == []


def test_junk_never_raises():
    assert _spans([None, {}, {'event': 'X', 'onset': 'soon'}, 'nonsense']) == []
    assert _spans([_alert(onset=_iso(2026, 11, 30, 1), ends=_iso(2026, 11, 30, 2))], tz=None) == []   # no station clock


# ---------------------------------------------------------------- same event twice
def test_the_same_event_on_two_days_stays_two_windows_and_the_strip_is_unchanged():
    feats = [_alert(1, onset=_iso(2026, 11, 29, 10), ends=_iso(2026, 11, 29, 18)),
             _alert(2, onset=_iso(2026, 12, 1, 8), ends=_iso(2026, 12, 1, 20))]
    spans = _spans(feats)
    assert [s['days'] for s in spans] == [['2026-11-29'], ['2026-12-01']]
    strip = E._process_alerts(E.__new__(E), feats, NOW, TZ)
    assert len(strip) == 1 and strip[0]['event'] == 'Wind Advisory'      # the strip still collapses, as before


def test_one_alert_over_several_zones_is_one_window_with_every_message():
    a = _alert(1, onset=_iso(2026, 11, 29, 10), ends=_iso(2026, 11, 29, 18))
    b = dict(a, id='urn:oid:test.9', areaDesc='Another zone')
    spans = _spans([a, b])
    assert len(spans) == 1 and set(spans[0]['refs']) == {'urn:oid:test.1', 'urn:oid:test.9'}


def test_an_update_carries_the_messages_it_supersedes():
    upd = _alert(5, onset=_iso(2026, 11, 29, 9), ends=_iso(2026, 11, 29, 20), messageType='Update',
                 references=[{'identifier': 'urn:oid:test.1', 'sent': '2026-11-28T09:00:00-08:00'}])
    assert _spans([upd])[0]['refs'] == ['urn:oid:test.5', 'urn:oid:test.1']


def test_most_severe_first_in_the_strips_tone_language():
    feats = [_alert(1, onset=_iso(2026, 11, 29, 10), ends=_iso(2026, 11, 29, 18)),
             _alert(2, event='High Wind Warning', onset=_iso(2026, 11, 29, 14), ends=_iso(2026, 11, 30, 6)),
             _alert(3, event='Air Quality Alert', onset=_iso(2026, 11, 29, 0), ends=_iso(2026, 11, 30, 0))]
    spans = _spans(feats)
    assert [(s['event'], s['level'], s['tone']) for s in spans] == [
        ('High Wind Warning', 'warning', 'accent'), ('Air Quality Alert', 'advisory', 'brass'),
        ('Wind Advisory', 'advisory', 'water')]
    for s in spans:                                                      # the strip's own classification
        level, name = E._alert_level(s['event'])
        assert (name, E._alert_tone(s['event'], level)) == (s['level'], s['tone'])


# ---------------------------------------------------------------- clocks
def test_24_hour_clock():
    s = _spans([_alert(onset=_iso(2026, 11, 30, 10), ends=_iso(2026, 11, 30, 18))], style='24 hr')[0]
    assert s['whenText'] == 'Mon 10:00 to 18:00'


def test_a_dst_day_uses_the_stations_own_clock():
    """ 1 Nov 2026, clocks fall back at 2 AM: an alert 1:30 AM PST to 4 AM. """
    now = int(TZ.localize(datetime(2026, 10, 31, 20)).timestamp())
    onset = TZ.localize(datetime(2026, 11, 1, 1, 30), is_dst=False).isoformat()
    s = _spans([_alert(onset=onset, ends=_iso(2026, 11, 1, 4), expires=_iso(2026, 11, 1, 3))], now=now)[0]
    assert s['days'] == ['2026-11-01'] and s['whenText'] == 'Sun 1:30 AM to 4 AM'
    assert s['end'] - s['start'] == int(2.5 * 3600)


def test_a_non_us_station_has_none():
    """ api.weather.gov answers 400/404 outside its coverage; _do_alerts then
    stores no features, so no spans. """
    assert _spans([]) == []


# ---------------------------------------------------------------- the payload
def test_the_payload_carries_spans_and_never_carries_them_forward(make_emitter):
    from tests.fixtures import obs_scenarios as scn
    feats = [_alert(onset=_iso(2026, 11, 30, 10), ends=_iso(2026, 11, 30, 18))]
    emitter = make_emitter(scn.all_none())
    emitter._alerts_result = ae._AlertsResult(feats, E._process_alerts(emitter, feats, time.time(), TZ), time.time())
    payload = emitter._build_payload()
    assert isinstance(payload['alertSpans'], list)
    assert 'alertSpans' in ae.CARRY_SKIP
    json.dumps(payload['alertSpans'], allow_nan=False)
