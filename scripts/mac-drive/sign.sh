#!/bin/sh
# Signs an app for the run on a throwaway GitHub-hosted Mac: sh sign.sh Some.app [entitlements.plist]
#
# macOS ties a permission to the app's signature. An ad-hoc one names this exact build, which is
# all a run needs. A certificate of our own would survive a rebuild, but macOS 15 signs only with
# one it trusts, and trusting one puts a password dialog over the screen under test.
set -eu
python3 "$(dirname "$0")/grant.py" check
codesign --force --sign - ${2:+--entitlements "$2"} "$1"
codesign --verify --strict "$1"
codesign -d -r- "$1"
