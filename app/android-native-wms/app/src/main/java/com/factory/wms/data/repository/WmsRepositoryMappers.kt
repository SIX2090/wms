package com.factory.wms.data.repository

import com.factory.wms.data.local.MaterialEntity
import com.factory.wms.data.model.MaterialDto

/** 物料 DTO 与本地 Room 缓存实体的双向映射，自 WmsRepository.kt 抽离以降低仓储主类体量。 */
internal fun MaterialDto.toEntity(): MaterialEntity = MaterialEntity(
    code = code ?: "",
    name = name,
    spec = spec,
    unit = unit,
    stock = stock,
    price = price,
    category = category,
    supplier = supplier,
    minStock = minStock,
    reorderPoint = reorderPoint
)

internal fun MaterialEntity.toDto(): MaterialDto = MaterialDto(
    id = null,
    code = code,
    name = name,
    brand = null,
    spec = spec,
    unit = unit,
    category = category,
    supplier = supplier,
    stock = stock,
    price = price,
    minStock = minStock,
    reorderPoint = reorderPoint
)
