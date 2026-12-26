"""Run the real booking controller with synthetic form values and no external requests."""
import subprocess
from pathlib import Path


def test_kye_booking_correct_one_field():
    subprocess.run(['node', '-e', r"""
const assert = require('node:assert/strict');
let focused, select, shown = 0;
const controls = {};
function input(value = '') {
    return {
        value, dataset:{}, selectedOptions:[{textContent:value}],
        querySelector:()=>({}), querySelectorAll:()=>[],
        focus(){ focused = this; }, after(message){ this.error = message; },
        setCustomValidity(text){ this.validationMessage = text; },
        reportValidity(){ this.focus(); },
        setAttribute(){}, removeAttribute(){}, remove(){},
        showModal(){ this.open = true; shown++; }, close(){ this.open = false; }
    };
}
const data = {
    sender:'张三', sender_phone:'13800000001', origin:'甲路一号',
    contact_name:'司机联系甲', contact_phone:'0752-1234567-12',
    recipient:'李四', phone:'139 0000 0002', destination:'乙路二号',
    order_name:'', order_mobile:'', driver_remark:'取件前联系', customer:'同一客户',
    pickup:'2099-01-01T12:00', goods:'货品', packages:'2', payment:'月结', service:'20',
    receipt:'10', receipt_count:'1', provider:'20', insured:'', insurance_value:'',
    weight:'2.35', volume:'0.05', split:''
};
const f = Object.fromEntries(Object.entries(data).map(([name,value])=>[name,input(value)]));
const form = controls.kyeBooking = Object.assign(input(),{elements:f,dataset:{existing:'0'}});
const review = controls.reviewBooking = input();
global.document = {getElementById:id=>controls[id] ??= input(), createElement:()=>input()};
global.window = {initShipmentSources:(_,cb)=>{select=cb;}, addEventListener(){}};
global.FormData = class {
    get(key){return f[key].value;}
    getAll(key){return [];}
};
require('./app/static/js/pages/kye-booking.js');
select([{customer:data.customer,number:'N1',source_id:1,destination:'档案地址',contact_hint:'档案联系人'}]);
assert.equal(f.destination.value,data.destination);
assert.equal(f.recipient.value,data.recipient);
assert.equal(f.phone.value,data.phone);
const values = () => Object.fromEntries(Object.entries(f).map(([key,el])=>[key,el.value]));
const original = values();
const submit = () => form.onsubmit({preventDefault(){}});
for(const [name,wrong,label] of [
    ['sender_phone','abcdef','寄件电话'],['phone','123456','收件电话'],
    ['contact_phone','123456','取货联系电话'],['recipient','   ','收件人'],
    ['destination','   ','收货地址'],['goods','   ','货物名称'],
    ['weight','100000000','重量'],['volume','100000000','体积']
]) {
    focused = null;
    f[name].value = wrong;
    const before = shown;
    submit();
    assert.equal(shown,before,name+' must be corrected before confirmation');
    assert.equal(focused,f[name]);
    assert.ok((f[name].error?.textContent || f[name].validationMessage || '').includes(label));
    f[name].value = original[name];
    form.oninput({target:f[name]});
    submit();
    assert.equal(shown,before+1);
    assert.deepEqual(values(),original);
    review.close();
}
f.weight.value = f.volume.value = '99999999.99';
f.packages.value = '3000';
submit();
assert.equal(review.open, true);
"""], cwd=Path(__file__).resolve().parents[1], check=True)
