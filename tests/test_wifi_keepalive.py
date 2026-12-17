"""wifi-keepalive: a wifi link that is down is the failure the keepalive exists
for. 2026-12-08 the mesh rejected every association for ~90 s, NetworkManager
filed it as 'no-secrets' and stopped autoconnecting; the keepalive found no
default route, logged "nothing to probe" and exited every minute for 26 hours
until a power-cycle. These tests run the real script against stub ip, ping and
nmcli commands."""
import os
import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path('design/almanac/kiosk/wifi-keepalive.sh').resolve()
GATEWAY = '192.0.2.1'                      # TEST-NET-1: no real LAN address in a public repo

STUBS = {
    # The default route exists only while the "link" file does; "gw" overrides
    # the gateway, "route" replaces the whole line, "ipfail" fails the lookup.
    'ip': f'''#!/bin/bash
[ -e "$FAKE/ipfail" ] && exit 2
if [ -e "$FAKE/link" ]; then
  if [ -e "$FAKE/route" ]; then cat "$FAKE/route"
  else echo "default via $(cat "$FAKE/gw" 2>/dev/null || echo {GATEWAY}) dev wlan0 proto dhcp metric 600"; fi
fi
exit 0
''',
    # A ping answers only while the link is up and its target is not listed in
    # "silent" (an empty "silent" file silences every target). Targets are logged.
    'ping': '''#!/bin/bash
target="${@: -1}"
echo "$target" >> "$FAKE/ping.calls"
[ -e "$FAKE/link" ] || exit 1
if [ -e "$FAKE/silent" ]; then
  [ -s "$FAKE/silent" ] || exit 1
  grep -qxF "$target" "$FAKE/silent" && exit 1
fi
if [ -e "$FAKE/flaky" ]; then                  # the first probe of each run fails
  [ -e "$FAKE/flaky.used" ] || { touch "$FAKE/flaky.used"; exit 1; }
fi
exit 0
''',
    # nmcli records each action; "device connect" brings the link up unless the
    # mesh is refusing; "device show" reports NetworkManager's state.
    'nmcli': '''#!/bin/bash
if [[ " $* " == *" device show "* ]]; then
  [ -e "$FAKE/nmfail" ] && exit 8
  if [ -e "$FAKE/nmstate" ]; then cat "$FAKE/nmstate"
  elif [ -e "$FAKE/activating" ]; then echo "70 (connecting (getting IP configuration))"
  elif [ -e "$FAKE/link" ]; then echo "100 (connected)"
  else echo "30 (disconnected)"; fi
  exit 0
fi
echo "$*" >> "$FAKE/nmcli.calls"
if [[ " $* " == *" device connect "* ]]; then
  [ -e "$FAKE/refuse" ] && exit 4
  [ -e "$FAKE/stuck" ] && exit 4                   # stays activating
  rm -f "$FAKE/activating"
  touch "$FAKE/link"
fi
if [[ " $* " == *" device disconnect "* ]]; then
  [ -e "$FAKE/nodisconnect" ] && exit 10
  rm -f "$FAKE/link"
  [ -e "$FAKE/logfail_after_disconnect" ] && touch "$FAKE/logfail"
fi
exit 0
''',
    'logger': '''#!/bin/bash
[ -e "$FAKE/logfail" ] && exit 1
shift 2; [ "$1" = "--" ] && shift
echo "$*" >> "$FAKE/log"
''',
    'flock': '#!/bin/bash\n[ ! -e "$FAKE/locked" ]\n',   # macOS has no flock
    'sleep': '#!/bin/bash\nexit 0\n',
}


@pytest.fixture
def pi(tmp_path):
    bin_dir = tmp_path / 'bin'
    bin_dir.mkdir()
    for name, body in STUBS.items():
        (bin_dir / name).write_text(body)
        (bin_dir / name).chmod(0o755)
    for tool in ('awk', 'cat', 'head', 'tr', 'bash', 'touch', 'rm', 'grep'):
        if not (bin_dir / tool).exists():
            os.symlink(shutil.which(tool), bin_dir / tool)

    def run(**extra):
        env = {
            'PATH': str(bin_dir), 'FAKE': str(tmp_path), 'WIFI_RUN_DIR': str(tmp_path),
            'WIFI_IFACE': 'wlan0', 'WIFI_SKIP_IFACE_CHECK': '1',
            'WIFI_ANNOUNCE': '/nonexistent', 'WIFI_NUDGE_FILE': '/nonexistent',
            'WIFI_UPTIME_FILE': str(tmp_path / 'uptime'),
            **extra,
        }
        return subprocess.run([shutil.which('bash'), str(SCRIPT)], env=env,
                              capture_output=True, text=True, timeout=30)

    def lines(name):
        f = tmp_path / name
        return f.read_text().splitlines() if f.exists() else []

    run.fake, run.lines = tmp_path, lines
    return run


