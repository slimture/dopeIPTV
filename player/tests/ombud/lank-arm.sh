#!/bin/sh
# Länkar för aarch64 med Rusts egen lld och biblioteken från hamta-arm.py, för
# datorn har ingen gcc för aarch64. Tar samma argument som gcc.
root=$(cd "$(dirname "$0")/../.." && pwd)/target/verktyg/arm
libs=$root/usr/lib/aarch64-linux-gnu
gcc=$root/usr/lib/gcc/aarch64-linux-gnu/12
start="$libs/Scrt1.o"
count=$#
while [ "$count" -gt 0 ]; do
    arg=$1
    shift
    count=$((count - 1))
    case $arg in
    -Wl,*)
        old=$IFS
        IFS=,
        # shellcheck disable=SC2086
        set -- "$@" ${arg#-Wl,}
        IFS=$old
        ;;
    -shared) start= && set -- "$@" -shared ;;
    -nodefaultlibs | -fuse-ld=* | -B*) ;;
    *) set -- "$@" "$arg" ;;
    esac
done
exec "$(rustc --print sysroot)/lib/rustlib/x86_64-unknown-linux-gnu/bin/gcc-ld/ld.lld" -m aarch64linux --sysroot="$root" \
    -dynamic-linker /lib/ld-linux-aarch64.so.1 $start "$libs/crti.o" "$gcc/crtbeginS.o" \
    -L"$libs" -L"$root/lib/aarch64-linux-gnu" -L"$gcc" "$@" "$gcc/crtendS.o" "$libs/crtn.o"
