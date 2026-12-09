package com.aiot.emergency

import android.Manifest
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.content.pm.PackageManager
import android.hardware.Sensor
import android.hardware.SensorManager
import android.os.Build
import android.os.Bundle
import android.widget.SeekBar
import android.widget.Toast
import androidx.activity.result.contract.ActivityResultContracts
import androidx.appcompat.app.AppCompatActivity
import androidx.core.content.ContextCompat
import com.aiot.emergency.databinding.ActivityMainBinding
import com.aiot.emergency.utils.PreferencesManager
import com.google.android.gms.location.LocationServices
import com.google.android.gms.location.Priority
import com.google.gson.Gson
import com.google.gson.JsonObject
import okhttp3.*
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.RequestBody.Companion.toRequestBody
import java.io.IOException
import java.util.concurrent.TimeUnit

/**
 * MainActivity handles:
 * - Runtime permissions (Android 14-16 compliance)
 * - openSUSE Server IP configuration & live HTTP /api/health connection test
 * - Configurable acceleration and heart-rate thresholds
 * - Safe Zone GPS geofence setup
 * - Foreground service lifecycle
 * - Test Mode Lab with Fake Heart Rate simulator
 */
class MainActivity : AppCompatActivity() {

    private lateinit var binding: ActivityMainBinding
    private lateinit var prefs: PreferencesManager
    private var isServiceRunning = false
    private var isReceiverRegistered = false