def test_a_healthy_link_needs_no_recovery(pi):
    (pi.fake / 'link').touch()
    assert pi().returncode == 0
    assert pi.lines('log')[-1].startswith(f'peer {GATEWAY} reachable on wlan0')
    assert pi.lines('nmcli.calls') == []


def test_a_down_link_counts_as_a_miss_and_is_reconnected_after_the_limit(pi):
    # Link down, as on 2026-12-08: no route, NetworkManager not retrying.
    for _ in range(2):
        assert pi().returncode == 0
    assert all('wlan0 not connected' in l for l in pi.lines('log'))
    assert not any('nothing to probe' in l for l in pi.lines('log'))
    assert pi.lines('nmcli.calls') == []                 # below the limit: no action yet

    assert pi().returncode == 0                          # third miss: connect
    calls = pi.lines('nmcli.calls')
    assert calls == ['--wait 45 device connect wlan0']   # nothing to disconnect on a dead link
    assert any(f'peer {GATEWAY} reachable after nmcli' in l for l in pi.lines('log'))
    assert (pi.fake / 'wifi-keepalive.fails').read_text().strip() == '0'


def test_a_down_link_is_retried_every_check_without_the_cooldown(pi):
    (pi.fake / 'refuse').touch()                         # the mesh keeps rejecting us
    for _ in range(5):
        pi()
    # Misses 3, 4 and 5 each try to connect; a cooldown would have allowed one.
    assert pi.lines('nmcli.calls').count('--wait 45 device connect wlan0') == 3
    assert (pi.fake / 'wifi-keepalive.fails').read_text().strip() == '5'

    (pi.fake / 'refuse').unlink()                        # the mesh is back
    assert pi().returncode == 0
    assert (pi.fake / 'wifi-keepalive.fails').read_text().strip() == '0'


def test_a_silent_peer_on_a_live_link_still_bounces_once_then_waits(pi):
    (pi.fake / 'link').touch()
    (pi.fake / 'silent').touch()
    (pi.fake / 'uptime').write_text('5000.0 0\n')
    for _ in range(4):
        pi()
    calls = pi.lines('nmcli.calls')
    assert calls[:2] == ['--wait 15 device disconnect wlan0', '--wait 45 device connect wlan0']
    assert len(calls) == 2                               # fourth miss is inside the cooldown
    assert any('recovery deferred' in l for l in pi.lines('log'))


PEER = '192.0.2.50'


def test_a_configured_peer_does_not_hide_a_down_link(pi):
    # WIFI_PEER is always set, link or no link: the down link must still get the
    # connect-only path, every check, with no cooldown and no disconnect.
    (pi.fake / 'refuse').touch()
    (pi.fake / 'uptime').write_text('5000.0 0\n')
    (pi.fake / 'wifi-keepalive.last-recovery').write_text('4900\n')   # inside a cooldown
    for _ in range(4):
        pi(WIFI_PEER=PEER)
    calls = pi.lines('nmcli.calls')
    assert calls == ['--wait 45 device connect wlan0'] * 2             # misses 3 and 4
    assert not any('deferred' in l for l in pi.lines('log'))
    assert 'next check connects again' in pi.lines('log')[-1]


def test_a_silent_configured_peer_bounces_then_names_the_cooldown(pi):
    (pi.fake / 'link').touch()
    (pi.fake / 'silent').write_text(PEER + '\n')                       # gateway answers, peer does not
    (pi.fake / 'uptime').write_text('5000.0 0\n')
    for _ in range(3):
        pi(WIFI_PEER=PEER)
    assert pi.lines('nmcli.calls')[:1] == ['--wait 15 device disconnect wlan0']
    assert any(f'gateway {GATEWAY} reachable' in l for l in pi.lines('log'))
    assert 'next bounce waits for the 900s cooldown' in pi.lines('log')[-1]
    assert set(pi.lines('ping.calls')) == {PEER, GATEWAY}


