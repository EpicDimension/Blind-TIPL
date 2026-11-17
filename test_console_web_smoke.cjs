const assert = require('node:assert/strict');
const {readFile} = require('node:fs/promises');
const {createServer} = require('node:http');
const {pathToFileURL} = require('node:url');
const {chromium} = require('playwright');

const artifact = process.argv[2] || 'build/console.html';
const directory = 'pid-system-wasm';
const sweep = ['0 1', '0 2', '0 3'];

function instrumentWorker() {
    function installFaults() {
        const access = FileSystemSyncAccessHandle.prototype;
        const write = access.write;
        let fault;
        access.write = function (...args) {
            if (fault === 'quota' || fault === 'io') {
                const name = fault === 'quota' ? 'QuotaExceededError' : 'InvalidStateError';
                self.postMessage({observation: fault});
                fault = undefined;
                throw new DOMException('Injected OPFS write failure', name);
            }
            return write.apply(this, args);
        };
        self.addEventListener('message', ({data}) => {
            fault = data.fault;
            if (fault !== 'trap' && fault !== 'observe') return;
            const ccall = engine.ccall;
            const free = engine._free;
            let trapped = false;
            engine.ccall = (name, ...args) => {
                if (fault === 'observe' || trapped) self.postMessage({observation: name});
                if (fault === 'trap' && name === 'pid_cache_evaluate' && !trapped) {
                    trapped = true;
                    throw new WebAssembly.RuntimeError('Injected Wasm trap');
                }
                return ccall(name, ...args);
            };
            engine._free = buffer => {
                if (trapped) self.postMessage({observation: '_free'});
                return free(buffer);
            };
        });
    }

    const NativeBlob = Blob;
    window.Blob = class extends NativeBlob {
        constructor(parts, options) {
            super(options?.type === 'text/javascript' ? ['(', installFaults.toString(), ')();\n', ...parts] : parts, options);
        }
    };

    window.observations = [];
    const NativeWorker = Worker;
    window.Worker = class extends NativeWorker {
        constructor(...args) {
            super(...args);
            this.addEventListener('message', ({data}) => {
                if (data.observation) window.observations.push(data.observation);
            });
        }
        postMessage(data, transfer) {
            if (window.nextFault?.action === data.action) {
                data = {...data, fault: window.nextFault.type};
                window.nextFault = undefined;
            }
            super.postMessage(data, transfer);
        }
    };
}

async function submit(page, command, fault, action = 'evaluate') {
    if (fault) {
        await page.evaluate(value => { window.nextFault = value; }, {type: fault, action});
    }
    const input = page.locator('#input');
    await input.fill(command);
    await input.press('Enter');
    await idle(page);
}

async function idle(page) {
    await page.locator('#command-line[aria-busy=true]').waitFor({state: 'detached'});
    await page.evaluate(() => new Promise(resolve => requestAnimationFrame(resolve)));
}

async function source(page) {
    return page.locator('#transcript .metrics[data-source]').last().getAttribute('data-source');
}

function rows(page) {
    return page.locator('#transcript .result').allTextContents();
}

function errors(page) {
    return page.locator('#transcript .error').allTextContents();
}

function cacheMode(page) {
    return page.locator('#cache-mode').textContent();
}

async function reset(page) {
    page.once('dialog', dialog => dialog.accept());
    await page.locator('#reset').click();
    await idle(page);
    assert.equal(await page.locator('#status').textContent(), 'Caché reiniciada.');
    assert.equal(await page.locator('#transcript').textContent(), '');
}

