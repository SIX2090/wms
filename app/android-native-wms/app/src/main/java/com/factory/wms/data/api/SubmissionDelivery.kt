package com.factory.wms.data.api

/** Attached only to the writing request, after connection and session checks. */
class SubmissionDelivery internal constructor() {
    @Volatile internal var mayHaveReachedServer = false
    internal var rememberDispatch: (() -> Unit)? = null

    internal fun beforeNetworkWrite() {
        if (!mayHaveReachedServer) {
            rememberDispatch?.invoke()
            mayHaveReachedServer = true
        }
    }
}
