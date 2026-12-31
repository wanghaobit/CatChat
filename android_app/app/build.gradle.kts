plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
    id("org.jetbrains.kotlin.plugin.compose")
    id("org.jetbrains.kotlin.plugin.serialization")
    id("com.google.devtools.ksp")
}

android {
    namespace = "com.catchat.app"
    compileSdk = 36
    buildToolsVersion = "35.0.0"

    defaultConfig {
        applicationId = "com.catchat.app"
        val appIdSuffix = (project.findProperty("catchat.appIdSuffix") as String?)
            ?.trim()
            ?.takeIf { it.isNotEmpty() }
        if (appIdSuffix != null) {
            applicationIdSuffix = appIdSuffix
        }
        val appName = (project.findProperty("catchat.appName") as String?)
            ?.trim()
            ?.takeIf { it.isNotEmpty() }
            ?: "CatChat"
        manifestPlaceholders["appName"] = appName

        minSdk = 26
        targetSdk = 35
        versionCode = 5
        versionName = "2.4.0"

        val defaultServerUrl = (
            (project.findProperty("catchat.defaultServerUrl") as String?)
                ?: (project.findProperty("clawchat.defaultServerUrl") as String?)
            )
            ?.trim()
            ?.takeIf { it.isNotEmpty() }
            ?: ""
        val escapedDefaultUrl = defaultServerUrl
            .replace("\\", "\\\\")
            .replace("\"", "\\\"")
        buildConfigField("String", "DEFAULT_SERVER_URL", "\"$escapedDefaultUrl\"")
    }

    signingConfigs {
        val keystorePath = (
            (project.findProperty("CATCHAT_KEYSTORE_PATH") as String?)
                ?: System.getenv("CATCHAT_KEYSTORE_PATH")
            )?.trim().orEmpty()
        val keystorePassword = (
            (project.findProperty("CATCHAT_KEYSTORE_PASSWORD") as String?)
                ?: System.getenv("CATCHAT_KEYSTORE_PASSWORD")
            )?.trim().orEmpty()
        val keyAlias = (
            (project.findProperty("CATCHAT_KEY_ALIAS") as String?)
                ?: System.getenv("CATCHAT_KEY_ALIAS")
            )?.trim().orEmpty()
        val keyPassword = (
            (project.findProperty("CATCHAT_KEY_PASSWORD") as String?)
                ?: System.getenv("CATCHAT_KEY_PASSWORD")
            )?.trim().orEmpty()
        if (
            keystorePath.isNotEmpty() &&
            keystorePassword.isNotEmpty() &&
            keyAlias.isNotEmpty() &&
            keyPassword.isNotEmpty()
        ) {
            create("release") {
                storeFile = rootProject.file(keystorePath)
                storePassword = keystorePassword
                this.keyAlias = keyAlias
                this.keyPassword = keyPassword
            }
        }
    }

    buildTypes {
        release {
            isMinifyEnabled = false
            signingConfigs.findByName("release")?.let { signingConfig = it }
            proguardFiles(
                getDefaultProguardFile("proguard-android-optimize.txt"),
                "proguard-rules.pro"
            )
        }
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }

    kotlinOptions {
        jvmTarget = "17"
    }

    buildFeatures {
        compose = true
        buildConfig = true
    }

    packaging {
        resources {
            excludes += "/META-INF/{AL2.0,LGPL2.1}"
        }
    }
}

dependencies {
    implementation(platform("androidx.compose:compose-bom:2024.10.01"))
    implementation("androidx.compose.ui:ui")
    implementation("androidx.compose.material3:material3")
    implementation("androidx.compose.ui:ui-tooling-preview")
    implementation("androidx.compose.material:material-icons-extended")
    debugImplementation("androidx.compose.ui:ui-tooling")

    implementation("androidx.activity:activity-compose:1.9.3")
    implementation("androidx.navigation:navigation-compose:2.8.4")
    implementation("androidx.lifecycle:lifecycle-runtime-ktx:2.8.7")
    implementation("androidx.lifecycle:lifecycle-viewmodel-compose:2.8.7")

    implementation("androidx.room:room-runtime:2.6.1")
    implementation("androidx.room:room-ktx:2.6.1")
    ksp("androidx.room:room-compiler:2.6.1")

    implementation("com.squareup.okhttp3:okhttp:4.12.0")
    implementation("org.jetbrains.kotlinx:kotlinx-serialization-json:1.7.3")
    implementation("org.jetbrains.kotlinx:kotlinx-coroutines-android:1.9.0")
    implementation("io.coil-kt:coil-compose:2.7.0")

    testImplementation("junit:junit:4.13.2")
    testImplementation("org.jetbrains.kotlinx:kotlinx-coroutines-test:1.9.0")
    testImplementation("com.squareup.okhttp3:mockwebserver:4.12.0")
}
