#!/bin/bash
# Probe a stable LAN peer: the gateway can answer while the Pi is isolated
# from other LAN clients. The 2026-09-08 pre-reboot journal showed the old
# gateway checks completing in ~2s throughout the outage, without recovery.
# There is no evidence yet that nmcli recovery fails; do not reload drivers
# or restart NetworkManager speculatively. Log actual post-recovery probes.
# Configure via /etc/default/wifi-keepalive or a systemd Environment override.
set -euo pipefail
IFACE="${WIFI_IFACE:-wlan0}"
# The peer defaults to the DHCP default gateway on the wifi interface — the one
# host every site has always on — and is never baked in here. Override with
# WIFI_PEER in /etc/default/wifi-keepalive for a different always-on LAN host.
# With no configured peer and no default route, the wifi itself is down: that is
# the failure to recover from, not a missing setting. 2026-12-08 the mesh
# rejected every association for ~90 s, NetworkManager filed the timeouts as
# 'no-secrets' and blocks autoconnect on that until someone acts; this check
# then saw no route, said "nothing to probe" and exited for 26 hours until a
# power-cycle. An explicit nmcli connect is the action that clears that block.
CONFIGURED_PEER="${WIFI_PEER:-}"
# The gateway is the word after "via" on the interface's default route. Prints
# nothing when there is no such route; fails (exit 1) when the lookup itself
# fails, which is not evidence that the wifi is down.
default_gw() {
  local routes
  routes=$(ip route show default dev "$IFACE" 2>/dev/null) || return 1
  printf '%s\n' "$routes" | awk '{for (i = 1; i < NF; i++) if ($i == "via") {print $(i + 1); exit}}'
}
# The default route as three facts: ROUTE_OK (the lookup worked), ROUTE_ANY
# (a default route exists) and GW (its "via" gateway, if it names one). A
# route without a gateway is not the same as no route.
read_route() {
  local routes
  ROUTE_OK=""; ROUTE_ANY=""; GW=""
  routes=$(ip route show default dev "$IFACE" 2>/dev/null) || return 0
  ROUTE_OK=1
  [ -n "$routes" ] && ROUTE_ANY=1
  GW=$(printf '%s\n' "$routes" | awk '{for (i = 1; i < NF; i++) if ($i == "via") {print $(i + 1); exit}}') || GW=""
  return 0
}
resolve_peer() {
  if [ -n "$CONFIGURED_PEER" ]; then printf '%s\n' "$CONFIGURED_PEER"; else default_gw || true; fi
}
# NetworkManager's own view of the interface (NMDeviceState): 10 unmanaged,
# 20 unavailable, 30 disconnected, 40-90 activating (prepare .. secondaries),
# 100 activated, 110 deactivating, 120 failed. Whether the link is down is
# asked of it, not inferred from the peer: a configured WIFI_PEER is always
# set, link up or not.
nm_state() {
  local out
  out=$(nmcli -g GENERAL.STATE device show "$IFACE" 2>/dev/null) || return 1
  out=${out%% *}
  [[ "$out" =~ ^[0-9]{1,3}$ ]] || return 1
  printf '%s\n' "$out"
}
# Bridge nudge: the console's server records the most recent LAN viewer in
# <data dir>/last_viewer. A few unicast frames from the Pi toward that host each
# check keep the mesh node's forwarding entry for the Pi fresh on the WIRED side;
# a reachable gateway alone did not (observed 2026-09-13/14: gateway REACHABLE,
# wired hosts could not ARP the Pi, and pinging the wired viewer healed it).
NUDGE_FILE="${WIFI_NUDGE_FILE:-/tmp/wfp_data/last_viewer}"
# Announce: the mesh delivers no broadcasts to its wireless clients (2026-10-26:
# none in 30 s on either Pi), so others find the Pi only through the mesh's own
# record of it, which goes stale after a roam or ages out. The Pi's broadcast
# ARP re-teaches every node and wired host (wifi-announce).
ANNOUNCE="${WIFI_ANNOUNCE:-/usr/local/sbin/wifi-announce}"
FAIL_LIMIT="${WIFI_FAIL_LIMIT:-3}"
# A peer outage must not cause repeated wifi bounces every three minutes.
COOLDOWN="${WIFI_RECOVERY_COOLDOWN:-900}"
RUN_DIR="${WIFI_RUN_DIR:-/run}"
STATE="$RUN_DIR/wifi-keepalive.fails"
LAST_RECOVERY="$RUN_DIR/wifi-keepalive.last-recovery"
# How long NetworkManager may stay mid-activation before we start it again.
# Timed from when the activation was first seen (or our own connect started
# it), never from the miss count: misses outlive a failed recovery.
ACTIVATION_GRACE="${WIFI_ACTIVATION_GRACE:-180}"
ACTIVATING_SINCE="$RUN_DIR/wifi-keepalive.activating-since"
# Without a clock, an activation is timed in checks (one a minute) instead.
ACTIVATING_CHECKS="$RUN_DIR/wifi-keepalive.activating-checks"

