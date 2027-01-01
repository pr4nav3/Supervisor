#!/bin/bash
# The FFmpeg version OpenCV's own Mac package was built with, without GPL parts and without any codec.
#   ffmpeg_lgpl.sh WORK      leaves WORK/lib
set -euo pipefail
mkdir -p "$1"; cd "$1"; here=$PWD
curl -fsSL -o ffmpeg.tar.xz https://ffmpeg.org/releases/ffmpeg-7.1.1.tar.xz
echo "733984395e0dbbe5c046abda2dc49a5544e7e0e1e2366bba849222ae9e3a03b1  ffmpeg.tar.xz" | shasum -a 256 -c
tar xf ffmpeg.tar.xz; cd ffmpeg-7.1.1
export MACOSX_DEPLOYMENT_TARGET=14.0
./configure --prefix="$here" --disable-everything --disable-autodetect --disable-programs --disable-doc --disable-debug --enable-shared --disable-static > ../configure.txt
grep -E '^License' ../configure.txt; make -j"$(getconf _NPROCESSORS_ONLN)" > ../make.txt 2>&1 || { tail -30 ../make.txt; exit 1; }
make install > /dev/null