    private val httpClient = OkHttpClient.Builder()
        .connectTimeout(4, TimeUnit.SECONDS)
        .readTimeout(4, TimeUnit.SECONDS)
        .build()
    private val gson = Gson()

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
        val allGranted = requiredPermissions.none { results[it] == false }
        if (results.values.all { it }) {
            Toast.makeText(this, "All permissions granted.", Toast.LENGTH_SHORT).show()
        } else if (!allGranted) {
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
            val hasGpsFix = intent.getBooleanExtra("HAS_GPS_FIX", lat != 0.0 && lon != 0.0)
            val inSafeZone = intent.getBooleanExtra("IN_SAFE_ZONE", false)
            val distance = intent.getFloatExtra("DISTANCE_SAFE", 0f)
            val hrBpm = intent.getFloatExtra("HEART_RATE_BPM", 0f)
            val hrSource = intent.getStringExtra("HR_SOURCE") ?: "DATASET_SYNC"
            val agentState = intent.getStringExtra("AGENT_STATE") ?: "MONITORING"
            val reasoning = intent.getStringExtra("AGENT_REASONING") ?: ""
            val serverConnected = intent.getBooleanExtra("SERVER_CONNECTED", false)

            // Update Motion Tile
            binding.tvLiveGValue.text = "${"%.1f".format(gForce)}"
            val impactThreshold = intent.getFloatExtra("IMPACT_THRESHOLD", prefs.gforceThreshold)
            val isImpact = gForce >= impactThreshold
            binding.tvMotionBadge.text = if (isImpact) "IMPACT ≥ ${impactThreshold}!" else "BASELINE"
            binding.tvMotionBadge.setTextColor(
                ContextCompat.getColor(
                    this@MainActivity,
                    if (isImpact) R.color.emergency_red else R.color.cyan_accent
                )
            )

            // Update Heart Rate Tile
            if (hrBpm > 0f) {
                binding.tvLiveHrValue.text = "${"%.0f".format(hrBpm)}"
                binding.tvHrSourceBadge.text = hrSource.replace("HR_IMU_DATASET:", "")
                val isHighHr = hrBpm >= intent.getFloatExtra("HR_THRESHOLD", prefs.hrThresholdBpm)
                binding.tvLiveHrValue.setTextColor(
                    ContextCompat.getColor(
                        this@MainActivity,
                        if (isHighHr) R.color.emergency_red else R.color.hr_rose
                    )
                )
            } else {
                binding.tvLiveHrValue.text = "—"
                binding.tvHrSourceBadge.text = "HR unavailable"
            }

            // Update Connection Pill
            updateConnectionChip(serverConnected)

            // Update Reasoning Agent Banner
            binding.tvAgentDecisionState.text = "REASONING AGENT: $agentState"
            binding.tvAgentDecisionState.setTextColor(
                ContextCompat.getColor(
                    this@MainActivity,
                    when (agentState) {
                        "TRUE_EMERGENCY" -> R.color.emergency_red
                        "ELEVATED_HR_WATCH" -> R.color.warning_amber
                        "NON_EMERGENCY_WITHHELD" -> R.color.safe_green
                        else -> R.color.cyan_accent
                    }
                )
            )
            if (reasoning.isNotBlank()) {
                binding.tvAgentReasoningSummary.text = reasoning
            }

            // Update GPS readout (never show a dummy location)
            if (hasGpsFix) {
                val zoneText = if (inSafeZone) {
                    "Inside Safe Zone"
                } else if (distance < Float.MAX_VALUE) {
                    "Outside: ${"%.0f".format(distance)}m"
                } else {
                    "Safe Zone not set"
                }
                binding.tvCurrentGpsDisplay.text =
                    "Current GPS: ${"%.5f".format(lat)}, ${"%.5f".format(lon)} ($zoneText)"
                binding.tvCurrentGpsDisplay.setTextColor(
                    ContextCompat.getColor(
                        this@MainActivity,
                        if (inSafeZone) R.color.safe_green else R.color.warning_amber
                    )
                )
            } else {
                binding.tvCurrentGpsDisplay.text = "Current GPS: acquiring fix…"
                binding.tvCurrentGpsDisplay.setTextColor(
                    ContextCompat.getColor(this@MainActivity, R.color.text_muted)
                )
            }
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
        val hasHeartRateSensor = getSystemService(SensorManager::class.java)
            ?.getDefaultSensor(Sensor.TYPE_HEART_RATE) != null
        val permissions = if (hasHeartRateSensor) requiredPermissions + Manifest.permission.BODY_SENSORS
            else requiredPermissions
        val missingPermissions = permissions.filter {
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
        binding.etSafeLat.setText(if (prefs.hasConfiguredSafeZone) prefs.safeLatitude.toString() else "")
        binding.etSafeLon.setText(if (prefs.hasConfiguredSafeZone) prefs.safeLongitude.toString() else "")
        binding.etSafeRadius.setText(prefs.safeRadiusMeters.toInt().toString())
        binding.etThreshold.setText(prefs.gforceThreshold.toString())
        binding.etHrThreshold.setText(prefs.hrThresholdBpm.toString())
        binding.etExtremeThreshold.setText(prefs.extremeThreshold.toString())
        binding.etHrDuration.setText(prefs.hrDurationSec.toString())

        val fakeHr = prefs.fakeTestHrBpm.coerceIn(50, 180)
        binding.seekFakeHr.progress = fakeHr - 50
        updateFakeHrLabel(fakeHr)
    }

    private fun updateFakeHrLabel(bpm: Int) {
        val hrThresh = binding.etHrThreshold.text.toString().toFloatOrNull() ?: prefs.hrThresholdBpm
        val isHigh = bpm >= hrThresh
        binding.tvFakeHrLabel.text = "Fake Test Heart Rate: $bpm BPM (${if (isHigh) "ELEVATED / CRITICAL" else "NORMAL"})"
        binding.tvFakeHrLabel.setTextColor(
            ContextCompat.getColor(this, if (isHigh) R.color.hr_rose else R.color.safe_green)
        )
    }

    private fun updateConnectionChip(connected: Boolean) {
        binding.chipConnection.text = if (connected) "CONNECTED" else "OFFLINE"
        val color = ContextCompat.getColor(this, if (connected) R.color.safe_green else R.color.text_muted)
        binding.chipConnection.setTextColor(color)
        binding.chipConnection.chipStrokeColor = android.content.res.ColorStateList.valueOf(color)
    }

    private fun setupListeners() {
        // Save & Test Server Connection
        binding.btnSaveAndTest.setOnClickListener {
            saveAllSettings()
            testServerConnection()
        }

        // Sync Thresholds
        binding.btnSyncThresholds.setOnClickListener {
            if (saveThresholds()) {
                saveAllSettings()
                syncThresholdsToServer()
            }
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

        // Use Current GPS for Safe Zone
        binding.btnSetCurrentGps.setOnClickListener {
            acquireCurrentLocationForSafeZone()
        }

        // Start / Stop Foreground Service
        binding.btnToggleService.setOnClickListener {
            toggleBackgroundService()
        }

        // Fake Heart Rate SeekBar (50..180 BPM)
        binding.seekFakeHr.setOnSeekBarChangeListener(object : SeekBar.OnSeekBarChangeListener {
            override fun onProgressChanged(seekBar: SeekBar?, progress: Int, fromUser: Boolean) {
                val bpm = 50 + progress
                prefs.fakeTestHrBpm = bpm
                updateFakeHrLabel(bpm)
            }
            override fun onStartTrackingTouch(seekBar: SeekBar?) {}
            override fun onStopTrackingTouch(seekBar: SeekBar?) {}
        })

        binding.btnFakeHrNormal.setOnClickListener {
            binding.seekFakeHr.progress = 72 - 50
            prefs.fakeTestHrBpm = 72
            updateFakeHrLabel(72)
        }

        binding.btnFakeHrHigh.setOnClickListener {
            binding.seekFakeHr.progress = 150 - 50
            prefs.fakeTestHrBpm = 150
            updateFakeHrLabel(150)
        }

        // Test Mode Buttons
        binding.btnTestEmergency.setOnClickListener {
            triggerSimulatedFall(isInsideSafeZone = false)
        }

        binding.btnTestSafeFall.setOnClickListener {
            triggerSimulatedFall(isInsideSafeZone = true)
        }

        binding.btnDirectSos.setOnClickListener {
            triggerDirectSos()
        }
    }

    private fun testServerConnection() {
        val url = prefs.getHealthCheckUrl()
        binding.tvConnectionDiag.text = "Testing connection to $url…"
        binding.tvConnectionDiag.setTextColor(ContextCompat.getColor(this, R.color.warning_amber))

        val req = Request.Builder().url(url).get().build()
        httpClient.newCall(req).enqueue(object : Callback {
            override fun onFailure(call: Call, e: IOException) {
                runOnUiThread {
                    updateConnectionChip(false)
                    binding.tvConnectionDiag.text =
                        "❌ Failed: ${e.message}. Ensure same Wi-Fi & port ${prefs.serverPort} open on openSUSE."
                    binding.tvConnectionDiag.setTextColor(ContextCompat.getColor(this@MainActivity, R.color.emergency_red))
                }
            }

            override fun onResponse(call: Call, response: Response) {
                val body = response.body?.string() ?: ""
                runOnUiThread {
                    if (response.isSuccessful) {
                        val json = gson.fromJson(body, JsonObject::class.java)
                        val scenario = json.get("active_hr_scenario")?.asString ?: "OK"
                        updateConnectionChip(true)
                        binding.tvConnectionDiag.text =
                            "✅ Connected to openSUSE Host (${prefs.serverIp}:${prefs.serverPort}) • Dataset: $scenario"
                        binding.tvConnectionDiag.setTextColor(ContextCompat.getColor(this@MainActivity, R.color.safe_green))
                        Toast.makeText(this@MainActivity, "Connected to openSUSE Host!", Toast.LENGTH_SHORT).show()
                    } else {
                        updateConnectionChip(false)
                        binding.tvConnectionDiag.text = "⚠️ Server returned HTTP ${response.code}"
                        binding.tvConnectionDiag.setTextColor(ContextCompat.getColor(this@MainActivity, R.color.warning_amber))
                    }
                }
            }
        })
    }

    private fun syncThresholdsToServer() {
        val url = prefs.getThresholdConfigUrl()
        val payload = gson.toJson(mapOf(
            "impact_threshold" to prefs.gforceThreshold,
            "extreme_impact_threshold" to prefs.extremeThreshold,
            "hr_threshold_bpm" to prefs.hrThresholdBpm,
            "hr_duration_sec" to prefs.hrDurationSec
        ))
        val req = Request.Builder()
            .url(url)
            .post(payload.toRequestBody("application/json".toMediaType()))
            .build()

        httpClient.newCall(req).enqueue(object : Callback {
            override fun onFailure(call: Call, e: IOException) {
                runOnUiThread {
                    Toast.makeText(this@MainActivity, "Saved locally (host unreachable: ${e.message})", Toast.LENGTH_SHORT).show()
                }
            }

            override fun onResponse(call: Call, response: Response) {
                val message = response.use {
                    if (it.isSuccessful) "Thresholds synced" else "Host rejected threshold update (${it.code})"
                }
                runOnUiThread {
                    Toast.makeText(this@MainActivity, message, Toast.LENGTH_SHORT).show()
                }
            }
        })
    }

    private fun acquireCurrentLocationForSafeZone() {
        try {
            val fusedClient = LocationServices.getFusedLocationProviderClient(this)
            fusedClient.getCurrentLocation(Priority.PRIORITY_HIGH_ACCURACY, null)
                .addOnSuccessListener { location ->
                    if (location != null) {
                        applySafeZoneLocation(location.latitude, location.longitude)
                    } else {
                        acquireLastKnownLocationForSafeZone()
                    }
                }
                .addOnFailureListener { acquireLastKnownLocationForSafeZone() }
        } catch (e: SecurityException) {
            Toast.makeText(this, "Location permission required.", Toast.LENGTH_SHORT).show()
        }
    }

    private fun acquireLastKnownLocationForSafeZone() {
        try {
            val fusedClient = LocationServices.getFusedLocationProviderClient(this)
            fusedClient.lastLocation.addOnSuccessListener { location ->
                if (location != null) {
                    applySafeZoneLocation(location.latitude, location.longitude)
                } else {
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
        Toast.makeText(this, "Safe Zone updated: ${"%.5f".format(lat)}, ${"%.5f".format(lon)}", Toast.LENGTH_SHORT).show()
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
            binding.btnToggleService.setBackgroundColor(ContextCompat.getColor(this, R.color.surface_card))
            binding.tvSystemStatus.text = "Active — Streaming to ${prefs.serverIp}:${prefs.serverPort}"
            binding.tvSystemStatus.setTextColor(ContextCompat.getColor(this, R.color.safe_green))
        } else {
            serviceIntent.action = SensorMonitorService.ACTION_STOP_SERVICE
            startService(serviceIntent)
            isServiceRunning = false
            binding.btnToggleService.text = getString(R.string.start_service)
            binding.btnToggleService.setBackgroundColor(ContextCompat.getColor(this, R.color.primary))
            binding.tvSystemStatus.text = "Status: Idle (Service Stopped)"
            binding.tvSystemStatus.setTextColor(ContextCompat.getColor(this, R.color.text_muted))
            updateConnectionChip(false)
        }
    }

    private fun triggerSimulatedFall(isInsideSafeZone: Boolean) {
        saveAllSettings()
        val fakeHr = (50 + binding.seekFakeHr.progress).toFloat()

        val simulatedImpact = SensorMonitorService.SIMULATED_FALL_MPS2
        val serviceIntent = Intent(this, SensorMonitorService::class.java).apply {
            action = SensorMonitorService.ACTION_SIMULATE_WITH_HR
            putExtra(SensorMonitorService.EXTRA_FAKE_HR, fakeHr)
            putExtra(SensorMonitorService.EXTRA_FORCE_SAFE_ZONE, isInsideSafeZone)
            putExtra(SensorMonitorService.EXTRA_GFORCE, simulatedImpact)
        }

        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            startForegroundService(serviceIntent)
        } else {
            startService(serviceIntent)
        }

        isServiceRunning = true
        binding.btnToggleService.text = getString(R.string.stop_service)
        binding.tvSystemStatus.text = "Sent Fall ($simulatedImpact m/s²) + Fake HR (${fakeHr.toInt()} BPM) to Reasoning Agent"

        Toast.makeText(
            this,
            "Dispatched Fall + ${fakeHr.toInt()} BPM to openSUSE Reasoning Agent",
            Toast.LENGTH_SHORT
        ).show()
    }

    private fun triggerDirectSos() {
        saveAllSettings()
        val fakeHr = (50 + binding.seekFakeHr.progress).toFloat()
        val serviceIntent = Intent(this, SensorMonitorService::class.java).apply {
            action = SensorMonitorService.ACTION_DIRECT_SOS
            putExtra(SensorMonitorService.EXTRA_FAKE_HR, fakeHr)
        }
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            startForegroundService(serviceIntent)
        } else {
            startService(serviceIntent)
        }
        isServiceRunning = true
        binding.btnToggleService.text = getString(R.string.stop_service)
    }

    private fun saveAllSettings() {
        prefs.serverIp = binding.etServerIp.text.toString().trim()
        prefs.serverPort = binding.etServerPort.text.toString().toIntOrNull() ?: 8000
        prefs.isSafeZoneEnabled = binding.switchSafeZone.isChecked
        // Blank fields clear the safe zone instead of injecting a dummy location.
        val latText = binding.etSafeLat.text.toString().trim()
        val lonText = binding.etSafeLon.text.toString().trim()
        prefs.safeLatitude = if (latText.isEmpty()) Double.NaN else (latText.toDoubleOrNull() ?: prefs.safeLatitude)
        prefs.safeLongitude = if (lonText.isEmpty()) Double.NaN else (lonText.toDoubleOrNull() ?: prefs.safeLongitude)
        prefs.safeRadiusMeters = binding.etSafeRadius.text.toString().toFloatOrNull() ?: PreferencesManager.DEFAULT_SAFE_RADIUS
    }

    private fun saveThresholds(): Boolean {
        val impact = binding.etThreshold.text.toString().toFloatOrNull()
        val extreme = binding.etExtremeThreshold.text.toString().toFloatOrNull()
        val bpm = binding.etHrThreshold.text.toString().toFloatOrNull()
        val duration = binding.etHrDuration.text.toString().toFloatOrNull()
        if (impact == null || !impact.isFinite() || impact <= 0f) {
            binding.etThreshold.error = "Enter a positive impact threshold"
            return false
        }
        if (extreme == null || !extreme.isFinite() || extreme <= impact) {
            binding.etExtremeThreshold.error = "Must exceed the ordinary impact threshold"
            return false
        }
        if (bpm == null || !bpm.isFinite() || bpm <= 0f) {
            binding.etHrThreshold.error = "Enter a positive BPM threshold"
            return false
        }
        if (duration == null || duration !in 5f..10f) {
            binding.etHrDuration.error = "Enter 5 to 10 seconds"
            return false
        }
        prefs.gforceThreshold = impact
        prefs.extremeThreshold = extreme
        prefs.hrThresholdBpm = bpm
        prefs.hrDurationSec = duration
        return true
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
