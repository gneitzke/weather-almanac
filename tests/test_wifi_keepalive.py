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
    # The default route exists only while the "link" file does.
    'ip': f'''#!/bin/bash
[ -e "$FAKE/link" ] && echo "default via {GATEWAY} dev wlan0 proto dhcp metric 600"
exit 0
''',
    # Pings answer only while the link is up and the peer is not marked silent.
    'ping': '''#!/bin/bash
[ -e "$FAKE/link" ] && [ ! -e "$FAKE/silent" ]
''',
    # nmcli records each call; "device connect" brings the link up unless the mesh is refusing.
    'nmcli': '''#!/bin/bash
echo "$*" >> "$FAKE/nmcli.calls"
if [[ " $* " == *" device connect "* ]]; then
  [ -e "$FAKE/refuse" ] && exit 4
  touch "$FAKE/link"
fi
exit 0
''',
    'logger': '''#!/bin/bash
shift 2; [ "$1" = "--" ] && shift
echo "$*" >> "$FAKE/log"
''',
    'flock': '#!/bin/bash\nexit 0\n',      # macOS has no flock; serialization is not under test
    'sleep': '#!/bin/bash\nexit 0\n',
}


@pytest.fixture
def pi(tmp_path):
    bin_dir = tmp_path / 'bin'
    bin_dir.mkdir()
    for name, body in STUBS.items():
        (bin_dir / name).write_text(body)
        (bin_dir / name).chmod(0o755)
    for tool in ('awk', 'cat', 'head', 'tr', 'bash', 'touch'):
        if not (bin_dir / tool).exists():
            os.symlink(shutil.which(tool), bin_dir / tool)

    def run():
        env = {
            'PATH': str(bin_dir), 'FAKE': str(tmp_path), 'WIFI_RUN_DIR': str(tmp_path),
            'WIFI_IFACE': 'wlan0', 'WIFI_SKIP_IFACE_CHECK': '1',
            'WIFI_ANNOUNCE': '/nonexistent', 'WIFI_NUDGE_FILE': '/nonexistent',
            'WIFI_UPTIME_FILE': str(tmp_path / 'uptime'),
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
    assert all('no default route on wlan0' in l for l in pi.lines('log'))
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
