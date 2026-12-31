"""Validate legacy query/form inputs without changing scanner aliases or their priority."""
from typing import Annotated

from pydantic import BaseModel, Field, StrictInt, StringConstraints

Text = Annotated[str, StringConstraints(pattern=r'^[^\x00]*$')]
Identifier = Annotated[str, StringConstraints(pattern=r'^(?:[0-9]{1,18})?$')]


class MaterialList(BaseModel):
    include_inactive: Text = ''


class MaterialSearch(MaterialList):
    kw: Text = ''
    keyword: Text = ''
    q: Text = ''
    code: Text = ''
    warehouse: Text = ''
    warehouse_id: Identifier = ''
    quantity_only: Text = ''


class MaterialInfo(BaseModel):
    code: Text = ''
    id: Identifier = ''
    warehouse: Text = ''
    check_id: Identifier = ''
    stock_barcode: Text = ''


class InboundSelection(BaseModel):
    ids: list[Annotated[StrictInt, Field(ge=0, lt=10**18)] |
              Annotated[str, StringConstraints(pattern=r'^[0-9]{1,18}$')]] = Field(default_factory=list)
