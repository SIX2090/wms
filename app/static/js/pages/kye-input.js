// 仅用于本页预填，原文和尺寸不写入地址簿或订单。
window.kyeInput = {
    parse(raw) {
        const text = raw.trim().replace(/[，,；;、\n\r\t]+/g, ' ').replace(/\s+/g, ' ');
        const numbers = [...text.matchAll(/(?<!\d)(?:1[3-9]\d[ -]?\d{4}[ -]?\d{4}|0\d{2,3}-?\d{7,8}(?:-\d{1,6})?)(?!\d)/g)];
        if (numbers.length !== 1) return null;
        const phone = numbers[0][0];
        let address = text.replace(phone, ' ')
            .replace(/(?<!\S)(?:(?:收件|寄件|联系)?(?:手机(?:号)?|电话)|(?:收货|收件|发货|取货|寄件|详细)?地址|(?:收货|发货)信息)(?:\s*[:：]|(?=\s|$))/g, ' ')
            .replace(/\s+/g, ' ').trim();
        const companies = address.split(' ').filter(x => /(?:公司|科技|集团|实业|工厂|电子|制造|商行)$/.test(x)
            && !/[省市区县镇路街号\d]/.test(x));
        if (companies.length > 1) return null;
        const company = (companies[0] || '').replace(/^(?:公司|单位)[:：]/,'');
        if (company) address = address.replace(companies[0], ' ').trim().replace(/\s+/g, ' ');
        const candidates = address.split(' ').filter(x => /^[\u3400-\u9fff]{2,4}$/.test(x) &&
            !/(?:省|市|区|县|镇|村|路|街|巷|号|室|楼|厂|园|站|公司|地址|联系人|收件人|寄件人)$/.test(x));
        // 只提取有标签的姓名或由分隔符隔开的独立姓名，不按字数截断连续地址。
        const name = address.match(/(?:^| )(?:收件人|寄件人|收货人|发货人|联系人|姓名)\s*[:：]?\s*([\u3400-\u9fff]{2,6})(?= |$)/) ||
            address.match(/(?:^| )([\u3400-\u9fff]{2,4})收$/) ||
            (candidates.length === 1 && address.match(/^([\u3400-\u9fff]{2,4})(?= )|(?: )([\u3400-\u9fff]{2,4})$/));
        let person = name && (name[1] || name[2]);
        if (person && !/[省市区县镇村路街巷号室楼厂园站]$|公司$|地址$|联系人$|收件人$|寄件人$/.test(person)) {
            address = address.replace(name[0], ' ').trim();
        } else person = '';
        return {...(company ? {company} : {}), person:person || '', phone:phone.replace(/^(1[3-9]\d)[ -]?(\d{4})[ -]?(\d{4})$/, '$1$2$3'), address};
    },
    measure(rows) {
        // 长宽高按百分之一厘米计算，所有规格求和后只在最后一步四舍五入到 0.01 m³。
        let count = 0, total = 0n;
        for (const [length, width, height, pieces] of rows) {
            const units = value => BigInt(Math.round(value * 100));
            count += pieces;
            total += units(length) * units(width) * units(height) * BigInt(pieces);
        }
        const volume = Number((total + 5000000000n) / 10000000000n) / 100;
        return {count, raw:Number(total) / 1e12, volume};
    }
};
