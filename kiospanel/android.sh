#!/usr/bin/env bash
set -euo pipefail
root="$PWD"
output="$root/output"
mkdir -p "$output"
if [ -z "${ANDROID_KEYSTORE:-}" ] || [ -z "${ANDROID_KEYSTORE_PASSWORD:-}" ]; then
  echo "KIOSPANEL_ERROR: Kunci Android tidak ada di GitHub Secrets."
  exit 1
fi
keystore="$RUNNER_TEMP/kiospanel.p12"
printf '%s' "$ANDROID_KEYSTORE" | base64 -d > "$keystore"
export ANDROID_KEYSTORE_PASSWORD
mkdir -p "$HOME/.gradle"
password="${ANDROID_KEYSTORE_PASSWORD//\\/\\\\}"
{
  echo ""
  echo "android.injected.signing.store.file=$keystore"
  echo "android.injected.signing.store.type=PKCS12"
  echo "android.injected.signing.store.password=$password"
  echo "android.injected.signing.key.alias=kiospanel"
  echo "android.injected.signing.key.password=$password"
  if [ "$APP_KIND" = "expo" ]; then
    echo "reactNativeArchitectures=armeabi-v7a,arm64-v8a"
  fi
} >> "$HOME/.gradle/gradle.properties"

cd "$APP_DIR"
project="$PWD"
if [ "$APP_KIND" = "flutter" ]; then
  flutter build apk --release
  flutter build appbundle --release
else
  if [ "$APP_KIND" = "expo" ]; then
    npx expo prebuild --platform android --clean --no-install
  fi
  if [ "$APP_KIND" != "android" ]; then
    cd android
  fi
  if [ -f gradlew ]; then
    sed -i 's/\r$//' gradlew
    chmod +x gradlew
    gradle="./gradlew"
  else
    gradle="gradle"
  fi
  "$gradle" assembleRelease bundleRelease --no-daemon --console=plain
fi

tools="$(ls -d "$ANDROID_HOME"/build-tools/*/ | sort -V | tail -n 1)"
expected="$(node -p "JSON.parse(require('fs').readFileSync('$root/kiospanel/build.json','utf8')).keySha256.replaceAll(':','').toLowerCase()")"

apk_digest() {
  "$tools/apksigner" verify --print-certs "$1" 2>/dev/null | grep -m 1 'certificate SHA-256 digest' | awk '{print $NF}' || true
}

aab_digest() {
  keytool -printcert -jarfile "$1" 2>/dev/null | grep -m 1 'SHA256:' | awk '{print $2}' | tr -d ':' | tr 'A-F' 'a-f' || true
}

sign_apk() {
  if [ "$(apk_digest "$1")" != "$expected" ]; then
    "$tools/zipalign" -P 16 -f 4 "$1" "$1.aligned"
    mv "$1.aligned" "$1"
    "$tools/apksigner" sign --ks "$keystore" --ks-type PKCS12 --ks-key-alias kiospanel --ks-pass env:ANDROID_KEYSTORE_PASSWORD "$1"
  fi
  if [ "$(apk_digest "$1")" != "$expected" ]; then
    echo "KIOSPANEL_ERROR: Tanda tangan APK tidak cocok dengan kunci aplikasi ini."
    exit 1
  fi
}

sign_aab() {
  if [ "$(aab_digest "$1")" != "$expected" ]; then
    zip -q -d "$1" 'META-INF/*.SF' 'META-INF/*.RSA' 'META-INF/*.EC' 'META-INF/*.DSA' 'META-INF/MANIFEST.MF' || true
    jarsigner -keystore "$keystore" -storetype PKCS12 -storepass:env ANDROID_KEYSTORE_PASSWORD -digestalg SHA-256 "$1" kiospanel > /dev/null
  fi
  if [ "$(aab_digest "$1")" != "$expected" ]; then
    echo "KIOSPANEL_ERROR: Tanda tangan AAB tidak cocok dengan kunci aplikasi ini."
    exit 1
  fi
}

collect() {
  local type="$1" total file name label
  total="$(list_outputs "$type" | wc -l)"
  while IFS= read -r file; do
    name="$FILE_NAME"
    label="$(basename "$file" ".$type" | sed -E 's/-unsigned$//; s/-?release$//; s/^app-?//')"
    if [ "$total" -gt 1 ] && [ -n "$label" ]; then
      name="$FILE_NAME-$label"
    fi
    cp "$file" "$output/$name.$type"
    "sign_$type" "$output/$name.$type"
  done < <(list_outputs "$type")
}

list_outputs() {
  find "$project" -name node_modules -prune -o -path '*/build/*outputs/*' -name "*.$1" -ipath '*release*' -print | sort | awk -F/ '!seen[$NF]++' | head -n 8
}

collect apk
collect aab
rm -f "$keystore" "$output"/*.idsig
if ! ls "$output"/*.apk > /dev/null 2>&1; then
  echo "KIOSPANEL_ERROR: Build selesai, tapi tidak menghasilkan APK release. Pastikan project punya modul aplikasi Android."
  exit 1
fi
ls -la "$output"
