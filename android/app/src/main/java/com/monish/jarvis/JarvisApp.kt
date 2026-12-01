package com.monish.jarvis

import android.app.Application
import android.content.Context
import com.monish.jarvis.core.db.JarvisDatabase
import com.monish.jarvis.core.network.JarvisApi
import com.monish.jarvis.core.notify.JarvisNotifications
import com.monish.jarvis.core.repo.JarvisRepository
import com.monish.jarvis.core.security.SecureStore
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob

class AppContainer(context: Context) {
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)

    val store = SecureStore(context)
    val notifications = JarvisNotifications(context)
    private val database = JarvisDatabase.get(context)
    private val api = JarvisApi(store)

    val repository = JarvisRepository(store, api, database.dao(), notifications, scope)

    init {
        if (store.paired) repository.start()
    }
}

class JarvisApp : Application() {
    lateinit var container: AppContainer
        private set

    override fun onCreate() {
        super.onCreate()
        container = AppContainer(this)
        container.notifications.ensureChannels()
    }
}
