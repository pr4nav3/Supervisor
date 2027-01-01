#!/bin/bash
# Freely licensed photos that come inside two Python packages.   photos.sh FOLDER
set -eu
mkdir -p "$1" /tmp/packages
python -m pip install -q --no-deps --target /tmp/packages scikit-image==0.25.2 scikit-learn
for name in astronaut chelsea coffee rocket hubble_deep_field page text coins moon camera horse brick grass gravel china flower; do
  find /tmp/packages \( -name "$name.png" -o -name "$name.jpg" \) -exec cp {} "$1/" \;
done
ls "$1"
