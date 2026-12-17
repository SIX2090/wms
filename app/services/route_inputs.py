"""尚未归入单据模型的表单、旧终端和报告参数。只管结构，不改变业务校验或精度。"""
from typing import Annotated, Any

from flask import request
from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, InstanceOf, StrictFloat, StrictInt, StrictStr
from werkzeug.datastructures import FileStorage

from request_input import EmptyActionInput, json_object_body


def _legacy_blank(value):
    return None if value == '' else value


def _identifier(value):
    # 保留空值交给既有的业务错误提示，拒绝布尔、负数、小数和溢出。
    if value in (None, ''):
        return None
    if type(value) is int or (isinstance(value, str) and value.strip().isascii()
                             and value.strip().isdigit()):
        return int(value)
    raise ValueError('invalid identifier')


Identifier = Annotated[int | None, Field(ge=0, lt=2 ** 63), BeforeValidator(_identifier)]
LegacyNumber = StrictInt | StrictFloat | StrictStr | None
OptionalDays = Annotated[int | None, BeforeValidator(_legacy_blank)]


class CommandForm(BaseModel):
    """动作由 URL 确定，表单只承载防重和 CSRF 字段。"""

    model_config = ConfigDict(extra='forbid')
    csrf_token: str | None = None
    idempotency_key: str | None = None
    request_id: str | None = None


def validate_command_body():
    if request.is_json:
        return EmptyActionInput.model_validate(json_object_body())
    if request.files or (not request.form and request.get_data()):
        raise ValueError('unexpected body')
    return CommandForm.model_validate(request.form.to_dict())


class UploadInput(BaseModel):
    file: InstanceOf[FileStorage] | None = None
    business_type: str = ''
    dry_run: str = ''
    preview: str = ''
    confirm_create_materials: str = ''
    strict_unknown_material_check: str = ''


def read_upload_input():
    """拒绝多文件歧义，文件大小/扩展名/行数仍由原有导入规则判定。"""
    files = request.files.getlist('file')
    if len(files) > 1:
        raise ValueError('expected one file')
    return UploadInput.model_validate({
        **request.form.to_dict(), 'business_type': request.args.get('business_type', ''),
        'file': files[0] if files else None,
    })


class TemplateUploadInput(BaseModel):
    name: str = ''
    target_type: str = ''
    target_code: str = ''
    is_default: str = ''
    excel_file: InstanceOf[FileStorage] | None = None


class CloseOrderInput(BaseModel):
    reason: str | None = None


class SearchStockInput(BaseModel):
    keyword: str = ''
    warehouse_id: str | None = None
    warehouse: str | None = None
    limit: str = '100'


class OutboundLineForm(BaseModel):
    material_code: str = ''
    code: str = ''
    quantity: str | None = None
    price: str | None = None
    remark: str = ''
    contract_no: str | None = None
    project_name: str | None = None
    contract_id: str | None = None
    copy_source_item_id: str | None = None


class MobileOutboundInput(BaseModel):
    # 旧手持端允许顶层单行、items、多种扫码凭证和供应商自定义字段，保留原始载荷。
    business_type: str | None = None
    type: str | None = None
    contract_no: str | None = None
    warehouse: str | None = None
    fallback_reason: str | None = None
    fallback_detail: str | None = None
    picker: str | None = None
    remark: str | None = None
    purpose: str | None = None
    items: list[dict[str, Any]] | None = None


class QuickIssueLine(BaseModel):
    material_id: Identifier = None
    quantity: LegacyNumber = None


class QuickIssueInput(BaseModel):
    order_id: Identifier = None
    items: list[QuickIssueLine] = Field(default_factory=list)
    location: str | None = None


class QuickReceiveInput(BaseModel):
    order_id: Identifier = None
    material_id: Identifier = None
    quantity: LegacyNumber = None
    scrap_qty: LegacyNumber = None
    scrap_quantity: LegacyNumber = None
    price: LegacyNumber = None
    location: str | None = None


class InventoryReportInput(BaseModel):
    days: OptionalDays = None
    coverage_days: OptionalDays = None
    warehouse_id: Identifier = None


class LocationInput(BaseModel):
    material_id: Identifier = None
    warehouse_id: Identifier = None
    warehouse: str | None = None


class DocumentJobFeedbackInput(BaseModel):
    rating: str = ''
    error_type: str = ''
    note: str = ''


class MaterialAliasInput(BaseModel):
    alias: str = ''
    material_id: str | None = None


class DocumentConfirmationInput(BaseModel):
    # 表单行使用动态键，逐项校验继续由原业务处理，行数不能超出当前会话的单据。
    row_count: int = Field(0, ge=0)
    confirm_new_arrival: str | None = None
    customer: str | None = None
    inbound_business_type: str | None = None


class OcrFormInput(BaseModel):
    document_type: str = 'auto'
    remarks: str = ''
    image: InstanceOf[FileStorage]


class FieldFeedbackInput(BaseModel):
    evidence_fields: list[dict[str, Any]] | None = None
    corrections: dict[str, Any] | None = None
    document_job_id: StrictInt | StrictStr | None = None
    model: str | None = None
    prompt_hash: str | None = None
    schema_version: str | None = None
    source: str | None = None
