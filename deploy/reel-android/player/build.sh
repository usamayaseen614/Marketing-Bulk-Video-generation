#!/bin/bash
set -eu
cd "$(dirname "$0")"
sdk=${ANDROID_HOME:-/opt/android}
platform="$sdk/platforms/android-30/android.jar"
bt="$sdk/build-tools/34.0.0"
out=$(mktemp -d)
trap 'rm -rf "$out"' EXIT
mkdir "$out/classes" "$out/dex"
javac -source 8 -target 8 -bootclasspath "$platform" -d "$out/classes" Player.java
jar cf "$out/classes.jar" -C "$out/classes" .
"$bt/d8" --min-api 30 --lib "$platform" --output "$out/dex" "$out/classes.jar"
"$bt/aapt" package -f -M AndroidManifest.xml -I "$platform" -F "$out/player.apk"
(cd "$out/dex" && "$bt/aapt" add "$out/player.apk" classes.dex)
"$bt/zipalign" -f 4 "$out/player.apk" "$out/aligned.apk"
if [ ! -f "$PLAYER_KEYSTORE" ]; then
    keytool -genkeypair -keystore "$PLAYER_KEYSTORE" -storepass android -keypass android \
        -alias reel -keyalg RSA -validity 10000 -dname 'CN=Local Reel Player'
fi
"$bt/apksigner" sign --ks "$PLAYER_KEYSTORE" --ks-pass pass:android --out "$PLAYER_APK" "$out/aligned.apk"
