plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.plugin.compose")
}

// The same version as the laptop. 0.2.0 becomes 200, and Android only installs a higher number over a lower one.
val version = Regex("""(?m)^version = "(\d+)\.(\d+)\.(\d+)""").find(rootDir.resolve("../rust/Cargo.toml").readText())!!.groupValues.drop(1)

android {
    namespace = "app.laxmana"
    compileSdk { version = release(37) { minorApiLevel = 1 } }

    defaultConfig {
        applicationId = "app.laxmana"
        minSdk = 30
        // From 37, Android asks for a separate local-network permission. Add that before raising this.
        targetSdk = 36
        versionCode = version.fold(0) { sum, n -> sum * 100 + n.toInt() }
        versionName = version.joinToString(".")
    }
    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
    buildFeatures { compose = true }
    packaging { dex { useLegacyPackaging = true } } // compressed, so the app file is small enough to send
}

dependencies {
    implementation(platform("androidx.compose:compose-bom:2026.12.00"))
    implementation("androidx.compose.material3:material3")
    implementation("androidx.activity:activity-compose:1.13.0")
}