# Best effort: a logging failure must never stop a recovery halfway (set -e
# would otherwise exit between the disconnect and the connect).
log() { logger -t wifi-keepalive -- "$*" 2>/dev/null || printf 'wifi-keepalive: %s\n' "$*" >&2 || true; }
if [[ ! "$FAIL_LIMIT" =~ ^[1-9][0-9]{0,5}$ ]] ||
   [[ ! "$COOLDOWN" =~ ^[1-9][0-9]{0,5}$ ]] ||
   [[ ! "$ACTIVATION_GRACE" =~ ^[1-9][0-9]{0,5}$ ]]; then
  log "invalid WIFI_FAIL_LIMIT, WIFI_RECOVERY_COOLDOWN or WIFI_ACTIVATION_GRACE; refusing recovery"
  exit 1
fi
if [ ! -e "/sys/class/net/$IFACE" ] && [ -z "${WIFI_SKIP_IFACE_CHECK:-}" ]; then
  log "interface $IFACE does not exist; set WIFI_IFACE in /etc/default/wifi-keepalive"
  exit 1
fi
# Serialize timer and manual invocations, including the recovery wait.
exec 9>"$RUN_DIR/wifi-keepalive.lock"
if ! flock -n 9; then
  log "another check is running; skipping"
  exit 0
fi
# Resolved under the lock, so a check that waited behind another sees the
# route as it is now.
PEER=$(resolve_peer)

read_count() {
  local value
  value=$(cat "$1" 2>/dev/null) || value=0
  [[ "$value" =~ ^(0|[1-9][0-9]{0,9})$ ]] || value=0
  printf '%s\n' "$value"
}
# Without a ping there is no probe at all: that is no evidence, not a miss.
NO_PING=""
command -v ping >/dev/null 2>&1 || NO_PING=1
probe() { [ -z "$NO_PING" ] && ping -n -c 3 -W 2 -w 8 -I "$IFACE" "$1" >/dev/null 2>&1; }

# Announce every check, first: a failure is logged on its own line, success
# rides on the peer line so the journal stays one line a minute.
announced="announce not installed"
if [ -x "$ANNOUNCE" ]; then
  if out=$("$ANNOUNCE" "$IFACE" 2>&1); then
    announced="${out%% on *}"
  else
    announced="announce failed"
    log "announce failed: ${out:-no output}"
  fi
fi

# Bridge nudge every check, before the probe and regardless of outcome: the
# result is deliberately ignored (the viewer may be asleep); the frames are the
# point. Optional, so nothing in it may stop the check (set -e, pipefail).
viewer=""
if [ -f "$NUDGE_FILE" ] && [ -r "$NUDGE_FILE" ]; then
  viewer=$(head -c 64 "$NUDGE_FILE" 2>/dev/null | tr -d '[:space:]') || viewer=""
