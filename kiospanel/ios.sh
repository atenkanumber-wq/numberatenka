#!/usr/bin/env bash
set -euo pipefail
cd "$APP_DIR"
if [ "$APP_KIND" = "expo" ]; then
  npx expo prebuild --platform ios --clean --no-install
elif [ "$APP_KIND" = "flutter" ]; then
  flutter precache --ios
  flutter build ios --release --no-codesign --config-only
fi
if [ "$APP_KIND" = "capacitor" ]; then
  cd ios/App
else
  cd ios
fi
if [ -f Podfile ]; then
  pod install
fi
target="$(ls -d ./*.xcworkspace 2>/dev/null | head -n 1 || true)"
kind="-workspace"
if [ -z "$target" ]; then
  target="$(ls -d ./*.xcodeproj 2>/dev/null | head -n 1 || true)"
  kind="-project"
fi
if [ -z "$target" ]; then
  echo "KIOSPANEL_ERROR: Project Xcode tidak ditemukan di folder ios."
  exit 1
fi
scheme="$(basename "${target%.*}")"
archive="$RUNNER_TEMP/kiospanel.xcarchive"
xcodebuild "$kind" "$target" -scheme "$scheme" -configuration Release \
  -destination "generic/platform=iOS" -archivePath "$archive" archive \
  CODE_SIGNING_ALLOWED=NO CODE_SIGNING_REQUIRED=NO CODE_SIGN_IDENTITY="" \
  COMPILER_INDEX_STORE_ENABLE=NO -quiet
test -d "$archive/Products/Applications"
if [ "${IOS_COMPILE_ONLY:-}" = "1" ]; then
  echo "Kompilasi iPhone berhasil."
  exit 0
fi
if [ -z "${APPLE_API_KEY:-}" ] || [ -z "${APPLE_KEY_ID:-}" ] || [ -z "${APPLE_ISSUER_ID:-}" ] || [ -z "${APPLE_TEAM_ID:-}" ]; then
  echo "KIOSPANEL_ERROR: Kunci Apple tidak ada di GitHub Secrets."
  exit 1
fi
key="$RUNNER_TEMP/AuthKey_$APPLE_KEY_ID.p8"
printf '%s' "$APPLE_API_KEY" | base64 -D > "$key"
options="$RUNNER_TEMP/export.plist"
plutil -create xml1 "$options"
plutil -insert method -string app-store-connect "$options"
plutil -insert destination -string upload "$options"
plutil -insert signingStyle -string automatic "$options"
plutil -insert teamID -string "$APPLE_TEAM_ID" "$options"
plutil -insert manageAppVersionAndBuildNumber -bool NO "$options"
status=0
xcodebuild -exportArchive -archivePath "$archive" -exportOptionsPlist "$options" -exportPath "$RUNNER_TEMP/export" \
  -allowProvisioningUpdates -authenticationKeyPath "$key" -authenticationKeyID "$APPLE_KEY_ID" -authenticationKeyIssuerID "$APPLE_ISSUER_ID" || status=$?
rm -f "$key"
if [ "$status" != "0" ]; then
  echo "KIOSPANEL_ERROR: Tanda tangan atau upload ke App Store Connect gagal. Lihat pesan Apple di atas."
  exit "$status"
fi
echo "Terkirim ke App Store Connect. Build muncul di TestFlight setelah diproses Apple."
