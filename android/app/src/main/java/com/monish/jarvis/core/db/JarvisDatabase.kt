package com.monish.jarvis.core.db

import android.content.Context
import androidx.room.Dao
import androidx.room.Database
import androidx.room.Entity
import androidx.room.Insert
import androidx.room.OnConflictStrategy
import androidx.room.PrimaryKey
import androidx.room.Query
import androidx.room.Room
import androidx.room.RoomDatabase

@Entity(tableName = "pending_results")
data class PendingResult(
    @PrimaryKey val commandId: String,
    val payload: String,
    val createdAt: Long,
)

@Entity(tableName = "executed_commands")
data class ExecutedCommand(
    @PrimaryKey val commandId: String,
    val at: Long,
)

@Entity(tableName = "task_snapshots")
data class TaskSnapshot(
    @PrimaryKey val taskId: String,
    val title: String,
    val status: String,
    val progress: Int,
    val updatedAt: Long,
)

@Dao
interface JarvisDao {
    @Query("SELECT COUNT(*) FROM executed_commands WHERE commandId = :commandId")
    suspend fun executed(commandId: String): Int

    @Insert(onConflict = OnConflictStrategy.REPLACE)
    suspend fun markExecuted(item: ExecutedCommand)

    @Insert(onConflict = OnConflictStrategy.REPLACE)
    suspend fun savePending(item: PendingResult)

    @Query("SELECT * FROM pending_results WHERE commandId = :commandId")
    suspend fun pending(commandId: String): PendingResult?

    @Query("SELECT * FROM pending_results ORDER BY createdAt ASC")
    suspend fun allPending(): List<PendingResult>

    @Query("DELETE FROM pending_results WHERE commandId = :commandId")
    suspend fun clearPending(commandId: String)

    @Insert(onConflict = OnConflictStrategy.REPLACE)
    suspend fun saveTasks(items: List<TaskSnapshot>)

    @Query("SELECT * FROM task_snapshots ORDER BY updatedAt DESC LIMIT 50")
    suspend fun tasks(): List<TaskSnapshot>

    @Query("DELETE FROM executed_commands")
    suspend fun clearExecuted()

    @Query("DELETE FROM pending_results")
    suspend fun clearPendingAll()

    @Query("DELETE FROM task_snapshots")
    suspend fun clearTasks()
}

@Database(
    entities = [PendingResult::class, ExecutedCommand::class, TaskSnapshot::class],
    version = 1,
    exportSchema = false,
)
abstract class JarvisDatabase : RoomDatabase() {
    abstract fun dao(): JarvisDao

    companion object {
        @Volatile
        private var instance: JarvisDatabase? = null

        fun get(context: Context): JarvisDatabase =
            instance ?: synchronized(this) {
                instance ?: Room.databaseBuilder(
                    context.applicationContext,
                    JarvisDatabase::class.java,
                    "jarvis.db",
                ).fallbackToDestructiveMigration().build().also { instance = it }
            }
    }
}
