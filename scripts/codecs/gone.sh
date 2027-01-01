#!/bin/bash
# Does the frozen worker live without the libraries?   gone.sh FROZEN PATTERN
t=/tmp/gone; rm -rf $t; cp -R "$1" $t; find $t/worker -name '*.dylib' | grep -E "$2" | while read -r f; do rm "$f"; done
echo "== without $2:"; (cd $t/worker && ./supervisor-webcam-worker --self-test --device cpu --models $t/models 2>&1 | grep -E 'self_test|Error|Library not loaded|Reason' | head -3 | cut -c1-260)
