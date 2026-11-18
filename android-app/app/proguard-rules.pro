# Keep WebRTC classes
-keep class org.webrtc.** { *; }
-dontwarn org.webrtc.**

# Keep Gson models
-keep class com.aiot.emergency.sensor.** { *; }
-keepclassmembers class com.aiot.emergency.sensor.** { *; }
-keep class com.aiot.emergency.webrtc.** { *; }