def test_a_new_gateway_that_answers_is_a_healthy_link(pi):
    # Two misses on the old gateway; then a new lease moves the route to a
    # gateway that answers. No bounce, misses reset.
    (pi.fake / 'link').touch()
    (pi.fake / 'silent').write_text(GATEWAY + '\n')
    pi(); pi()
    new_gw = '192.0.2.9'
    (pi.fake / 'gw').write_text(new_gw + '\n')
    # The peer was read before the route changed: simulate by changing it
    # between the read and the miss, via an ip stub that flips after its first call.
    (pi.fake / 'route').unlink(missing_ok=True)
    ip = pi.fake / 'bin' / 'ip'
    ip.write_text(f'''#!/bin/bash
n=$(cat "$FAKE/ipn" 2>/dev/null || echo 0); echo $((n + 1)) > "$FAKE/ipn"
if [ "$n" = 0 ]; then echo "default via {GATEWAY} dev wlan0"; else echo "default via {new_gw} dev wlan0"; fi
''')
    assert pi().returncode == 0
    assert pi.lines('nmcli.calls') == []
    assert (pi.fake / 'wifi-keepalive.fails').read_text().strip() == '0'
    assert f'gateway changed {GATEWAY} -> {new_gw}' in pi.lines('log')[-1]


def test_a_failed_route_lookup_on_a_connected_link_is_not_a_miss(pi):
    # NetworkManager says connected; ip itself failing is no evidence of a
    # dead link and must never bounce it.
    (pi.fake / 'link').touch()
    (pi.fake / 'ipfail').touch()
    for _ in range(6):
        assert pi().returncode == 0
    assert pi.lines('nmcli.calls') == []
    assert all('route lookup failed' in l for l in pi.lines('log'))
    assert not (pi.fake / 'wifi-keepalive.fails').exists()


def test_a_route_without_via_is_not_read_as_a_gateway(pi):
    (pi.fake / 'link').touch()
    (pi.fake / 'route').write_text('default dev wlan0 proto static metric 600\n')
    for _ in range(6):
        pi()
    assert 'wlan0' not in pi.lines('ping.calls')
    assert pi.lines('nmcli.calls') == []                          # connected, nothing to probe: no bounce
    assert 'has no default route; nothing to probe' in pi.lines('log')[-1]


def test_a_connection_in_progress_gets_its_grace_by_the_clock(pi):
    # Timed from when the activation is first SEEN (1000), not from the
    # miss limit: at 1120 (miss 3) it has had 120 s, at 1180 its 180 s.
    (pi.fake / 'activating').touch()
    (pi.fake / 'stuck').touch()
    up = pi.fake / 'uptime'
    for t in (1000, 1060, 1120):
        up.write_text(f'{t}.0 0\n')
        pi()
    assert pi.lines('nmcli.calls') == []
    assert 'waiting for NetworkManager to finish connecting wlan0 (120s of 180s)' in pi.lines('log')[-1]
    up.write_text('1180.0 0\n')
    pi()
    assert pi.lines('nmcli.calls') == ['--wait 45 device connect wlan0']
    up.write_text('1240.0 0\n')                                   # our connect restarted the grace
    pi()
    assert pi.lines('nmcli.calls') == ['--wait 45 device connect wlan0']

def test_a_fresh_activation_after_many_misses_still_gets_its_grace(pi):
    (pi.fake / 'wifi-keepalive.fails').write_text('12\n')          # misses outlive a failed recovery
    (pi.fake / 'activating').touch()
    (pi.fake / 'uptime').write_text('5000.0 0\n')
    pi()
    assert pi.lines('nmcli.calls') == []


def test_without_networkmanager_state_no_route_still_means_down(pi):
    (pi.fake / 'nmfail').touch()
    for _ in range(3):
        pi()
    assert pi.lines('nmcli.calls') == ['--wait 45 device connect wlan0']


