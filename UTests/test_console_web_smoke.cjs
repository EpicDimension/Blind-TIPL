const assert = require('node:assert/strict');
const {mkdtemp, readFile, rm, writeFile} = require('node:fs/promises');
const {dirname, join, resolve} = require('node:path');
const {spawnSync} = require('node:child_process');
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
            if (fault === 'quota' || fault === 'io' || fault === 'recovery-quota') {
                const name = fault === 'io' ? 'InvalidStateError' : 'QuotaExceededError';
                self.postMessage({observation: fault});
                fault = undefined;
                throw new DOMException('Injected OPFS write failure', name);
            }
            return write.apply(this, args);
        };
        self.addEventListener('message', ({data}) => {
            fault = data.fault;
            if (data.action === 'init' && (fault === 'NotAllowedError' || fault === 'SecurityError')) {
                const name = fault;
                navigator.storage.getDirectory = async () => {
                    throw new DOMException('Storage unavailable in this test context', name);
                };
            }
            if (data.action === 'init' && fault === 'deny-files') {
                FileSystemDirectoryHandle.prototype.getFileHandle = async () => {
                    throw new DOMException('File access unavailable', 'NotAllowedError');
                };
            }
            if (data.action === 'reset' && fault?.startsWith('remove:')) {
                const name = fault.slice('remove:'.length);
                FileSystemDirectoryHandle.prototype.removeEntry = async () => {
                    throw new DOMException('Injected removal failure', name);
                };
            }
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
    window.workerRequests = [];
    const NativeWorker = Worker;
    window.Worker = class extends NativeWorker {
        constructor(...args) {
            super(...args);
            window.consoleWorker = this;
            this.addEventListener('message', ({data}) => {
                if (data.observation) window.observations.push(data.observation);
                if (data.result) window.lastWorkerResult = data.result;
            });
        }
        postMessage(data, transfer) {
            window.workerRequests.push(data.action);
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

async function hotJournal(database) {
    const parent = resolve(dirname(artifact));
    const scratch = await mkdtemp(join(parent, 'web-hot-journal-'));
    const path = join(scratch, 'cache.sqlite');
    try {
        await writeFile(path, Buffer.from(database));
        // Spill uncommitted pages, then exit without closing SQLite. The OPFS
        // selection must recover this journal before it can inspect d0_meta.
        const create = spawnSync(process.env.PYTHON || 'python', ['-B', '-c', [
            'import os, sqlite3, sys',
            'db = sqlite3.connect(sys.argv[1])',
            'db.execute("PRAGMA journal_mode=DELETE")',
            'db.execute("PRAGMA synchronous=FULL")',
            'db.execute("PRAGMA cache_size=1")',
            'db.execute("BEGIN IMMEDIATE")',
            'db.execute("CREATE TABLE recovery_fixture(value BLOB)")',
            'db.execute("INSERT INTO recovery_fixture VALUES (zeroblob(131072))")',
            'os._exit(0)',
        ].join('\n'), path], {encoding: 'utf8'});
        assert.equal(create.status, 0, create.stderr);
        const journal = await readFile(path + '-journal');
        assert(journal.byteLength > 512, 'fixture did not spill a rollback journal');
        assert.deepEqual([...journal.subarray(0, 8)], [217, 213, 5, 249, 32, 161, 99, 215]);
        return [await readFile(path), journal].map(buffer => [...buffer]);
    } finally {
        assert.equal(dirname(scratch), parent);
        await rm(scratch, {recursive: true, force: true});
    }
}

async function opfsFiles(page, contents) {
    return page.evaluate(async ({directory, contents}) => {
        const root = await navigator.storage.getDirectory();
        const folder = await root.getDirectoryHandle(directory);
        const names = ['pid-cache.sqlite', 'pid-cache.sqlite-journal'];
        const result = [];
        for (const [index, name] of names.entries()) {
            const file = await folder.getFileHandle(name, {create: true});
            if (contents) {
                const output = await file.createWritable();
                await output.write(new Uint8Array(contents[index]));
                await output.close();
            }
            result.push([...new Uint8Array(await (await file.getFile()).arrayBuffer())]);
        }
        return result;
    }, {directory, contents});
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

        await check('Leaving a disconnected PID', origin, async page => {
            await submit(page, '7');
            await submit(page, '1-3 0');
            const before = await page.evaluate(() => {
                window.consoleWorker.dispatchEvent(new ErrorEvent('error', {message: 'Worker disconnected'}));
                return window.workerRequests.length;
            });
            await submit(page, '0');
            assert.equal(await page.locator('#prompt').textContent(), '0>');
            assert.equal(await page.evaluate(() => window.workerRequests.length), before);
            assert.deepEqual(await rows(page), sweep);
            await submit(page, '7');
            assert.equal(await source(page), 'sqlite');
            assert.deepEqual(await errors(page), []);
        }, true);

        for (const name of ['NotAllowedError', 'SecurityError']) {
            await check('OPFS unavailable with ' + name, origin, async page => {
                await submit(page, '7', name, 'init');
                assert.equal(await page.locator('#prompt').textContent(), '2>');
                assert.equal(await cacheMode(page), 'Caché en memoria');
                await submit(page, '1-3 0');
                assert.deepEqual(await rows(page), sweep);
                assert.deepEqual(await errors(page), []);
                await reset(page);
                await submit(page, '7');
                assert.equal(await cacheMode(page), '');
                assert.equal(await source(page), 'cooked');
            }, true);
        }

        await check('Reset with no OPFS directory', origin, async page => {
            await reset(page);
            assert.equal(await page.evaluate(() => window.lastWorkerResult.persistent), true);
            await submit(page, '7');
            assert.equal(await source(page), 'cooked');
        }, true);

        for (const name of ['NotAllowedError', 'SecurityError']) {
            await check('RAM reset with deletion denied by ' + name, origin, async page => {
                await submit(page, '7', 'deny-files', 'init');
                assert.equal(await cacheMode(page), 'Caché en memoria');
                await page.evaluate(type => { window.nextFault = {type, action: 'reset'}; }, 'remove:' + name);
                await reset(page);
                assert.equal(await page.evaluate(() => window.lastWorkerResult.persistent), false);
                assert.equal(await page.evaluate(() => navigator.locks.request('pid-system-wasm/cache',
                    {ifAvailable: true}, lock => Boolean(lock))), true);
                await submit(page, '7');
                assert.equal(await cacheMode(page), '');
                assert.equal(await source(page), 'cooked');
            }, true);
        }

        await check('A reset respects an existing exclusive OPFS lock', origin, async page => {
            await page.evaluate(() => new Promise(ready => {
                window.heldLock = navigator.locks.request('pid-system-wasm/cache', () => new Promise(release => {
                    window.releaseLock = release;
                    ready();
                }));
            }));
            page.once('dialog', dialog => dialog.accept());
            await page.locator('#reset').click();
            await idle(page);
            assert.match(await page.evaluate(() => window.lastWorkerResult.error), /otra pestaña/);
            assert.equal(await page.evaluate(() => navigator.locks.request('pid-system-wasm/cache',
                {ifAvailable: true}, lock => Boolean(lock))), false);
            await page.evaluate(() => { window.releaseLock(); return window.heldLock; });
            await submit(page, '7');
            assert.equal(await source(page), 'cooked');
        }, true);

        for (const closed of [false, true]) {
            await check('Failed deletion preserves the OPFS cache, session closed=' + closed, origin, async page => {
                await submit(page, '7');
                await submit(page, '0');
                if (closed) await submit(page, '0');
                await page.evaluate(() => { window.nextFault = {type: 'remove:SecurityError', action: 'reset'}; });
                page.once('dialog', dialog => dialog.accept());
                await page.locator('#reset').click();
                await idle(page);
                assert.equal(await page.evaluate(() => window.lastWorkerResult.error), 'Injected removal failure');
                assert.equal(await page.evaluate(() => navigator.locks.request('pid-system-wasm/cache',
                    {ifAvailable: true}, lock => Boolean(lock))), true);
                await submit(page, '7');
                assert.equal(await source(page), 'sqlite');
            }, true);
        }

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

        await check('OPFS quota while recovering a hot journal', origin, async page => {
            await submit(page, '7');
            await submit(page, '3 4');
            await submit(page, '0');
            await submit(page, '0');
            const [committed] = await opfsFiles(page);
            const interrupted = await hotJournal(committed);
            assert.deepEqual(await opfsFiles(page, interrupted), interrupted);

            await submit(page, '22512575', 'recovery-quota', 'select');
            assert.equal(await cacheMode(page), 'Caché en memoria');
            assert.equal(await source(page), 'cooked');
            assert.equal(await page.locator('#prompt').textContent(), '4>');
            const writes = await page.evaluate(() => window.observations.length);
            assert(writes > 0);
            assert((await page.evaluate(() => window.observations)).every(value => value === 'recovery-quota'));
            await submit(page, '5 1 0 0');
            assert.deepEqual(await rows(page), ['0 32 0 0']);
            await submit(page, '0');
            await submit(page, '7');
            await submit(page, '3 4');
            assert.deepEqual(await rows(page), ['0 32 0 0', '0 7']);
            assert.equal(await page.evaluate(() => window.observations.length), writes);
            assert.deepEqual(await errors(page), []);
            await submit(page, '0');
            await submit(page, '0');
            const preserved = await opfsFiles(page);
            // SQLite can finish restoring the database while closing the
            // failed handle, with the hot journal still present afterward.
            const restored = Buffer.from(preserved[0]).equals(Buffer.from(committed));
            const recoverable = Buffer.from(preserved[0]).equals(Buffer.from(interrupted[0])) &&
                Buffer.from(preserved[1]).equals(Buffer.from(interrupted[1]));
            assert(restored || recoverable, 'quota fallback lost the committed database and its recovery journal');

            // The preserved journal can recover the previous durable cache
            // when a later worker opens storage with quota available.
            await submit(page, '7');
            assert.equal(await source(page), 'sqlite');
            assert.equal(await cacheMode(page), '');
            await submit(page, '3 4');
            assert.deepEqual(await rows(page), ['0 7']);
            assert.deepEqual(await errors(page), []);
        }, true);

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
