#!/bin/sh
# Makes the test streams for `dopeplayer --grafikkort`: FFmpeg's own test picture, encoded
# with x264, x265, libvpx and aomenc. Every picture starts with an AUD, and VP9 and AV1
# are in IVF. h264_udda.264 holds our own
# made-up streams: cargo test --test h264 skriver_udda -- --ignored
cd "$(dirname "$0")" || exit 1
make() { # NAME SIZE FILTER PICTURES ENCODER PARAMETERS [MORE...]
    name=$1 size=$2 filter=$3 count=$4 codec=$5 params=$6
    shift 6
    case $codec in
    x264) bits=filter_units=remove_types=6 ;;
    *) bits="filter_units=remove_types=39|40" params="$params:log-level=error:info=0" ;;
    esac
    ffmpeg -v error -y -f lavfi -i "testsrc2=s=$size:r=50" -vf "$filter" -frames:v "$count" \
        -c:v "lib$codec" "-$codec-params" "$params:aud=1" "$@" -bsf:v "$bits" "$name"
}
make h264_720p.264 1280x720 format=yuv420p 50 x264 bframes=3:keyint=25:open-gop=1:weightp=2 -crf 34
make h264_1080p.264 1920x1080 format=yuv420p 60 x264 bframes=3:b-pyramid=normal:ref=4:keyint=30:slices=4 -crf 36
make h264_1080i.264 1920x1080 format=yuv420p,interlace 40 x264 bframes=2:ref=3:keyint=20 -crf 36 -flags +ilme+ildct
make h264_4k.264 3840x2160 format=yuv420p 24 x264 bframes=3:ref=3:keyint=24 -crf 40
make hevc_1080p.265 1920x1080 format=yuv420p 60 x265 bframes=4:b-pyramid=1:ref=4:keyint=30:open-gop=1:weightb=1:slices=4 -crf 38
make hevc_1080p10.265 1920x1080 format=yuv420p10le 40 x265 bframes=3:ref=3:keyint=20 -crf 38
make hevc_1080i.265 1920x1080 format=yuv420p,interlace 20 x265 interlace=tff:bframes=2:ref=3:keyint=20 -crf 38 -flags +ilme
make hevc_4k10.265 3840x2160 format=yuv420p10le 24 x265 bframes=3:ref=3:keyint=24 -crf 42

small() { # NAME SIZE FORMAT PICTURES ENCODER OPTIONS...
    name=$1 size=$2 format=$3 count=$4 codec=$5
    shift 5
    ffmpeg -v error -y -f lavfi -i "testsrc2=s=$size:r=50" -vf "format=$format" -frames:v "$count" -c:v "$codec" "$@" -f ivf "$name"
}
vp9="-b:v 0 -deadline good -cpu-used 4 -row-mt 1 -auto-alt-ref 1 -lag-in-frames 16 -g 30"
small vp9_1080p.ivf 1920x1080 yuv420p 60 libvpx-vp9 $vp9 -crf 54 -tile-columns 2
small vp9_4k10.ivf 3840x2160 yuv420p10le 24 libvpx-vp9 $vp9 -crf 55 -profile:v 2 -tile-columns 3
av1="-b:v 0 -cpu-used 6 -row-mt 1 -lag-in-frames 19 -g 30"
small av1_1080p.ivf 1920x1080 yuv420p 60 libaom-av1 $av1 -crf 50 -tiles 2x2
small av1_1080p10_korn.ivf 1920x1080 yuv420p10le 40 libaom-av1 $av1 -crf 50 -aom-params film-grain-test=2
small av1_4k10.ivf 3840x2160 yuv420p10le 24 libaom-av1 $av1 -crf 55 -tiles 4x1
