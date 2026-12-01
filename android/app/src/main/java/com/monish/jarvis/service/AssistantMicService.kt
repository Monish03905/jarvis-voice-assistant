package com.monish.jarvis.service

import android.Manifest
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.media.AudioFormat
import android.media.AudioRecord
import android.media.MediaRecorder
import android.os.IBinder
import android.os.SystemClock
import androidx.core.content.ContextCompat
import com.monish.jarvis.JarvisApp
import com.monish.jarvis.core.notify.JarvisNotifications
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import java.io.ByteArrayOutputStream

/**
 * Foreground microphone service used for press-to-talk voice samples.
 *
 * Recording only happens after the owner taps the microphone in the app; the
 * ongoing notification is always visible while the mic is open, and the
 * service never starts on its own (no hidden listening).
 */
object MicBus {
    sealed interface State {
        data object Idle : State
        data object Recording : State
        data class Ready(val wav: ByteArray) : State
        data class Failed(val message: String) : State
    }

    private val _state = MutableStateFlow<State>(State.Idle)
    val state: StateFlow<State> = _state.asStateFlow()

    internal fun post(state: State) {
        _state.value = state
    }
}

class AssistantMicService : Service() {

    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    private var job: Job? = null
    private lateinit var notifications: JarvisNotifications

    override fun onCreate() {
        super.onCreate()
        notifications = (application as JarvisApp).container.notifications
    }

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        when (intent?.action) {
            ACTION_START -> begin()
            ACTION_STOP -> finish(stopped = true)
        }
        return START_NOT_STICKY
    }

    private fun begin() {
        if (job != null) return
        if (ContextCompat.checkSelfPermission(this, Manifest.permission.RECORD_AUDIO)
            != PackageManager.PERMISSION_GRANTED
        ) {
            MicBus.post(MicBus.State.Failed("Microphone permission is not granted."))
            stopSelf()
            return
        }
        startForeground(
            JarvisNotifications.MIC_NOTIFICATION_ID,
            notifications.micNotification(
                "JARVIS is recording",
                "A short voice sample is being checked. Stop it any time in the app.",
            ),
        )
        MicBus.post(MicBus.State.Recording)
        job = scope.launch {
            val attempt = runCatching { recordWav(SAMPLE_MS) { isActive } }
            val sample = attempt.getOrNull()
            attempt.exceptionOrNull()?.let { error ->
                MicBus.post(MicBus.State.Failed(error.message ?: "Recording failed."))
            }
            if (sample != null) {
                MicBus.post(MicBus.State.Ready(sample))
            } else if (attempt.isSuccess && MicBus.state.value is MicBus.State.Recording) {
                MicBus.post(MicBus.State.Failed("That sample was too short."))
            }
            finish(stopped = false)
        }
    }

    private fun finish(stopped: Boolean) {
        job?.cancel()
        job = null
        if (MicBus.state.value is MicBus.State.Recording) {
            MicBus.post(if (stopped) MicBus.State.Idle else MicBus.State.Failed("Recording ended."))
        }
        stopForeground(STOP_FOREGROUND_REMOVE)
        stopSelf()
    }

    override fun onDestroy() {
        job?.cancel()
        job = null
        if (MicBus.state.value is MicBus.State.Recording) {
            MicBus.post(MicBus.State.Idle)
        }
        scope.cancel()
        super.onDestroy()
    }

    private fun recordWav(durationMs: Int, active: () -> Boolean): ByteArray? {
        val minimum = AudioRecord.getMinBufferSize(SAMPLE_RATE, CHANNEL, ENCODING)
        if (minimum <= 0) return null
        val recorder = AudioRecord(
            MediaRecorder.AudioSource.MIC,
            SAMPLE_RATE,
            CHANNEL,
            ENCODING,
            maxOf(minimum, 4096),
        )
        if (recorder.state != AudioRecord.STATE_INITIALIZED) {
            recorder.release()
            return null
        }
        val pcm = ByteArrayOutputStream()
        val buffer = ByteArray(2048)
        val started = SystemClock.elapsedRealtime()
        try {
            recorder.startRecording()
            while (SystemClock.elapsedRealtime() - started < durationMs && active()) {
                val read = recorder.read(buffer, 0, buffer.size)
                if (read > 0) pcm.write(buffer, 0, read)
            }
        } finally {
            runCatching { recorder.stop() }
            recorder.release()
        }
        val bytes = pcm.toByteArray()
        if (bytes.size < SAMPLE_RATE) return null
        return wav(bytes)
    }

    private fun wav(pcm: ByteArray): ByteArray {
        val out = ByteArrayOutputStream()
        fun le32(value: Int) = byteArrayOf(
            (value and 0xff).toByte(),
            ((value ushr 8) and 0xff).toByte(),
            ((value ushr 16) and 0xff).toByte(),
            ((value ushr 24) and 0xff).toByte(),
        )
        fun le16(value: Int) = byteArrayOf(
            (value and 0xff).toByte(),
            ((value ushr 8) and 0xff).toByte(),
        )
        out.write("RIFF".toByteArray())
        out.write(le32(36 + pcm.size))
        out.write("WAVE".toByteArray())
        out.write("fmt ".toByteArray())
        out.write(le32(16))
        out.write(le16(1))
        out.write(le16(1))
        out.write(le32(SAMPLE_RATE))
        out.write(le32(SAMPLE_RATE * 2))
        out.write(le16(2))
        out.write(le16(16))
        out.write("data".toByteArray())
        out.write(le32(pcm.size))
        out.write(pcm)
        return out.toByteArray()
    }

    companion object {
        private const val ACTION_START = "com.monish.jarvis.action.RECORD"
        private const val ACTION_STOP = "com.monish.jarvis.action.STOP_RECORDING"
        private const val SAMPLE_MS = 3_000
        private const val SAMPLE_RATE = 16_000
        private const val CHANNEL = AudioFormat.CHANNEL_IN_MONO
        private const val ENCODING = AudioFormat.ENCODING_PCM_16BIT

        fun start(context: Context) {
            val intent = Intent(context, AssistantMicService::class.java).setAction(ACTION_START)
            ContextCompat.startForegroundService(context, intent)
        }

        fun stop(context: Context) {
            val intent = Intent(context, AssistantMicService::class.java).setAction(ACTION_STOP)
            runCatching { context.startService(intent) }
        }
    }
}