def test_a_logging_failure_cannot_stop_a_recovery_halfway(pi):
    (pi.fake / 'link').touch()
    (pi.fake / 'silent').touch()
    (pi.fake / 'uptime').write_text('5000.0 0\n')
    (pi.fake / 'logfail_after_disconnect').touch()
    for _ in range(3):
        pi()
    assert pi.lines('nmcli.calls') == ['--wait 15 device disconnect wlan0', '--wait 45 device connect wlan0']


def test_a_busy_lock_skips_the_check(pi):
    (pi.fake / 'locked').touch()
    assert pi().returncode == 0
    assert pi.lines('log') == ['another check is running; skipping']
    assert pi.lines('ping.calls') == []


def test_an_unreadable_viewer_file_cannot_stop_a_recovery(pi):
    # pipefail + set -e: a failing head in the optional nudge once ended the
    # check before it counted a miss, so a down link was never reconnected.
    viewer = pi.fake / 'last_viewer'
    viewer.write_text('10.20.30.40\n')
    head = pi.fake / 'bin' / 'head'
    head.unlink()
    head.write_text('#!/bin/bash\nexit 1\n')                       # an I/O error on a regular file
    head.chmod(0o755)
    for _ in range(3):
        pi(WIFI_NUDGE_FILE=str(viewer))
    assert pi.lines('nmcli.calls') == ['--wait 45 device connect wlan0']


def test_the_gateway_answering_its_second_probe_is_healthy(pi):
    # Two misses, then the gateway drops its first ping and answers the
    # second: no bounce, misses reset.
    (pi.fake / 'link').touch()
    (pi.fake / 'wifi-keepalive.fails').write_text('2\n')
    (pi.fake / 'flaky').touch()
    assert pi().returncode == 0
    assert pi.lines('nmcli.calls') == []
    assert (pi.fake / 'wifi-keepalive.fails').read_text().strip() == '0'
    assert 'reachable on wlan0 on the second probe' in pi.lines('log')[-1]


@pytest.mark.parametrize('state', ['120 (failed)', '110 (deactivating)', '20 (unavailable)'])
def test_failed_and_deactivating_links_are_connected_without_the_cooldown(pi, state):
    (pi.fake / 'nmstate').write_text(state + '\n')
    (pi.fake / 'uptime').write_text('5000.0 0\n')
    (pi.fake / 'wifi-keepalive.last-recovery').write_text('4900\n')
    for _ in range(3):
        pi()
    assert pi.lines('nmcli.calls') == ['--wait 45 device connect wlan0']


def test_an_unmanaged_interface_is_left_alone(pi):
    (pi.fake / 'link').touch()                                     # a route, and a silent gateway
    (pi.fake / 'silent').touch()
    (pi.fake / 'nmstate').write_text('10 (unmanaged)\n')
    (pi.fake / 'uptime').write_text('5000.0 0\n')
    for _ in range(4):
        pi()
    assert pi.lines('nmcli.calls') == []
    assert not (pi.fake / 'wifi-keepalive.fails').exists()


def test_a_failed_disconnect_still_connects(pi):
    (pi.fake / 'link').touch()
    (pi.fake / 'silent').touch()
    (pi.fake / 'nodisconnect').touch()
    (pi.fake / 'uptime').write_text('5000.0 0\n')
    for _ in range(3):
        pi()
    assert pi.lines('nmcli.calls') == ['--wait 15 device disconnect wlan0', '--wait 45 device connect wlan0']
    assert any('disconnect wlan0 failed (exit 10)' in l for l in pi.lines('log'))


def test_a_bounce_that_leaves_the_link_down_says_the_next_check_connects(pi):
    (pi.fake / 'link').touch()
    (pi.fake / 'silent').touch()
    (pi.fake / 'refuse').touch()                                   # connect fails after the disconnect
    (pi.fake / 'uptime').write_text('5000.0 0\n')
    for _ in range(3):
        pi()
    assert 'next check connects again' in pi.lines('log')[-1]
    pi()                                                           # and it does, despite the cooldown
    assert pi.lines('nmcli.calls')[-1] == '--wait 45 device connect wlan0'
    assert len(pi.lines('nmcli.calls')) == 3


def test_a_failed_bookkeeping_write_cannot_stop_the_connect(pi):
    # The activation timestamp is written between the disconnect and the
    # connect; failing to write it once ended the check there.
    (pi.fake / 'link').touch()
    (pi.fake / 'silent').touch()
    (pi.fake / 'uptime').write_text('5000.0 0\n')
    (pi.fake / 'wifi-keepalive.activating-since').mkdir()          # unwritable
    for _ in range(3):
        pi()
    assert pi.lines('nmcli.calls') == ['--wait 15 device disconnect wlan0', '--wait 45 device connect wlan0']


