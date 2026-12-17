"""Shared input contract for the print-template editor and workbook engine."""
from pydantic import BaseModel, Field, field_validator


class _PageSetupModel(BaseModel):
    size: str = 'A4'
    orient: str = 'portrait'
    w: float = Field(default=210, ge=20, le=1200, allow_inf_nan=False)
    h: float = Field(default=297, ge=20, le=1200, allow_inf_nan=False)
    mt: float = Field(default=12, ge=0, le=200, allow_inf_nan=False)
    mb: float = Field(default=12, ge=0, le=200, allow_inf_nan=False)
    ml: float = Field(default=12, ge=0, le=200, allow_inf_nan=False)
    mr: float = Field(default=12, ge=0, le=200, allow_inf_nan=False)
    scale: int = Field(default=100, ge=30, le=200)

    @field_validator('size')
    @classmethod
    def validate_size(cls, value):
        if value not in ('A4', 'A5', 'B5', 'custom'):
            raise ValueError('纸张大小无效')
        return value

    @field_validator('orient')
    @classmethod
    def validate_orientation(cls, value):
        if value not in ('portrait', 'landscape'):
            raise ValueError('纸张方向无效')
        return value
