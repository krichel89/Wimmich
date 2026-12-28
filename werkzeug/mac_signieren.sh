#!/bin/bash
# Signieren und bei Apple beglaubigen: mac_signieren.sh dist/Wimmich.app
#
# Verfahren und Namen der Geheimnisse wie bei Cammello:
#   MACOS_CERT_P12, MACOS_CERT_PASSWORD, MACOS_SIGN_IDENTITY,
#   MACOS_NOTARY_APPLE_ID, MACOS_NOTARY_PASSWORD, MACOS_NOTARY_TEAM_ID
# Fehlt eines, bricht das Skript ab, statt etwas Halbes zu liefern.
set -euo pipefail
APP="$1"
TMP=$(mktemp -d)
KC="$TMP/bau.keychain-db"
aufraeumen() { security delete-keychain "$KC" 2>/dev/null || true; rm -rf "$TMP"; }
trap aufraeumen EXIT

for n in MACOS_CERT_P12 MACOS_CERT_PASSWORD MACOS_SIGN_IDENTITY \
         MACOS_NOTARY_APPLE_ID MACOS_NOTARY_PASSWORD MACOS_NOTARY_TEAM_ID; do
  [ -n "${!n:-}" ] || { echo "::error::Geheimnis $n fehlt"; exit 1; }
done

# Hardened Runtime ist Pflicht für die Beglaubigung; ohne diese Ausnahmen
# lädt Python darin seine eigenen Bibliotheken nicht.
cat > "$TMP/rechte.plist" <<'PLIST'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>com.apple.security.cs.allow-jit</key><true/>
  <key>com.apple.security.cs.allow-unsigned-executable-memory</key><true/>
  <key>com.apple.security.cs.disable-library-validation</key><true/>
</dict></plist>
PLIST

KC_PWD=$(openssl rand -base64 24)
echo "$MACOS_CERT_P12" | base64 --decode > "$TMP/zert.p12"
security create-keychain -p "$KC_PWD" "$KC"
security set-keychain-settings -lut 21600 "$KC"
security unlock-keychain -p "$KC_PWD" "$KC"
# shellcheck disable=SC2046
security list-keychains -d user -s "$KC" $(security list-keychains -d user | tr -d '"')
security import "$TMP/zert.p12" -k "$KC" -P "$MACOS_CERT_PASSWORD" -T /usr/bin/codesign
rm -f "$TMP/zert.p12"
security set-key-partition-list -S apple-tool:,apple:,codesign: -s -k "$KC_PWD" "$KC" >/dev/null

signiere() { codesign --force --timestamp --options runtime \
  --entitlements "$TMP/rechte.plist" --sign "$MACOS_SIGN_IDENTITY" "$@"; }

# Von innen nach außen, bewusst ohne --deep (Apple rät davon ab):
# erst jede Mach-O-Datei, dann die Frameworks, zuletzt das Programm.
find "$APP" -type f -print0 | while IFS= read -r -d '' f; do
  case "$(file -b "$f")" in *Mach-O*) signiere "$f" ;; esac
done
find "$APP" -depth -type d -name '*.framework' -print0 |
  while IFS= read -r -d '' f; do signiere "$f"; done
signiere "$APP"
codesign --verify --deep --strict --verbose=2 "$APP"

CRED=(--apple-id "$MACOS_NOTARY_APPLE_ID" --password "$MACOS_NOTARY_PASSWORD"
      --team-id "$MACOS_NOTARY_TEAM_ID")
feld() { python3 -c 'import json,sys;print(json.load(open(sys.argv[1])).get(sys.argv[2],""))' "$1" "$2"; }
# ditto statt zip: zip verliert Verknüpfungen und damit die Signatur
ditto -c -k --keepParent "$APP" "$TMP/app.zip"
xcrun notarytool submit "$TMP/app.zip" "${CRED[@]}" --output-format json > "$TMP/s.json" ||
  { cat "$TMP/s.json"; echo "::error::Hochladen zu Apple fehlgeschlagen"; exit 1; }
ID=$(feld "$TMP/s.json" id)
echo "Einreichung: $ID"
# Kein --wait: das stirbt am ersten Netzaussetzer (Erfahrung Cammello).
STATUS=""
ENDE=$((SECONDS + 14400))
while [ "$SECONDS" -lt "$ENDE" ]; do
  sleep 30
  xcrun notarytool info "$ID" "${CRED[@]}" --output-format json > "$TMP/i.json" 2>/dev/null || continue
  STATUS=$(feld "$TMP/i.json" status)
  echo "Stand: $STATUS"
  [ "$STATUS" = "In Progress" ] || break
done
if [ "$STATUS" != "Accepted" ]; then
  xcrun notarytool log "$ID" "${CRED[@]}" || true
  echo "::error::Apple hat nicht beglaubigt (Stand: ${STATUS:-unbekannt})"
  exit 1
fi
xcrun stapler staple "$APP"
spctl -a -vvv --type execute "$APP"
