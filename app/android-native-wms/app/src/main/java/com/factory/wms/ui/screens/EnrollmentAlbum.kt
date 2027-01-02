package com.factory.wms.ui.screens

import android.content.Context
import android.graphics.Bitmap
import android.net.Uri
import com.google.mlkit.vision.barcode.BarcodeScanning
import com.google.mlkit.vision.barcode.BarcodeScanner
import com.google.mlkit.vision.common.InputImage
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.suspendCancellableCoroutine
import kotlinx.coroutines.withContext
import kotlin.math.abs

private suspend fun BarcodeScanner.codes(image: InputImage): List<String> =
    suspendCancellableCoroutine { continuation ->
        process(image).addOnCompleteListener { task ->
            if (task.isSuccessful) {
                continuation.resumeWith(Result.success(task.result.mapNotNull { it.rawValue }.filter { it.isNotBlank() }))
            } else continuation.resumeWith(Result.failure(task.exception ?: IllegalStateException("无法识别图片")))
        }
    }

// 只对横竖两个方向都密集交错的位置放大，避免放大整张包装照片。
private fun smallCodeCenters(bitmap: Bitmap): List<Pair<Int, Int>> {
    val ratio = minOf(1f, 2048f / maxOf(bitmap.width, bitmap.height))
    val w = (bitmap.width * ratio).toInt()
    val h = (bitmap.height * ratio).toInt()
    if (minOf(w, h) < 96) return emptyList()
    val sample = Bitmap.createScaledBitmap(bitmap, w, h, true)
    val pixels = IntArray(w * h)
    sample.getPixels(pixels, 0, w, 0, 0, w, h)
    if (sample !== bitmap) sample.recycle()
    fun level(index: Int) = (pixels[index] shr 8) and 255
    val cells = mutableListOf<Triple<Int, Int, Int>>()
    for (y in 24 until h - 24 step 16) for (x in 24 until w - 24 step 16) {
        var across = 0
        var down = 0
        for (j in y - 24 until y + 24 step 2) for (i in x - 24 until x + 24 step 2) {
            val p = j * w + i
            if (abs(level(p) - level(p + 1)) > 54) across++
            if (abs(level(p) - level(p + w)) > 54) down++
        }
        if (minOf(across, down) >= 44) cells.add(Triple(x, y, minOf(across, down)))
    }
    val centers = mutableListOf<Pair<Int, Int>>()
    for ((x, y) in cells.sortedByDescending { it.third }) {
        if (centers.none { abs(it.first - x) <= 56 && abs(it.second - y) <= 56 }) centers.add(x to y)
        if (centers.size >= 5) break
    }
    return centers.map { (x, y) -> (x / ratio).toInt() to (y / ratio).toInt() }
}

// 压缩图先整图放大，避免分区裁断 ITF-14。大图保留原分区策略。
internal suspend fun scanLabelRegions(bitmap: Bitmap, scan: suspend (Bitmap) -> Unit) {
    if (minOf(bitmap.width, bitmap.height) < 4) return
    suspend fun readTile(x: Int, y: Int, width: Int, height: Int, scale: Float) {
        val region = Bitmap.createBitmap(bitmap, x, y, width, height)
        val tile = Bitmap.createScaledBitmap(region, maxOf(1, (width * scale).toInt()), maxOf(1, (height * scale).toInt()), true)
        try {
            scan(tile)
        } finally {
            if (tile !== region) tile.recycle()
            if (region !== bitmap) region.recycle()
        }
    }
    if (maxOf(bitmap.width, bitmap.height) < 720) {
        readTile(0, 0, bitmap.width, bitmap.height, 2f)
    } else {
        val w = bitmap.width * 3 / 5
        val h = bitmap.height * 3 / 5
        val factor = minOf(2f, 2048f / maxOf(w, h))
        val dx = bitmap.width - w
        val dy = bitmap.height - h
        for (x in listOf(0, dx)) for (y in listOf(0, dy)) readTile(x, y, w, h, factor)
        readTile(dx / 2, dy / 2, w, h, factor)
    }
    for ((cx, cy) in smallCodeCenters(bitmap)) {
        readTile((cx - 48).coerceIn(0, bitmap.width - 96), (cy - 48).coerceIn(0, bitmap.height - 96), 96, 96, 8f)
    }
}

// 原图和局部结果一起去重，保留厂家二维码中的空格与分隔符。限制单次放大内存。
internal suspend fun readEnrollmentCodes(context: Context, uri: Uri) = withContext(Dispatchers.IO) {
    val image = InputImage.fromFilePath(context, uri)
    val scanner = BarcodeScanning.getClient()
    try {
        val hits = scanner.codes(image).toMutableSet()
        val bitmap = image.bitmapInternal
        if (bitmap != null) {
            scanLabelRegions(bitmap) { tile ->
                hits.addAll(scanner.codes(InputImage.fromBitmap(tile, image.rotationDegrees)))
            }
        }
        hits.toList()
    } finally {
        scanner.close()
    }
}