fi
if [ -n "$viewer" ] && [ -n "$PEER" ] &&
   [[ "$viewer" =~ ^(10\.|172\.(1[6-9]|2[0-9]|3[01])\.|192\.168\.)[0-9]{1,3}\.[0-9]{1,3}(\.[0-9]{1,3})?$ ]] && [ "$viewer" != "$PEER" ]; then
  ping -n -c 2 -W 1 -w 3 -I "$IFACE" "$viewer" >/dev/null 2>&1 && nudge=answered || nudge=silent
  log "bridge nudge to last LAN viewer $viewer: $nudge"
fi

# State files are bookkeeping: failing to write one must never stop a check,
# and above all never stand between a disconnect and its connect (set -e).
put() {
  if printf '%s\n' "$2" 2>/dev/null > "$1"; then return 0; fi
  log "could not write $1"
  return 1
}
drop() { rm -f "$1" 2>/dev/null || true; }
# Monotonic boot time (wall-clock steps and reboots cannot skew the timers),
# or empty when it cannot be read: no clock is said, never guessed as 0.
uptime_now() {
  local up=""
  read -r up _ < "${WIFI_UPTIME_FILE:-/proc/uptime}" 2>/dev/null || true
  up=${up%%.*}
  [[ "$up" =~ ^[0-9]+$ ]] && printf '%s\n' "$up"
  return 0
}
now=$(uptime_now)
# NetworkManager's state, as the decision needs it.
classify() {
  local st="$1"
  if [ -z "$st" ]; then echo unknown
  elif [ "$st" -lt 20 ]; then echo unmanaged
  elif [ "$st" -lt 40 ] || [ "$st" -ge 110 ]; then echo down     # unavailable, disconnected, deactivating, failed
  elif [ "$st" -lt 100 ]; then echo activating
  else echo connected
  fi
}

fails=$(read_count "$STATE")
healthy() {
  put "$STATE" 0
  drop "$ACTIVATING_SINCE"
  log "$1; misses $fails -> 0; $announced; no recovery needed"
  exit 0
}
if [ -n "$PEER" ] && probe "$PEER"; then
  healthy "peer $PEER reachable on $IFACE"
fi

# With no configured peer the gateway IS the peer: whichever gateway the route
# names now (a new lease or a roam may have changed it since PEER was read)
# answering this second probe is a healthy link, not a miss.
read_route
gw=$GW; gw_known=$ROUTE_OK
if [ -z "$CONFIGURED_PEER" ] && [ -n "$gw" ] && probe "$gw"; then
  if [ "$gw" != "$PEER" ]; then
    healthy "gateway changed ${PEER:-(none)} -> $gw and reachable on $IFACE"
  fi
  healthy "gateway $gw reachable on $IFACE on the second probe"
fi

if state=$(nm_state); then :; else state=""; fi
kind=$(classify "$state")
# Without NetworkManager's answer, a route lookup that worked and found no
# default route at all means no lease: the link is down. (A route without a
# gateway is a static setup, not a missing lease.)
if [ "$kind" = unknown ] && [ -n "$ROUTE_OK" ] && [ -z "$ROUTE_ANY" ]; then
  kind=down
fi
# An activation is timed from when it is first seen, at any miss count, by
# the clock, or in checks without one. Only evidence that it has ended clears
# that; an inconclusive look (unknown) keeps it.
case "$kind" in
  activating)
    if [ -n "$now" ]; then
      [ -s "$ACTIVATING_SINCE" ] || put "$ACTIVATING_SINCE" "$now" || true
    else
      put "$ACTIVATING_CHECKS" "$(( $(read_count "$ACTIVATING_CHECKS") + 1 ))" || true
    fi ;;
  unknown) ;;
  *) drop "$ACTIVATING_SINCE"; drop "$ACTIVATING_CHECKS" ;;
