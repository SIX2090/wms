"""发货登记按明确的承运商别名和完整运单号识别同一趟运输。"""
from db import db
from models import SalesShipment


KYE_NAMES = ('跨越速运', '跨越', '跨越物流')
HLL_NAMES = ('货拉拉', '货拉拉企业版')

# SQLite 默认 trim 只处理半角空格。按表单 strip 的口径兼容历史空白。
_SPACES = (' \t\n\r\v\f\x1c\x1d\x1e\x1f\x85\xa0\u1680\u2000\u2001\u2002\u2003\u2004\u2005'
           '\u2006\u2007\u2008\u2009\u200a\u2028\u2029\u202f\u205f\u3000')


def _carrier_name(value):
    for names in (KYE_NAMES, HLL_NAMES):
        if (value or '').strip() in names:
            return names[0]
    return value


def _shipment_number():
    return db.func.upper(db.func.trim(SalesShipment.waybill, _SPACES))


def _carrier_shipments(names):
    return SalesShipment.query.filter(db.func.trim(SalesShipment.carrier, _SPACES).in_(names),
                                      SalesShipment.waybill.isnot(None))
