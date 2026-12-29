# Keep serialization metadata for Kotlinx Serialization DTOs.
-keepattributes *Annotation*, InnerClasses
-dontnote kotlinx.serialization.**
-keepclassmembers class com.clawchat.v2.data.remote.** {
    *** Companion;
}
-keepclasseswithmembers class com.clawchat.v2.data.remote.** {
    kotlinx.serialization.KSerializer serializer(...);
}
