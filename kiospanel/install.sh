#!/usr/bin/env bash
set -euo pipefail
platform="$1"
cd "$APP_DIR"
if [ "$APP_KIND" = "flutter" ]; then
  version="$(cat .flutter-version 2>/dev/null | tr -d '[:space:]' || true)"
  if [ -z "$version" ] && [ -f .fvmrc ]; then
    version="$(node -p "JSON.parse(require('fs').readFileSync('.fvmrc','utf8')).flutter || ''")"
  fi
  git clone --quiet --depth 1 --branch "${version:-stable}" https://github.com/flutter/flutter.git "$RUNNER_TEMP/flutter"
  export PATH="$RUNNER_TEMP/flutter/bin:$PATH"
  echo "$RUNNER_TEMP/flutter/bin" >> "$GITHUB_PATH"
  flutter config --no-analytics > /dev/null
  flutter --version
  flutter pub get
  exit 0
fi
if [ ! -f package.json ]; then
  exit 0
fi
if [ -f package-lock.json ]; then
  npm ci --no-audit --no-fund || npm install --no-audit --no-fund
elif [ -f yarn.lock ]; then
  npx --yes yarn@1.22.22 install --frozen-lockfile
elif [ -f pnpm-lock.yaml ]; then
  npx --yes pnpm@10 install --frozen-lockfile
else
  npm install --no-audit --no-fund
fi
if [ "$APP_KIND" = "capacitor" ]; then
  npm run build --if-present
  if [ ! -d "$platform" ]; then
    if [ ! -d "node_modules/@capacitor/$platform" ]; then
      version="$(node -p "JSON.parse(require('fs').readFileSync('node_modules/@capacitor/core/package.json','utf8')).version")"
      npm install --no-audit --no-fund --no-save "@capacitor/$platform@^$version"
    fi
    npx cap add "$platform"
  fi
  npx cap sync "$platform"
fi
