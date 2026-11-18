package com.aiot.emergency

import android.Manifest
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.content.pm.PackageManager
import android.os.Build
import android.os.Bundle
import android.widget.Toast
import androidx.activity.result.contract.ActivityResultContracts
import androidx.appcompat.app.AppCompatActivity
import androidx.core.content.ContextCompat
import com.aiot.emergency.databinding.ActivityMainBinding
import com.aiot.emergency.utils.PreferencesManager
import com.google.android.gms.location.LocationServices

/**
 * MainActivity handles:
 * - Runtime permission requests (Android 14-16 compliance)
 * - Configuration of the openSUSE server IP and port
 * - Configuration of Safe Zone coordinates and geofence toggle
 * - Service lifecycle management (Start/Stop)
 * - Emergency simulation test triggers
 */
class MainActivity : AppCompatActivity() {

    private lateinit var binding: ActivityMainBinding
    private lateinit var prefs: PreferencesManager
    private var isServiceRunning = false
    private var isReceiverRegistered = false

    private val requiredPermissions = buildList {
        add(Manifest.permission.ACCESS_FINE_LOCATION)
        add(Manifest.permission.ACCESS_COARSE_LOCATION)
        add(Manifest.permission.CAMERA)
        add(Manifest.permission.RECORD_AUDIO)
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            add(Manifest.permission.POST_NOTIFICATIONS)
        }
    }.toTypedArray()

    private val permissionLauncher = registerForActivityResult(
        ActivityResultContracts.RequestMultiplePermissions()
    ) { results ->
        val allGranted = results.values.all { it }
        if (allGranted) {
            Toast.makeText(this, "All permissions granted.", Toast.LENGTH_SHORT).show()
        } else {
            Toast.makeText(
                this,
                "Warning: Location, Camera, Audio, and Notification permissions are required.",
                Toast.LENGTH_LONG
            ).show()
        }
    }

    private val telemetryReceiver = object : BroadcastReceiver() {
        override fun onReceive(context: Context?, intent: Intent?) {
            intent ?: return
            val gForce = intent.getDoubleExtra("G_FORCE", 9.8)
            val lat = intent.getDoubleExtra("LAT", 0.0)
            val lon = intent.getDoubleExtra("LON", 0.0)
            val inSafeZone = intent.getBooleanExtra("IN_SAFE_ZONE", false)
            val distance = intent.getFloatExtra("DISTANCE_SAFE", 0f)

            binding.chipLiveG.text = "${"%.1f".format(gForce)} m/s²"
            binding.tvCurrentGpsDisplay.text = "Current GPS: ${"%.5f".format(lat)}, ${"%.5f".format(lon)} (${if (inSafeZone) "Inside Safe Zone" else "Outside Safe Zone: ${"%.0f".format(distance)}m"})"
            binding.tvCurrentGpsDisplay.setTextColor(
                getColor(if (inSafeZone) R.color.safe_green else R.color.warning_amber)
            )
        }
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        binding = ActivityMainBinding.inflate(layoutInflater)
        setContentView(binding.root)

        prefs = PreferencesManager(this)

        checkAndRequestPermissions()
        loadPreferencesIntoUi()
        setupListeners()
    }

    private fun checkAndRequestPermissions() {
        val missingPermissions = requiredPermissions.filter {
            ContextCompat.checkSelfPermission(this, it) != PackageManager.PERMISSION_GRANTED
        }

        if (missingPermissions.isNotEmpty()) {
            permissionLauncher.launch(missingPermissions.toTypedArray())
        }
    }

    private fun loadPreferencesIntoUi() {
        binding.etServerIp.setText(prefs.serverIp)
        binding.etServerPort.setText(prefs.serverPort.toString())
        binding.switchSafeZone.isChecked = prefs.isSafeZoneEnabled
        binding.etSafeLat.setText(prefs.safeLatitude.toString())
        binding.etSafeLon.setText(prefs.safeLongitude.toString())
        binding.etSafeRadius.setText(prefs.safeRadiusMeters.toInt().toString())
        binding.etThreshold.setText(prefs.gforceThreshold.toString())
    }

    private fun setupListeners() {
        // Save Server Configuration
        binding.btnSaveServer.setOnClickListener {
            val ip = binding.etServerIp.text.toString().trim()
            val port = binding.etServerPort.text.toString().toIntOrNull() ?: 8000
            prefs.serverIp = ip
            prefs.serverPort = port
            Toast.makeText(this, "Server updated to $ip:$port", Toast.LENGTH_SHORT).show()
        }

        // Safe Zone Toggle
        binding.switchSafeZone.setOnCheckedChangeListener { _, isChecked ->
            prefs.isSafeZoneEnabled = isChecked
            Toast.makeText(
                this,
                if (isChecked) "Safe Zone suppression ENABLED" else "Safe Zone suppression DISABLED",
                Toast.LENGTH_SHORT
            ).show()
        }

        // Set Safe Zone to current GPS fix
        binding.btnSetCurrentGps.setOnClickListener {
            acquireCurrentLocationForSafeZone()
        }

        // Start / Stop Foreground Service
        binding.btnToggleService.setOnClickListener {
            toggleBackgroundService()
        }

        // Test Emergency Simulation Buttons
        binding.btnTestEmergency.setOnClickListener {
            triggerSimulatedFall(isInsideSafeZone = false)
        }

        binding.btnTestSafeFall.setOnClickListener {
            triggerSimulatedFall(isInsideSafeZone = true)
        }
    }

    private fun acquireCurrentLocationForSafeZone() {
        try {
            val fusedClient = LocationServices.getFusedLocationProviderClient(this)
            fusedClient.lastLocation.addOnSuccessListener { location ->
                if (location != null) {
                    applySafeZoneLocation(location.latitude, location.longitude)
                } else {
                    // Try native LocationManager as fallback
                    val lm = getSystemService(Context.LOCATION_SERVICE) as? android.location.LocationManager
                    val netLoc = lm?.getLastKnownLocation(android.location.LocationManager.NETWORK_PROVIDER)
                        ?: lm?.getLastKnownLocation(android.location.LocationManager.GPS_PROVIDER)
                    if (netLoc != null) {
                        applySafeZoneLocation(netLoc.latitude, netLoc.longitude)
                    } else {
                        Toast.makeText(this, "Acquiring GPS fix... Keep phone still or test outdoors.", Toast.LENGTH_SHORT).show()
                    }
                }
            }
        } catch (e: SecurityException) {
            Toast.makeText(this, "Location permission required.", Toast.LENGTH_SHORT).show()
        }
    }

    private fun applySafeZoneLocation(lat: Double, lon: Double) {
        binding.etSafeLat.setText(lat.toString())
        binding.etSafeLon.setText(lon.toString())
        prefs.safeLatitude = lat
        prefs.safeLongitude = lon
        Toast.makeText(
            this,
            "Safe Zone updated to: ${"%.5f".format(lat)}, ${"%.5f".format(lon)}",
            Toast.LENGTH_SHORT
        ).show()
    }

    private fun toggleBackgroundService() {
        saveAllSettings()

        val serviceIntent = Intent(this, SensorMonitorService::class.java)

        if (!isServiceRunning) {
            serviceIntent.action = SensorMonitorService.ACTION_START_SERVICE
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
                startForegroundService(serviceIntent)
            } else {
                startService(serviceIntent)
            }
            isServiceRunning = true
            binding.btnToggleService.text = getString(R.string.stop_service)
            binding.btnToggleService.setBackgroundColor(getColor(R.color.surface_card))
            binding.tvSystemStatus.text = "Status: ACTIVE (Monitoring G-Force & GPS)"
            binding.tvSystemStatus.setTextColor(getColor(R.color.safe_green))
        } else {
            serviceIntent.action = SensorMonitorService.ACTION_STOP_SERVICE
            startService(serviceIntent)
            isServiceRunning = false
            binding.btnToggleService.text = getString(R.string.start_service)
            binding.btnToggleService.setBackgroundColor(getColor(R.color.primary))
            binding.tvSystemStatus.text = "Status: Idle (Service Stopped)"
            binding.tvSystemStatus.setTextColor(getColor(R.color.text_muted))
        }
    }

    private fun triggerSimulatedFall(isInsideSafeZone: Boolean) {
        saveAllSettings()

        val serviceIntent = Intent(this, SensorMonitorService::class.java).apply {
            action = if (isInsideSafeZone) {
                SensorMonitorService.ACTION_SIMULATE_SAFE_FALL
            } else {
                SensorMonitorService.ACTION_SIMULATE_FALL
            }
        }

        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            startForegroundService(serviceIntent)
        } else {
            startService(serviceIntent)
        }

        isServiceRunning = true
        binding.btnToggleService.text = getString(R.string.stop_service)
        binding.tvSystemStatus.text = "Status: Emergency Event Dispatched"

        Toast.makeText(
            this,
            if (isInsideSafeZone) "Simulating Fall INSIDE Safe Zone (Withheld test)"
            else "Simulating Hard Impact OUTSIDE Safe Zone (True Emergency test)",
            Toast.LENGTH_SHORT
        ).show()
    }

    private fun saveAllSettings() {
        prefs.serverIp = binding.etServerIp.text.toString().trim()
        prefs.serverPort = binding.etServerPort.text.toString().toIntOrNull() ?: 8000
        prefs.isSafeZoneEnabled = binding.switchSafeZone.isChecked
        prefs.safeLatitude = binding.etSafeLat.text.toString().toDoubleOrNull() ?: PreferencesManager.DEFAULT_SAFE_LAT
        prefs.safeLongitude = binding.etSafeLon.text.toString().toDoubleOrNull() ?: PreferencesManager.DEFAULT_SAFE_LON
        prefs.safeRadiusMeters = binding.etSafeRadius.text.toString().toFloatOrNull() ?: PreferencesManager.DEFAULT_SAFE_RADIUS
        prefs.gforceThreshold = binding.etThreshold.text.toString().toFloatOrNull() ?: PreferencesManager.DEFAULT_GFORCE_THRESHOLD
    }

    override fun onResume() {
        super.onResume()
        if (!isReceiverRegistered) {
            val filter = IntentFilter(SensorMonitorService.BROADCAST_TELEMETRY)
            try {
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
                    registerReceiver(telemetryReceiver, filter, RECEIVER_NOT_EXPORTED)
                } else {
                    registerReceiver(telemetryReceiver, filter)
                }
                isReceiverRegistered = true
            } catch (e: Exception) {
                // Ignore register error
            }
        }
    }

    override fun onPause() {
        super.onPause()
        if (isReceiverRegistered) {
            try {
                unregisterReceiver(telemetryReceiver)
            } catch (e: Exception) {
                // Receiver not registered
            }
            isReceiverRegistered = false
        }
    }
}
