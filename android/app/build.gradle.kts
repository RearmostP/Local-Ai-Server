plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
}

android {
    namespace = "dev.privateai.app"
    compileSdk = 34

    defaultConfig {
        applicationId = "dev.privateai.app"
        minSdk = 26
        targetSdk = 34
        versionCode = 3
        versionName = "1.0.2"
        // tsnet AAR ships arm64-v8a only.
        ndk { abiFilters += "arm64-v8a" }
    }
    buildTypes {
        release { isMinifyEnabled = false }
    }
    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
    kotlinOptions { jvmTarget = "17" }
}

dependencies {
    implementation(project(":tsnet-android"))
    implementation("org.jetbrains.kotlinx:kotlinx-coroutines-android:1.8.1")
}
