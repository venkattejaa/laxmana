// Versions checked on developer.android.com on 2026-12-22. AGP 9.5 needs Gradle 9.6.0 and JDK 17.
// AGP 9 has Kotlin built in; the classpath line raises it to the version the Compose plugin uses.
buildscript {
    dependencies { classpath("org.jetbrains.kotlin:kotlin-gradle-plugin:2.5.0") }
}
plugins {
    id("com.android.application") version "9.5.3" apply false
    id("org.jetbrains.kotlin.plugin.compose") version "2.5.0" apply false
}