esac

if [ "$kind" = unmanaged ]; then
  log "$IFACE is not managed by NetworkManager (state $state); nothing to recover"
  exit 0
fi
# Nothing to probe now (no configured peer, and the route names no gateway or
# could not be read) and no sign the link is down: that is a lack of evidence,
# not a failed probe, so it is not a miss. A stale PEER from before does not
# count: the route it came from is gone.
if { [ -n "$NO_PING" ] || { [ -z "$CONFIGURED_PEER" ] && [ -z "$gw" ]; }; } &&
   [ "$kind" != down ] && [ "$kind" != activating ]; then
  if [ -n "$NO_PING" ]; then
    log "ping is not installed; cannot probe $IFACE ($kind, state ${state:-unknown}); misses stay $fails"
  elif [ -n "$gw_known" ]; then
    log "$IFACE ${kind} (state ${state:-unknown}) but has no default route; nothing to probe; misses stay $fails"
  else
    log "$IFACE ${kind} (state ${state:-unknown}) but the route lookup failed; nothing to probe; misses stay $fails"
  fi
  exit 0
fi

fails=$((fails + 1))
if ! put "$STATE" "$fails" && [ "$kind" = down ]; then
  fails=$FAIL_LIMIT        # the count cannot grow: act on the evidence in hand
fi

case "$kind" in
  down)
    log "$IFACE not connected (NetworkManager state ${state:-unknown}, gateway ${gw:-none}); consecutive misses=$fails/$FAIL_LIMIT" ;;
  activating)
    log "$IFACE still connecting (NetworkManager state $state); consecutive misses=$fails/$FAIL_LIMIT" ;;
  *)
    gateway_status=unreachable
    if [ -n "$CONFIGURED_PEER" ] && [ -n "$gw" ] && probe "$gw"; then
      if [ "$gw" = "$CONFIGURED_PEER" ]; then
        healthy "peer $PEER (the gateway) reachable on $IFACE on the second probe"
      fi
      gateway_status=reachable                  # diagnostic only, never a veto
    fi
    log "peer ${PEER:-(none)} unreachable on $IFACE; consecutive misses=$fails/$FAIL_LIMIT; gateway ${gw:-unknown} $gateway_status" ;;
esac
if [ "$fails" -lt "$FAIL_LIMIT" ]; then
  exit 0
fi

# NetworkManager is mid-activation: starting another would restart its DHCP.
# Leave it ACTIVATION_GRACE seconds from when the activation was first seen.
# Without a clock, the grace is counted in checks instead (one a minute).
if [ "$kind" = activating ]; then
  since=$(read_count "$ACTIVATING_SINCE")
  if [ -n "$now" ] && [ "$since" -gt 0 ] && [ "$since" -le "$now" ]; then
    waited=$((now - since))
  elif [ -n "$now" ]; then
    # first seen now, or the timestamp could not be kept: if it cannot be
    # written, the grace cannot be timed, so act rather than wait forever
    if put "$ACTIVATING_SINCE" "$now"; then waited=0; else waited=$ACTIVATION_GRACE; fi
  else
    waited=$(( ($(read_count "$ACTIVATING_CHECKS") - 1) * 60 ))
  fi
  if [ "$waited" -lt "$ACTIVATION_GRACE" ]; then
    log "waiting for NetworkManager to finish connecting $IFACE (${waited}s of ${ACTIVATION_GRACE}s)"
    exit 0
  fi
fi

