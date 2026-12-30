plugins {
    id("com.android.library")
    id("org.jetbrains.kotlin.android")
}

android {
    namespace = "dev.tsnetandroid"
    compileSdk = 34

    defaultConfig {
        minSdk = 26
        // The prebuilt AAR ships arm64-v8a only (see tsnet/build-aar.sh,
        // TARGETS can add more ABIs). Keep consumer apps honest about it.
        ndk { abiFilters += "arm64-v8a" }
        consumerProguardFiles("consumer-rules.pro")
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
    implementation("org.jetbrains.kotlinx:kotlinx-coroutines-android:1.8.1")
    // Go bridge (tsnet) built by tsnet/build-aar.sh.
    implementation(files("libs/tsnetandroid.aar"))
}
