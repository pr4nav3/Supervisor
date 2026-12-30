#!/bin/sh
# Signs an app with a certificate made on the spot, on a throwaway GitHub-hosted Mac.
#
#   sh sign.sh Some.app [entitlements.plist]
#
# macOS keeps a permission for code that matches its signature, so the app under test needs a
# real one. The certificate and its keychain last as long as the runner; they are never the ones
# in ../make_mac_dev_cert.sh, which people keep. Refuses to run anywhere else (see grant.py).
set -eu
HERE=$(cd "$(dirname "$0")" && pwd)
python3 "$HERE/grant.py" check
APP=$1
NAME="Runner Only"
KEYCHAIN="$RUNNER_TEMP/runner-only.keychain-db"

if [ ! -f "$KEYCHAIN" ]; then
  work=$(mktemp -d)
  password=$(uuidgen)
  openssl req -x509 -newkey rsa:2048 -nodes -days 2 -keyout "$work/key.pem" -out "$work/cert.pem" \
    -subj "/CN=$NAME" -addext "keyUsage=critical,digitalSignature" \
    -addext "extendedKeyUsage=critical,codeSigning" -addext "basicConstraints=critical,CA:false" 2>/dev/null
  # The keychain reads only the older PKCS#12 ciphers.
  openssl pkcs12 -export -out "$work/cert.p12" -inkey "$work/key.pem" -in "$work/cert.pem" -passout pass:runner \
    -macalg sha1 -keypbe PBE-SHA1-3DES -certpbe PBE-SHA1-3DES
  security create-keychain -p "$password" "$KEYCHAIN"
  security set-keychain-settings "$KEYCHAIN"
  security unlock-keychain -p "$password" "$KEYCHAIN"
  security import "$work/cert.p12" -k "$KEYCHAIN" -P runner -T /usr/bin/codesign
  security set-key-partition-list -S apple-tool:,apple: -s -k "$password" "$KEYCHAIN" >/dev/null
  # shellcheck disable=SC2046
  security list-keychains -d user -s "$KEYCHAIN" $(security list-keychains -d user | tr -d '" ')
  rm -rf "$work"
fi

# By its fingerprint: a name is looked up among trusted certificates only, and trusting one asks
# for a password in a dialog that would then cover the screen under test.
IDENTITY=$(security find-identity -p codesigning "$KEYCHAIN" | awk '/"Runner Only"/ { print $2; exit }')
[ -n "$IDENTITY" ] || { echo "the certificate is not in the keychain" >&2; exit 1; }
if [ $# -gt 1 ]; then
  codesign --force --sign "$IDENTITY" --keychain "$KEYCHAIN" --entitlements "$2" "$APP"
else
  codesign --force --sign "$IDENTITY" --keychain "$KEYCHAIN" "$APP"
fi
codesign --verify --strict "$APP" || echo "signed, but not by anyone this Mac trusts" >&2
codesign -d -r- "$APP"
