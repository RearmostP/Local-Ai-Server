#!/bin/bash
# Build debug APK without Gradle: kotlinc + aapt2 + d8 + zipalign + apksigner.
# Gradle daemon does not survive in the build cell (OOM), and this app is
# small: app sources + tsnet-android Kotlin sources + prebuilt tsnet AAR.
# The Gradle files stay for Android Studio / a normal machine.
set -e
cd "$(dirname "$0")"
SDK="${ANDROID_HOME:-$HOME/workspace/android-build/sdk}"
export JAVA_HOME="${JAVA_HOME:-$HOME/workspace/android-build/jdk17}"
export PATH="$JAVA_HOME/bin:$PATH"
BT="$SDK/build-tools/34.0.0"
ANDROID_JAR="$SDK/platforms/android-34/android.jar"
WORK="build/manual"
DEPS="$WORK/deps"
rm -rf "$WORK/classes" "$WORK/dex"
mkdir -p "$DEPS" "$WORK/classes" "$WORK/dex" "$WORK/aar"

# Dependencies (pinned, same versions as the Gradle files).
fetch() { [ -f "$DEPS/$1" ] || curl -sL --fail -o "$DEPS/$1" "$2"; }
M=https://repo.maven.apache.org/maven2
fetch kotlin-stdlib.jar        $M/org/jetbrains/kotlin/kotlin-stdlib/2.0.20/kotlin-stdlib-2.0.20.jar
fetch kotlin-compiler.jar      $M/org/jetbrains/kotlin/kotlin-compiler-embeddable/2.0.20/kotlin-compiler-embeddable-2.0.20.jar
fetch coroutines-android.jar   $M/org/jetbrains/kotlinx/kotlinx-coroutines-android/1.8.1/kotlinx-coroutines-android-1.8.1.jar
fetch coroutines-core.jar      $M/org/jetbrains/kotlinx/kotlinx-coroutines-core-jvm/1.8.1/kotlinx-coroutines-core-jvm-1.8.1.jar
fetch annotations.jar          $M/org/jetbrains/annotations/13.0/annotations-13.0.jar
fetch trove4j.jar              $M/org/jetbrains/intellij/deps/trove4j/1.0.20200330/trove4j-1.0.20200330.jar

# Unpack the tsnet AAR: classes.jar + native lib.
if [ ! -f "$WORK/aar/classes.jar" ]; then
  (cd "$WORK/aar" && unzip -oq ../../../tsnet-android/libs/tsnetandroid.aar)
fi

CP="$WORK/classes:$ANDROID_JAR:$WORK/aar/classes.jar:$DEPS/kotlin-stdlib.jar:$DEPS/coroutines-android.jar:$DEPS/coroutines-core.jar:$DEPS/annotations.jar"

echo "== aapt2 (R.java for native XML layouts)"
mkdir -p "$WORK/gen"
"$BT/aapt2" compile --dir app/src/main/res -o "$WORK/res.zip"
sed 's|<manifest |<manifest package="dev.privateai.app" |' \
  app/src/main/AndroidManifest.xml > "$WORK/AndroidManifest.xml"
"$BT/aapt2" link -o "$WORK/app-unsigned.apk" -I "$ANDROID_JAR" \
  --manifest "$WORK/AndroidManifest.xml" \
  --min-sdk-version 26 --target-sdk-version 34 \
  --version-code 9 --version-name 2.0.3 \
  --java "$WORK/gen" \
  "$WORK/res.zip"
"$JAVA_HOME/bin/javac" -cp "$ANDROID_JAR" -d "$WORK/classes" $(find "$WORK/gen" -name '*.java')

echo "== kotlinc"
java -Xmx1g -cp "$DEPS/kotlin-compiler.jar:$DEPS/kotlin-stdlib.jar:$DEPS/annotations.jar:$DEPS/coroutines-core.jar:$DEPS/trove4j.jar" \
  org.jetbrains.kotlin.cli.jvm.K2JVMCompiler \
  -classpath "$CP" -jvm-target 17 -d "$WORK/classes" \
  $(find app/src/main/java tsnet-android/src/main/java -name '*.kt')

# aapt2 wants a package attribute; Gradle/AGP wants it only in build.gradle.
# Inject it into a temp copy so the source manifest stays AGP-clean.
sed 's|<manifest |<manifest package="dev.privateai.app" |' \
  app/src/main/AndroidManifest.xml > "$WORK/AndroidManifest.xml"
"$BT/aapt2" link -o "$WORK/app-unsigned.apk" -I "$ANDROID_JAR" \
  --manifest "$WORK/AndroidManifest.xml" \
  --min-sdk-version 26 --target-sdk-version 34 \
  --version-code 9 --version-name 2.0.3 \
  "$WORK/res.zip"

echo "== d8"
"$BT/d8" --lib "$ANDROID_JAR" --min-api 26 --output "$WORK/dex" \
  $(find "$WORK/classes" -name '*.class') \
  "$WORK/aar/classes.jar" "$DEPS/kotlin-stdlib.jar" \
  "$DEPS/coroutines-android.jar" "$DEPS/coroutines-core.jar"

echo "== package"
(cd "$WORK/dex" && zip -q ../app-unsigned.apk classes*.dex)
mkdir -p "$WORK/lib/arm64-v8a"
cp "$WORK/aar/jni/arm64-v8a/libgojni.so" "$WORK/lib/arm64-v8a/"
(cd "$WORK" && zip -q -0 app-unsigned.apk lib/arm64-v8a/libgojni.so)
"$BT/zipalign" -f -p 4 "$WORK/app-unsigned.apk" "$WORK/app-aligned.apk"

if [ ! -f "$WORK/debug.keystore" ]; then
  keytool -genkeypair -keystore "$WORK/debug.keystore" -storepass android \
    -keypass android -alias androiddebugkey -keyalg RSA -keysize 2048 \
    -validity 10000 -dname "CN=Android Debug,O=Android,C=US" >/dev/null 2>&1
fi
"$BT/apksigner" sign --ks "$WORK/debug.keystore" --ks-pass pass:android \
  --key-pass pass:android --out private-ai.apk "$WORK/app-aligned.apk"
"$BT/apksigner" verify private-ai.apk
"$BT/aapt2" dump badging private-ai.apk | head -5
"$BT/aapt2" dump permissions private-ai.apk
ls -lh private-ai.apk
