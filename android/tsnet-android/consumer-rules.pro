# gomobile-generated bindings are called from Kotlin and call back into
# Kotlin interfaces; keep them intact under R8/ProGuard.
-keep class tsnetandroid.** { *; }
-keep class go.** { *; }
-keep interface dev.tsnetandroid.** { *; }
