#!/bin/sh
# Runs a command with a fake audio device of its own (PipeWire), which runs at the right pace
# but is not heard. Does not touch the computer's normal audio. There are also prov51 and prov71,
# with six and eight channels. DOPE_SURROUND makes tests/kort.rs test them.
#
#   tests/ombud/ljud.sh COMMAND...
dir=$(mktemp -d) || exit 1
export XDG_RUNTIME_DIR="$dir" XDG_CONFIG_HOME="$dir" XDG_STATE_HOME="$dir" PULSE_SERVER="unix:$dir/pulse/native"
unset PIPEWIRE_REMOTE PIPEWIRE_RUNTIME_DIR DBUS_SESSION_BUS_ADDRESS
pipewire >"$dir/logg" 2>&1 & pids=$!
trap 'kill $pids; wait; rm -rf "$dir"' EXIT
sleep 0.5
wireplumber >>"$dir/logg" 2>&1 & pids="$pids $!"
pipewire-pulse >>"$dir/logg" 2>&1 & pids="$pids $!"
sleep 1
node() {
    pw-cli create-node adapter "{ factory.name=support.null-audio-sink node.name=$1 node.description=\"$2\" media.class=Audio/Sink object.linger=true audio.position=[$3] }" >/dev/null
}
node prov "Prov i stereo" "FL FR"
node prov51 "Prov i 5.1" "FL FR FC LFE SL SR"
node prov71 "Prov i 7.1" "FL FR FC LFE RL RR SL SR"
for _ in 1 2 3 4 5 6 7 8 9 10; do
    pactl get-default-sink 2>/dev/null | grep -q prov && break
    sleep 0.3
done
pactl set-default-sink prov || { cat "$dir/logg"; exit 1; }
DOPE_SURROUND=1 "$@"