async function main() {
    const html = await readFile(artifact);
    const server = createServer((request, response) => {
        assert.equal(request.url, '/console.html');
        response.writeHead(200, {'Content-Type': 'text/html; charset=utf-8'}).end(html);
    });
    await new Promise((resolve, reject) => {
        server.once('error', reject);
        server.listen(0, '127.0.0.1', resolve);
    });
    const origin = 'http://127.0.0.1:' + server.address().port + '/console.html';
    let browser;
    try {
        browser = await chromium.launch({channel: process.env.PLAYWRIGHT_CHROMIUM_CHANNEL});
        async function check(name, url, exercise, instrument = false) {
            const context = await browser.newContext();
            try {
                if (instrument) await context.addInitScript(instrumentWorker);
                const page = await context.newPage();
                page.setDefaultTimeout(10000);
                const requests = [];
                const pageErrors = [];
                context.on('request', request => requests.push(request.url()));
                page.on('pageerror', error => pageErrors.push(error.message));
                await page.goto(url);
                await exercise(page);
                assert.deepEqual(requests.filter(request => !request.startsWith('blob:')), [url]);
                assert.deepEqual(pageErrors, []);
                console.log(name + ': OK');
            } finally {
                await context.close();
            }
        }

        await check('RAM over file', pathToFileURL(artifact).href, async page => {
            await submit(page, '7');
            assert.equal(await cacheMode(page), 'Caché en memoria');
            assert.equal(await page.locator('#prompt').textContent(), '2>');
            await submit(page, '1-3 0');
            assert.deepEqual(await rows(page), sweep);
            await submit(page, '0');
            assert.equal(await page.locator('#prompt').textContent(), '0>');
            await submit(page, '7');
            assert.equal(await source(page), 'ram');
            assert.deepEqual(await errors(page), []);
            await submit(page, '0');
            await submit(page, '0');
            assert.equal(await page.locator('#transcript').textContent(), '');
        });

        await check('OPFS reopen and reset', origin, async page => {
            await submit(page, '7');
            assert.equal(await cacheMode(page), '');
            assert.equal(await source(page), 'cooked');
            await submit(page, '1-3 0');
            assert.deepEqual(await rows(page), sweep);
            await submit(page, '0');
            await submit(page, '0');
            assert.equal(await page.locator('#transcript').textContent(), '');
            await submit(page, '7');
            assert.equal(await source(page), 'sqlite');
            await reset(page);
            assert.equal(await page.evaluate(async name => {
                const root = await navigator.storage.getDirectory();
                for await (const key of root.keys()) if (key === name) return true;
                return false;
            }, directory), false);
            await submit(page, '7');
            assert.equal(await source(page), 'cooked');
            assert.deepEqual(await errors(page), []);
        });

        for (const action of ['select', 'evaluate']) {
            await check('OPFS quota during ' + action, origin, async page => {
                await submit(page, '7', action === 'select' ? 'quota' : undefined, 'select');
                await submit(page, '1-3 0', action === 'evaluate' ? 'quota' : undefined);
                assert.deepEqual(await page.evaluate(() => window.observations), ['quota']);
                assert.deepEqual(await rows(page), sweep);
                assert.equal(await cacheMode(page), 'Caché en memoria');
                await submit(page, '4 0', 'quota');
                assert.deepEqual(await rows(page), [...sweep, '0 4']);
                assert.deepEqual(await page.evaluate(() => window.observations), ['quota']);
                await submit(page, '0');
                await submit(page, '7');
                assert.equal(await source(page), 'ram');
                assert.deepEqual(await errors(page), []);
                await submit(page, '0');
                await submit(page, '0');
                await submit(page, '7');
                assert.equal(await source(page), action === 'select' ? 'cooked' : 'sqlite');
                assert.equal(await cacheMode(page), '');
            }, true);
        }

        await check('OPFS I/O error, Wasm trap and discard', origin, async page => {
            await submit(page, '7');
            await submit(page, '1-3 0', 'io');
            assert.match((await errors(page)).at(-1), /disk I\/O error/);
            assert.equal(await cacheMode(page), '');
            assert.deepEqual(await rows(page), []);
            await submit(page, '1-3 0');
            assert.deepEqual(await rows(page), sweep);

            await submit(page, '4 0', 'trap');
            assert.equal((await errors(page)).at(-1), 'Injected Wasm trap');
            assert.deepEqual(await page.evaluate(() => window.observations), ['io']);
            await submit(page, '4 0');
            assert.deepEqual(await rows(page), [...sweep, '0 4']);

            await page.evaluate(() => { window.nextFault = {type: 'observe', action: 'reset'}; });
            await reset(page);
            assert.deepEqual(await page.evaluate(() => window.observations), ['io']);
        }, true);
    } finally {
        try {
            if (browser) await browser.close();
        } finally {
            await new Promise(resolve => server.close(resolve));
        }
    }
}

main().catch(error => {
    console.error(error);
    process.exitCode = 1;
});
