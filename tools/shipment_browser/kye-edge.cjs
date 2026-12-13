'use strict';

const fs = require('node:fs');
const path = require('node:path');
const readline = require('node:readline');
const home = 'https://uc.ky-express.com/#/login/password?sourceFrom=website';
const reader = fs.readFileSync(path.join(__dirname, 'read-order.js'), 'utf8');

function isKye(url) {
    const site = new URL(url);
    return site.protocol === 'https:' && !site.port && !site.username && !site.password &&
        (site.hostname === 'ky-express.com' || site.hostname.endsWith('.ky-express.com') ||
         site.hostname === 'kye-erp.com' || site.hostname.endsWith('.kye-erp.com'));
}

function openEdge(chromium, profile) {
    return chromium.launchPersistentContext(profile, {
        channel: 'msedge', headless: false, chromiumSandbox: true, viewport: null
    });
}

async function pickOrder(context) {
    // Only inspect a single visible carrier tab in the dedicated context. Never scan other profiles.
    const visible = [];
    for (const page of context.pages()) {
        const url = page.url();
        if (page.isClosed() || !isKye(url)) continue;
        if (await page.evaluate(() => document.visibilityState === 'visible')) visible.push({page, url});
    }
    if (visible.length !== 1) return null;
    const {page, url} = visible[0];
    if (page.url() !== url) return null;
    const result = await page.evaluate(reader);
    if (page.isClosed() || page.url() !== url || !result || typeof result.waybill !== 'string') return null;
    if (!/^(?=.*\d)[a-zA-Z0-9][a-zA-Z0-9_-]{5,99}$/.test(result.waybill)) return null;
    const order = {waybill: result.waybill};
    for (const key of ['origin', 'destination']) {
        if (typeof result[key] === 'string' && result[key].length <= 200) order[key] = result[key];
    }
    if (typeof result.freight === 'string' && /^\d{1,10}(?:\.\d{1,2})?$/.test(result.freight)) order.freight = result.freight;
    if (result.signed === '1') order.signed = '1';
    return order;
}

async function run() {
    const context = await openEdge(require('./driver/package').chromium, process.argv[2]);
    const input = readline.createInterface({input: process.stdin});
    context.on('close', () => input.close());
    try {
        for await (const line of input) {
            const command = /^(show|pick):([0-9a-f]{32})$/.exec(line);
            if (!command) continue;
            const [, action, id] = command;
            let reply = null;
            try {
                if (action === 'show') {
                    const tabs = context.pages();
                    const existing = tabs.filter(p => isKye(p.url()));
                    let page;
                    for (const tab of existing) {
                        if (await tab.evaluate(() => document.visibilityState === 'visible')) page = tab;
                    }
                    page = page || existing.at(-1) || tabs.find(p => p.url() === 'about:blank') || await context.newPage();
                    await page.bringToFront();
                    if (!isKye(page.url())) await page.goto(home, {waitUntil: 'commit', timeout: 60000});
                    reply = 'ready';
                } else {
                    reply = await pickOrder(context);
                }
            } catch {
                reply = action === 'show' ? 'failed' : null;
            }
            process.stdout.write(JSON.stringify({id, reply}) + '\n');
        }
    } finally {
        await context.close();
    }
}

if (require.main === module) run().catch(() => { process.exitCode = 1; process.stdin.destroy(); });
module.exports = { pickOrder, openEdge };
