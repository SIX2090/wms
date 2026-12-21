package com.factory.wms.data.api

import com.google.gson.Gson

/**
 * Shared Gson instance across the Android client to avoid repeated reflection/allocator setup
 * and keep serialization behavior consistent.
 */
internal object WmsGson {
    val instance: Gson = Gson()
}