def test_no_route_lookup_and_no_networkmanager_is_no_evidence(pi):
    (pi.fake / 'link').touch()
    (pi.fake / 'ipfail').touch()
    (pi.fake / 'nmfail').touch()
    (pi.fake / 'uptime').write_text('5000.0 0\n')
    for _ in range(5):
        pi()
    assert pi.lines('nmcli.calls') == [] and pi.lines('ping.calls') == []


def test_a_route_that_vanishes_on_a_connected_link_is_no_evidence(pi):
    # first lookup names a gateway that does not answer, the second finds no
    # route; NetworkManager says connected
    (pi.fake / 'link').touch()
    (pi.fake / 'silent').touch()
    (pi.fake / 'uptime').write_text('5000.0 0\n')
    (pi.fake / 'wifi-keepalive.fails').write_text('2\n')
    ip = pi.fake / 'bin' / 'ip'
    ip.write_text('''#!/bin/bash
n=$(cat "$FAKE/ipn" 2>/dev/null || echo 0); echo $((n + 1)) > "$FAKE/ipn"
[ "$n" = 0 ] && echo "default via 192.0.2.1 dev wlan0"
exit 0
''')
    pi()
    assert pi.lines('nmcli.calls') == []
    assert (pi.fake / 'wifi-keepalive.fails').read_text().strip() == '2'


def test_without_a_clock_a_connected_link_is_not_bounced(pi):
    (pi.fake / 'link').touch()
    (pi.fake / 'silent').touch()                                   # no uptime file at all
    for _ in range(6):
        pi()
    assert pi.lines('nmcli.calls') == []
    assert 'no monotonic clock' in pi.lines('log')[-1]


def test_without_a_clock_a_down_link_is_still_connected(pi):
    for _ in range(3):
        pi()
    assert pi.lines('nmcli.calls') == ['--wait 45 device connect wlan0']


def test_without_a_clock_a_stuck_activation_is_still_retried(pi):
    # counted in checks from first sight (a minute each), restarted by our
    # connect, never from the lifetime miss count
    (pi.fake / 'activating').touch()
    (pi.fake / 'stuck').touch()
    for _ in range(3):
        pi()                                                       # seen 0, 60, 120 s
    assert pi.lines('nmcli.calls') == []
    pi()                                                           # 180 s: connect
    assert pi.lines('nmcli.calls') == ['--wait 45 device connect wlan0']
    for _ in range(3):
        pi()                                                       # a fresh grace: 0, 60, 120 s
    assert len(pi.lines('nmcli.calls')) == 1
    pi()
    assert len(pi.lines('nmcli.calls')) == 2


def test_without_a_clock_old_misses_do_not_cut_a_fresh_activation_short(pi):
    (pi.fake / 'wifi-keepalive.fails').write_text('12\n')
    (pi.fake / 'activating').touch()
    pi()
    assert pi.lines('nmcli.calls') == []

def test_a_connect_that_restores_the_link_starts_the_cooldown(pi):
    # down link, configured peer offline: the connect brings wifi back but
    # the peer stays silent; the next check must not bounce the restored link
    (pi.fake / 'silent').write_text(PEER + '\n')
    up = pi.fake / 'uptime'
    for t in (1000, 1060, 1120):
        up.write_text(f'{t}.0 0\n')
        pi(WIFI_PEER=PEER)
    assert pi.lines('nmcli.calls') == ['--wait 45 device connect wlan0']
    assert 'waits for the 900s cooldown' in pi.lines('log')[-1]
    up.write_text('1180.0 0\n')
    pi(WIFI_PEER=PEER)
    assert pi.lines('nmcli.calls') == ['--wait 45 device connect wlan0']
    assert 'recovery deferred' in pi.lines('log')[-1]


def test_a_finished_activation_leaves_no_timestamp_behind(pi):
    (pi.fake / 'link').touch()
    (pi.fake / 'silent').touch()
    (pi.fake / 'uptime').write_text('5000.0 0\n')
    for _ in range(3):
        pi()                                                       # bounce ends connected, peer silent
    assert not (pi.fake / 'wifi-keepalive.activating-since').exists()


