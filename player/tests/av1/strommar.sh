#!/bin/bash
# strommar.sh FOLDER: small streams from three encoders and dav1d's pictures, for
# the test alla_vagar_over_en_mapp. FOLDER must exist and be given with its full path.
out=$1; tmp=$(mktemp -d "$out/tmpXXXX"); cd "$out" || exit 1
src() { # name source pixfmt pictures
  [ -s $tmp/$1.y4m ] || ffmpeg -v error -f lavfi -i "$2" -frames:v $4 -pix_fmt $3 -strict -1 -f yuv4mpegpipe -y $tmp/$1.y4m; }
M="mandelbrot=size=322x242:rate=25:start_scale=0.6:end_scale=0.05:end_pts=20"
N="testsrc2=size=322x242:rate=25,noise=alls=18:allf=t,rotate=0.02*n:c=gray"
Z="gradients=size=322x242:rate=25:speed=0.05,noise=alls=6:allf=t,zoompan=z='1+0.02*on':d=1:s=322x242:fps=25"
for d in 8 10; do for f in 420 422 444; do s=; [ $d = 10 ] && s=10le
  src m$f$d "$M" yuv${f}p$s 8; src n$f$d "$N" yuv${f}p$s 8; src z$f$d "$Z" yuv${f}p$s 8; done; done
src m42012 "$N" yuv420p12le 6
aom() { n=$1; f=$2; shift 2; nice aomenc --quiet --ivf --threads=2 --cpu-used=4 --end-usage=q --cq-level=32 "$@" -o a-$n.ivf $tmp/$f.y4m || echo "fel a-$n"; }
for k in m n z; do
  aom $k-8 ${k}4208; aom $k-10 ${k}42010 --bit-depth=10 
  aom $k-444 ${k}4448 --profile=1; aom $k-444-10 ${k}44410 --profile=1 --bit-depth=10
  aom $k-422 ${k}4228 --profile=2; aom $k-422-10 ${k}42210 --profile=2 --bit-depth=10
  aom $k-fin ${k}4208 --cq-level=8 --cpu-used=2; aom $k-grov ${k}4208 --cq-level=60 --cpu-used=2
  aom $k-skala ${k}4208 --resize-mode=2 --lag-in-frames=0; aom $k-skala10 ${k}42010 --resize-mode=1 --resize-denominator=15 --resize-kf-denominator=9 --bit-depth=10
  aom $k-super ${k}4208 --superres-mode=2; aom $k-super10 ${k}42010 --superres-mode=1 --superres-denominator=14 --superres-kf-denominator=12 --bit-depth=10
  aom $k-korn ${k}4208 --film-grain-test=$((RANDOM%16+1)); aom $k-korn10 ${k}42010 --film-grain-test=7 --bit-depth=10; aom $k-korn444 ${k}4448 --profile=1 --film-grain-test=12
  aom $k-sb64 ${k}4208 --sb-size=64 --tile-columns=1 --tile-rows=1; aom $k-skarm ${k}4448 --profile=1 --tune-content=screen
  aom $k-mono ${k}4208 --monochrome; aom $k-intra ${k}4208 --kf-max-dist=0; aom $k-lossless ${k}4208 --lossless=1
  aom $k-qm ${k}4208 --enable-qm=1; aom $k-qm10 ${k}42010 --enable-qm=1 --bit-depth=10
  for p in 3 8 12; do nice ffmpeg -v error -i $tmp/${k}4208.y4m -c:v libsvtav1 -preset $p -crf 30 -y s-$k-$p.ivf 2>/dev/null; nice ffmpeg -v error -i $tmp/${k}42010.y4m -c:v libsvtav1 -preset $p -crf 40 -svtav1-params film-grain=12 -y s-$k-$p-10.ivf 2>/dev/null; done
  nice ffmpeg -v error -i $tmp/${k}4208.y4m -c:v librav1e -speed 8 -y r-$k.ivf
done
for g in $(seq 1 16); do aom korn-$g n4208 --film-grain-test=$g --cpu-used=8; aom korn10-$g m42010 --film-grain-test=$g --cpu-used=8 --bit-depth=10; aom korn422-$g m4228 --film-grain-test=$g --cpu-used=8 --profile=2; done
aom tolv m42012 --profile=2 --bit-depth=12; aom tolv-korn m42012 --profile=2 --bit-depth=12 --film-grain-test=3
for f in *.ivf; do [ -s $f ] || { echo "tom $f"; rm $f; continue; }; dav1d -q --demuxer ivf -i $f --muxer yuv -o ${f%.ivf}.yuv; done
rm -r "$tmp"; ls *.ivf | wc -l; du -sh .
