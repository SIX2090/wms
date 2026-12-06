package com.factory.wms.ui.util

import android.content.ContentResolver
import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.net.Uri
import android.provider.OpenableColumns
import android.util.Base64
import java.io.ByteArrayOutputStream
import java.io.InputStream

/**
 * 媒体与附件安全读取工具（MOB-AUD-04）：
 * 1. 两阶段 inJustDecodeBounds + inSampleSize 降采样解码并释放原图，避免低内存手持机 OOM；
 * 2. 附件流式限长读取，严格拦截超过上限（默认 8MB）的文件。
 */
internal object MediaAttachmentHelper {

    const val MAX_ATTACHMENT_BYTES: Long = 8L * 1024L * 1024L
    const val DEFAULT_MAX_IMAGE_SIDE: Int = 1024

    fun calculateInSampleSize(width: Int, height: Int, maxSide: Int = DEFAULT_MAX_IMAGE_SIDE): Int {
        if (width <= 0 || height <= 0 || maxSide <= 0) return 1
        var sample = 1
        val longest = maxOf(width, height)
        while (longest / (sample * 2) >= maxSide) {
            sample *= 2
        }
        return sample
    }

    /**
     * 安全读取受限长度字节流；超出 maxBytes 返回 null（避免一次性 OOM）。
     */
    fun readBoundedBytes(stream: InputStream, maxBytes: Long = MAX_ATTACHMENT_BYTES): ByteArray? {
        if (maxBytes <= 0L) return null
        val output = ByteArrayOutputStream()
        val buffer = ByteArray(16 * 1024)
        var total = 0L
        while (true) {
            val read = stream.read(buffer)
            if (read < 0) break
            total += read
            if (total > maxBytes) return null
            output.write(buffer, 0, read)
        }
        return output.toByteArray()
    }

    /** 查询 ContentResolver 文件大小；不可用时返回 null（仍由 readBoundedBytes 兜底）。 */
    fun queryUriSize(contentResolver: ContentResolver, uri: Uri): Long? = runCatching {
        contentResolver.query(uri, arrayOf(OpenableColumns.SIZE), null, null, null)?.use { cursor ->
            val idx = cursor.getColumnIndex(OpenableColumns.SIZE)
            if (idx >= 0 && cursor.moveToFirst() && !cursor.isNull(idx)) cursor.getLong(idx) else null
        }
    }.getOrNull()

    /**
     * 两阶段降采样解码图片并压缩为 JPEG Base64（最长边 ≤ maxSide，默认 1024px，质量 70%）。
     */
    fun decodeUriToCompressedBase64(
        contentResolver: ContentResolver,
        uri: Uri,
        maxSide: Int = DEFAULT_MAX_IMAGE_SIDE,
        jpegQuality: Int = 70
    ): String? {
        val bounds = BitmapFactory.Options().apply { inJustDecodeBounds = true }
        contentResolver.openInputStream(uri)?.use { input ->
            BitmapFactory.decodeStream(input, null, bounds)
        } ?: return null
        if (bounds.outWidth <= 0 || bounds.outHeight <= 0) return null

        val decodeOpts = BitmapFactory.Options().apply {
            inSampleSize = calculateInSampleSize(bounds.outWidth, bounds.outHeight, maxSide)
        }
        val sampled = contentResolver.openInputStream(uri)?.use { input ->
            BitmapFactory.decodeStream(input, null, decodeOpts)
        } ?: return null

        var scaled: Bitmap = sampled
        return try {
            if (sampled.width > maxSide || sampled.height > maxSide) {
                val scale = maxSide.toFloat() / maxOf(sampled.width, sampled.height)
                scaled = Bitmap.createScaledBitmap(
                    sampled,
                    (sampled.width * scale).toInt().coerceAtLeast(1),
                    (sampled.height * scale).toInt().coerceAtLeast(1),
                    true
                )
            }
            val baos = ByteArrayOutputStream()
            scaled.compress(Bitmap.CompressFormat.JPEG, jpegQuality, baos)
            Base64.encodeToString(baos.toByteArray(), Base64.NO_WRAP)
        } finally {
            if (scaled !== sampled && !scaled.isRecycled) scaled.recycle()
            if (!sampled.isRecycled) sampled.recycle()
        }
    }
}
