#!/bin/sh
# Bygger en gång och kör sedan alla tester samtidigt, för att det går fortare.
# Skriver bara ut det som gick fel, eller allt med -v. PROVA_FLAGGOR går till cargo,
# PROVA_MED kör testerna genom ett annat program och PROVA_TRADAR är hur många
# prov varje program kör samtidigt, se plattformar.sh. För apple.sh:
#   PROVA_GRANS  så många sekunder får ett testprogram ta, sedan stoppas det
#   PROVA_UT     loggarna blir kvar i den mappen, med namn.start och namn.slut
#   PROVA_DEL    fil med vad som ska köras: "program [prov ...]" på varje rad
cd "$(dirname "$0")" || exit 1
# Proven av OpenGL är skrivna för Mesas programvara, inte för datorns grafikkort.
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
# Stoppar programmet och allt det har startat när tiden är ute. macOS har inget timeout.
# Där visar sample först vad varje tråd väntar på.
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
    test=$1 base=$(basename "$1") part=$2 # Med siffrorna sist: namnet ensamt är inte unikt.
    name=$base$part
    shift $(($# > 1 ? 2 : 1))
    only=
    [ -z "$PROVA_DEL" ] || only=$(sed -n "s/^${base%-*} //p" "$PROVA_DEL")
    # Utvalda prov körs på en gång, utan delning.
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
# Varje prov av takten spelar flera filmer på en gång, i verklig tid.
# På en dator med få kärnor får de gå två och två, ett program i taget.
cores=$(getconf _NPROCESSORS_ONLN)
# I Wine går de också ett i taget: samtidigt med kortprov tappade takten 7 till 19 bilder i samma sex
# prov två gånger av två, och två prov av kortet föll. Ensamma gick alla igenom.
live() { if [ "$cores" -lt 12 ] || [ "$PROVA_MED" = wine ]; then (export RUST_TEST_THREADS="${PROVA_TRADAR:-2}"; run "$@"); else run "$@" & fi; }
for test in $tests; do
    case $test in
    */takt-* | */net-* | */kortprov-* | */text-* | */vpx-* | */kort-* | */c-* | */python-* | */inspelning-* | */bibliotek-* | */visning_mac-*) ;;
    *) run "$test" & ;;
    esac
    # AV1 en gång till på vägen för processorer utan AVX2 (cpu::best). Andra processorer struntar i det.
    case $test in */dopeplayer-*) (export AV1_VAG=sse41; run "$test" -sse41 video::av1::) & ;; esac
done
wait
# Undertexterna och VP8 mäter hur lång tid skadad data får ta, och ljudkortet går i verklig tid.
for test in $tests; do
    case $test in
    */text-* | */vpx-* | */kort-*) run "$test" ;;
    esac
done
# Qt ritar med alla kärnor, och inspelningen följer sändningar i verklig tid.
for test in $tests; do
    case $test in
    */c-* | */python-*) run "$test" & ;;
    */inspelning-*) live "$test" "" --skip bilden:: ;;
    */bibliotek-*) live "$test" ;;
    esac
done
wait
# Bild som görs om tar alla kärnor, och skulle störa sändningarna ovan.
for test in $tests; do
    case $test in */inspelning-*) run "$test" -bilden bilden:: ;; esac
done
# Takten och nätet mäts i verklig tid och störs av de andra. Av varandra bara på
# en dator med få kärnor: på en M1 Pro med åtta föll fyra prov av 66.
for test in $tests; do
    case $test in */takt-* | */net-* | */kortprov-*) live "$test" ;; esac
done
wait
# Mäter vad en stor bild kostar, och behöver datorn för sig själv.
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
        grep -a '^mäts om' "$log" # Blir det ofta samma prov är det spelaren som ska rättas.
    fi
done
exit $status
