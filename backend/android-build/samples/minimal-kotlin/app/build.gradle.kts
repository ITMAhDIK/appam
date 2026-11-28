plugins {
    id("com.android.application")
}

android {
    namespace = "com.appam.buildsmoke"
    compileSdk = 36

    defaultConfig {
        applicationId = "com.appam.buildsmoke"
        minSdk = 23
        targetSdk = 36
        versionCode = 1
        versionName = "1.0"
    }
}
