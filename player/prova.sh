#!/bin/sh
# Builds once and then runs all tests at the same time, because that is faster.
# Only prints what failed, or everything with -v. PROVA_FLAGGOR goes to cargo,
# PROVA_MED runs the tests through another program and PROVA_TRADAR is how many
# tests each program runs at the same time, see plattformar.sh. For apple.sh:
#   PROVA_GRANS  a test program may take this many seconds, then it is stopped
#   PROVA_UT     the logs remain in that folder, with name.start and name.slut
#   PROVA_DEL    file with what to run: "program [test ...]" on each line
cd "$(dirname "$0")" || exit 1
# The OpenGL tests are written for Mesa's software, not for the computer's GPU.
mesa=/usr/share/glvnd/egl_vendor.d/50_mesa.json
[ ! -e "$mesa" ] || export __EGL_VENDOR_LIBRARY_FILENAMES="$mesa"
if [ -n "$PROVA_UT" ]; then
    out=$PROVA_UT
    rm -rf "$out" && mkdir -p "$out" || exit 1
else
    out=$(mktemp -d) || exit 1
    trap 'rm -rf "$out"' EXIT
fi
[ -z "$PROVA_TRADAR" ] || export RUST_TEST_THREADS="$PROVA_TRADAR"
# shellcheck disable=SC2086
cargo test --no-run $PROVA_FLAGGOR 2>"$out/bygge" || { cat "$out/bygge"; exit 1; }
grep -A6 '^warning' "$out/bygge"
tests=$(sed -n 's/^ *Executable.*(\(.*\))$/\1/p' "$out/bygge")
if [ -n "$PROVA_DEL" ]; then
    all=$tests tests=
    for test in $all; do
        name=$(basename "$test")
        ! grep -q "^${name%-*}\( \|\$\)" "$PROVA_DEL" || tests="$tests $test"
    done
    [ -n "$tests" ] || { echo "Inget testprogram passar $PROVA_DEL"; exit 1; }
fi
# Stops the program and everything it has started when the time is up. macOS has no timeout.
# There, sample first shows what each thread is waiting for.
limit() {
    # shellcheck disable=SC2016
    perl -e '
        my $limit = shift; my $pid = fork;
        if (!$pid) { setpgrp; exec @ARGV; exit 127 }
        my $end = sub { kill "TERM", -$pid; sleep 1; kill "KILL", -$pid; waitpid $pid, 0; exit shift };
        $SIG{TERM} = $SIG{INT} = sub { $end->(143) };
        $SIG{ALRM} = sub {
            $| = 1; print "\nSTOPPAT efter $limit s\n";
            if (-x "/usr/bin/sample") { system "/usr/bin/sample", $pid, "1", "-mayDie", "-file", "/dev/stdout" }
            $end->(124);
        };
        alarm $limit; waitpid $pid, 0; exit($? & 127 ? 128 + ($? & 127) : $? >> 8);
    ' "$PROVA_GRANS" "$@"
}
run() {
    test=$1 base=$(basename "$1") part=$2 # With the digits last: the name alone is not unique.
    name=$base$part
    shift $(($# > 1 ? 2 : 1))
    only=
    [ -z "$PROVA_DEL" ] || only=$(sed -n "s/^${base%-*} //p" "$PROVA_DEL")
    # Selected tests run all at once, without splitting.
    if [ -n "$only" ]; then
        [ -z "$part" ] || return 0
        set --
    fi
    date +%s >"$out/$name.start"
    # shellcheck disable=SC2086
    ${PROVA_GRANS:+limit} $PROVA_MED "$test" --nocapture $only "$@" >"$out/$name.log" 2>&1
    code=$?
    [ $code = 0 ] || touch "$out/$name.fel"
    echo "$code $(($(date +%s) - $(cat "$out/$name.start")))" >"$out/$name.klar" && mv "$out/$name.klar" "$out/$name.slut"
}
# Every pace test plays several films at once, in real time.
# On a computer with few cores they run two at a time, one program at a time.
cores=$(getconf _NPROCESSORS_ONLN)
# In Wine they also run one at a time: together with kortprov the pace dropped 7 to 19 pictures in the same
# six tests two times out of two, and two tests of the GPU failed. Alone they all passed.
live() { if [ "$cores" -lt 12 ] || [ "$PROVA_MED" = wine ]; then (export RUST_TEST_THREADS="${PROVA_TRADAR:-2}"; run "$@"); else run "$@" & fi; }
for test in $tests; do
    case $test in
    */takt-* | */net-* | */kortprov-* | */text-* | */vpx-* | */kort-* | */c-* | */python-* | */inspelning-* | */bibliotek-* | */visning_mac-*) ;;
    *) run "$test" & ;;
    esac
    # AV1 once more on the path for processors without AVX2 (cpu::best). Other processors ignore it.
    case $test in */dopeplayer-*) (export AV1_VAG=sse41; run "$test" -sse41 video::av1::) & ;; esac
done
wait
# The subtitles and VP8 measure how long damaged data may take, and the audio device runs in real time.
for test in $tests; do
    case $test in
    */text-* | */vpx-* | */kort-*) run "$test" ;;
    esac
done
# Qt draws with all cores, and the recording follows live streams in real time.
for test in $tests; do
    case $test in
    */c-* | */python-*) run "$test" & ;;
    */inspelning-*) live "$test" "" --skip bilden:: ;;
    */bibliotek-*) live "$test" ;;
    esac
done
wait
# Video that is converted takes all cores, and would disturb the live streams above.
for test in $tests; do
    case $test in */inspelning-*) run "$test" -bilden bilden:: ;; esac
done
# One test plays more than any computer can keep up with and takes all cores. In Wine, every film that
# played next to it lost 20 to 80 pictures. Alone none was lost, so it runs by itself afterwards.
heavy=hls::tar_en_mindre_bild_nar_avkodaren_inte_hinner
# The pace and the network are measured in real time and are disturbed by the others. By each other only on
# a computer with few cores: on an M1 Pro with eight, four tests of 66 failed.
for test in $tests; do
    case $test in
    */takt-*) live "$test" "" --skip "$heavy" ;;
    */net-* | */kortprov-*) live "$test" ;;
    esac
done
wait
for test in $tests; do
    case $test in */takt-*) run "$test" -tungt "$heavy" ;; esac
done
# Measures what a large picture costs, and needs the computer to itself.
for test in $tests; do
    case $test in */visning_mac-*) run "$test" ;; esac
done
status=0
for log in "$out"/*.log; do
    name=$(basename "$log" .log)
    if [ -e "$out/$name.fel" ]; then status=1; echo "FEL: $name"; cat "$log"
    elif [ "$1" = -v ]; then echo "== $name"; cat "$log"
    else
        echo "$name: $(grep '^test result' "$log")"
        grep -a '^MÄTT' "$log"
        grep -a '^mäts om' "$log" # If it is often the same test, the player is what needs fixing.
    fi
done
exit $status