# A link that is down (or stuck activating) has nothing to bounce: connect it,
# every check, until it comes back. A connected link whose peer is silent is
# bounced at most once per COOLDOWN, so a peer outage cannot flap the wifi;
# without a clock there is no cooldown to keep, so it is not bounced at all.
if [ "$kind" = connected ] || [ "$kind" = unknown ]; then
  if [ -z "$now" ]; then
    log "no monotonic clock (${WIFI_UPTIME_FILE:-/proc/uptime} unreadable); not bouncing a connected link without a cooldown"
    exit 0
  fi
  last=$(read_count "$LAST_RECOVERY")
  if [ "$last" -gt 0 ] && [ "$last" -le "$now" ] && [ "$((now - last))" -lt "$COOLDOWN" ]; then
    log "recovery deferred by ${COOLDOWN}s cooldown; peer may be offline; misses retained"
    exit 0
  fi
  if ! put "$LAST_RECOVERY" "$now"; then
    log "cannot record the recovery time; not bouncing a connected link without a cooldown"
    exit 0
  fi

  log "peer ${PEER:-(no default route)} unreachable ${fails}x; re-associating $IFACE with nmcli"
  if nmcli --wait 15 device disconnect "$IFACE" >/dev/null 2>&1; then
    log "nmcli disconnect $IFACE succeeded"
  else
    status=$?
    log "nmcli disconnect $IFACE failed (exit $status); still attempting connect"
  fi
  sleep 3 || true
else
  log "$IFACE $kind ${fails}x; connecting with nmcli (clears NetworkManager's autoconnect block)"
fi
# Our own connect starts a fresh activation (its grace runs from this moment)
# and, with a clock, the cooldown: a link it brings back, even one that only
# finishes associating after this check, is not bounced again before
# COOLDOWN. A down link ignores the cooldown, so this never delays a connect.
connect_at=$(uptime_now)
cooldown_set=""
if [ -n "$connect_at" ]; then
  put "$LAST_RECOVERY" "$connect_at" && cooldown_set=1
  drop "$ACTIVATING_SINCE"
fi
drop "$ACTIVATING_CHECKS"
if nmcli --wait 45 device connect "$IFACE" >/dev/null 2>&1; then
  log "nmcli connect $IFACE succeeded; verifying LAN peer"
else
  status=$?
  log "nmcli connect $IFACE failed (exit $status); checking actual LAN reachability"
fi

# Association success alone is insufficient. Reset only on a peer response.
for attempt in 1 2 3; do
  PEER=$(resolve_peer)   # a fresh lease brings the route (and the gateway) back
  if [ -n "$PEER" ] && probe "$PEER"; then
    put "$STATE" 0
    drop "$ACTIVATING_SINCE"
    log "peer $PEER reachable after nmcli (verification $attempt/3); misses reset"
    exit 0
  fi
  log "peer ${PEER:-(no default route)} still unreachable after nmcli (verification $attempt/3)"
  if [ "$attempt" -lt 3 ]; then sleep 5 || true; fi
done
# What the next check will do follows from where the link is now.
post=$(nm_state) || post=""
case "$(classify "$post")" in
  connected)
    drop "$ACTIVATING_SINCE"
    if [ -n "$cooldown_set" ]; then
      retry="the link is up (state $post), so the next bounce waits for the ${COOLDOWN}s cooldown"
    else
      retry="the link is up (state $post) but no cooldown could be recorded, so it will not be bounced"
    fi ;;
  activating)
    if [ -n "$connect_at" ] && put "$ACTIVATING_SINCE" "$connect_at"; then
      retry="NetworkManager still connecting (state $post); it gets ${ACTIVATION_GRACE}s from this connect"
    else
      retry="NetworkManager still connecting (state $post); its grace is counted in checks from now"
    fi ;;
  down)
    drop "$ACTIVATING_SINCE"
    retry="NetworkManager state $post, so the next check connects again" ;;
  unmanaged)
    drop "$ACTIVATING_SINCE"
    retry="$IFACE is now unmanaged (state $post); nothing more to do" ;;
  *)
    drop "$ACTIVATING_SINCE"
    retry="NetworkManager state unknown; the next check decides from what it can see" ;;
esac
log "recovery did not restore peer ${PEER:-(no default route)}; misses retained; $retry; inspect peer and network journal before escalating"
exit 1