def _unwritable(pi, name):
    (pi.fake / name).mkdir()                                       # a directory: every write fails


def test_an_unwritable_miss_counter_still_connects_a_down_link(pi):
    _unwritable(pi, 'wifi-keepalive.fails')
    pi()
    assert pi.lines('nmcli.calls') == ['--wait 45 device connect wlan0']


def test_an_unwritable_activation_timestamp_does_not_wait_forever(pi):
    _unwritable(pi, 'wifi-keepalive.activating-since')
    (pi.fake / 'activating').touch()
    (pi.fake / 'stuck').touch()
    (pi.fake / 'uptime').write_text('1000.0 0\n')
    for _ in range(3):
        pi()
    assert pi.lines('nmcli.calls') == ['--wait 45 device connect wlan0']


def test_an_unwritable_cooldown_never_bounces_a_connected_link(pi):
    _unwritable(pi, 'wifi-keepalive.last-recovery')
    (pi.fake / 'link').touch()
    (pi.fake / 'silent').write_text(PEER + '\n')
    up = pi.fake / 'uptime'
    for t in (1000, 1060, 1120, 1180, 1240):
        up.write_text(f'{t}.0 0\n')
        pi(WIFI_PEER=PEER)
    assert pi.lines('nmcli.calls') == []
    assert 'cannot record the recovery time' in pi.lines('log')[-1]


def test_a_link_that_finishes_associating_late_is_not_bounced(pi):
    # the connect leaves NetworkManager activating; by the next check the
    # link is up but the configured peer is still silent: no disconnect
    (pi.fake / 'silent').write_text(PEER + '\n')
    (pi.fake / 'stuck').touch()
    up = pi.fake / 'uptime'
    for t in (1000, 1060, 1120):
        up.write_text(f'{t}.0 0\n')
        pi(WIFI_PEER=PEER)
    assert pi.lines('nmcli.calls') == ['--wait 45 device connect wlan0']
    (pi.fake / 'stuck').unlink()
    (pi.fake / 'link').touch()                                     # associated after the check
    for t in (1180, 1240):
        up.write_text(f'{t}.0 0\n')
        pi(WIFI_PEER=PEER)
    assert pi.lines('nmcli.calls') == ['--wait 45 device connect wlan0']
    assert 'recovery deferred' in pi.lines('log')[-1]


def test_a_gateway_less_route_without_networkmanager_is_not_a_down_link(pi):
    (pi.fake / 'link').touch()
    (pi.fake / 'route').write_text('default dev wlan0 proto static metric 600\n')
    (pi.fake / 'nmfail').touch()
    for _ in range(5):
        pi()
    assert pi.lines('nmcli.calls') == []


def test_a_configured_peer_that_is_the_gateway_answering_late_is_healthy(pi):
    (pi.fake / 'link').touch()
    (pi.fake / 'flaky').touch()                                    # its first ping is lost
    (pi.fake / 'wifi-keepalive.fails').write_text('2\n')
    (pi.fake / 'uptime').write_text('5000.0 0\n')
    pi(WIFI_PEER=GATEWAY)
    assert pi.lines('nmcli.calls') == []
    assert (pi.fake / 'wifi-keepalive.fails').read_text().strip() == '0'


def test_without_ping_a_connected_link_is_left_alone(pi):
    (pi.fake / 'bin' / 'ping').unlink()
    (pi.fake / 'link').touch()
    (pi.fake / 'uptime').write_text('5000.0 0\n')
    for _ in range(5):
        pi()
    assert pi.lines('nmcli.calls') == []
    assert 'ping is not installed' in pi.lines('log')[-1]


def test_an_inconclusive_look_keeps_the_activation_timing(pi):
    (pi.fake / 'activating').touch()
    (pi.fake / 'stuck').touch()
    up = pi.fake / 'uptime'
    up.write_text('1000.0 0\n'); pi()                             # first seen at 1000
    (pi.fake / 'nmfail').touch(); (pi.fake / 'ipfail').touch()
    up.write_text('1060.0 0\n'); pi()                             # NM and ip both fail: unknown
    assert (pi.fake / 'wifi-keepalive.activating-since').read_text().strip() == '1000'
