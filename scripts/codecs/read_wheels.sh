#!/bin/bash
# What OpenCV's own Mac packages carry and need.   read_wheels.sh OUT VERSION...
set -u
out=$1; shift; mkdir -p "$out"; work=$(mktemp -d); otool=$(ls /usr/bin/llvm-otool* | head -1)
for v in "$@"; do
  curl -fsSL "https://pypi.org/pypi/opencv-python-headless/$v/json" | jq -r '.urls[]|select(.filename|test("macosx"))|.url' | while read -r url; do
    n=$(basename "$url" .whl); curl -fsSL -o "$work/$n.zip" "$url"; mkdir "$work/$n"; unzip -q "$work/$n.zip" -d "$work/$n"
    libs=$(find "$work/$n" -name '*.dylib' | wc -l)
    {
      echo "## $n: $libs libraries beside cv2, $(du -sm "$work/$n" | cut -f1) MB unpacked"
      find "$work/$n" -name '*.dylib' -printf '%f\n' | sort | tr '\n' ' '; echo
      $otool -L "$(find "$work/$n" -name 'cv2*.so')" | tail -n +2 | grep -v '/System/\|/usr/lib'
      $otool -l "$(find "$work/$n" -name 'cv2*.so')" | grep -A3 LC_BUILD_VERSION | grep minos
      $otool -L "$(find "$work/$n" -name 'cv2*.so')" | grep -o 'AVFoundation.framework' | sort -u
      strings "$(find "$work/$n" -name 'cv2*.so')" | grep -aE '^ +(FFMPEG|avcodec|avformat|AVFoundation|AVIF|LAPACK|JPEG|PNG|TIFF|WEBP|OpenEXR|JPEG 2000|ZLib|CPU_BASELINE|Dispatched|To be built|Protobuf):' 
      for l in $(find "$work/$n" -name 'libavcodec*'); do strings "$l" | grep -aE '^--prefix|^libavcodec license'; done
    } | tee "$out/$n.txt" | cut -c1-900
  done
done
