// The build places createPidModule before this code in the classic Worker.
const cacheDirectory = 'pid-system-wasm';
const cacheLock = 'pid-system-wasm/cache';
const cacheFiles = ['pid-cache.sqlite', 'pid-cache.sqlite-journal'];
const lineLimit = 4 * 1024 * 1024;

let engine;
let storage;
let evaluation;
let queue = Promise.resolve();

function supportsOpfs() {
    const origin = self.location.origin;
    return origin !== 'null' && origin !== 'file://' &&
        typeof navigator.storage?.getDirectory === 'function' &&
        typeof navigator.locks?.request === 'function' &&
        typeof self.FileSystemFileHandle?.prototype.createSyncAccessHandle === 'function';
}

async function lockCache() {
    let release;
    const hold = new Promise(resolve => { release = resolve; });
    let announce;
    const ready = new Promise(resolve => { announce = resolve; });
    const request = navigator.locks.request(cacheLock, { mode: 'exclusive', ifAvailable: true }, lock => {
        announce(Boolean(lock));
        return lock ? hold : undefined;
    });
    if (!await Promise.race([ready, request.then(() => false)])) {
        throw new Error('La caché local está abierta en otra pestaña. Cierra esa pestaña y vuelve a intentarlo.');
    }
    return async () => {
        release();
        await request;
    };
}

function describeError(error) {
    return error instanceof Error ? error.message : String(error);
}

function storageUnavailable(error) {
    return error instanceof DOMException &&
        (error.name === 'NotAllowedError' || error.name === 'SecurityError');
}

function closeHandles(handles) {
    let failure;
    for (const handle of handles.splice(0).reverse()) {
        try {
            handle.close();
        } catch (error) {
            failure ??= error;
        }
    }
    if (failure) throw failure;
}

function opfsBridge(handles) {
    const bridge = {
        lastError: '',
        read: (file, buffer, at) => io(file, 'read', buffer, { at }),
        write: (file, buffer, at) => io(file, 'write', buffer, { at }),
        truncate: (file, size) => io(file, 'truncate', size),
        flush: file => io(file, 'flush'),
        size: file => io(file, 'getSize'),
    };
    function io(file, method, ...args) {
        try {
            return handles[file][method](...args) ?? 0;
        } catch (error) {
            bridge.lastError = `Falló ${method} en ${cacheFiles[file]} de OPFS (${describeError(error)})`;
            return error?.name === 'QuotaExceededError' ? -2 : -1;
        }
    }
    return bridge;
}

async function openStorage() {
    let release;
    const handles = [];
    try {
        release = await lockCache();
        const root = await navigator.storage.getDirectory();
        const directory = await root.getDirectoryHandle(cacheDirectory, { create: true });
        for (const name of cacheFiles) {
            const file = await directory.getFileHandle(name, { create: true });
            handles.push(await file.createSyncAccessHandle());
        }
        return { release, handles, root, bridge: opfsBridge(handles) };
    } catch (error) {
        try {
            closeHandles(handles);
        } finally {
            if (release) await release();
        }
        if (!storageUnavailable(error)) throw error;
    }
}

function call(runtime, name, types = [], values = []) {
    const bridge = runtime['pidOpfs'];
    if (bridge) bridge.lastError = '';
    const result = JSON.parse(runtime.ccall(`pid_cache_${name}`, 'string', types, values));
    if (result.error && bridge?.lastError) result.error += ` (${bridge.lastError})`;
    return result;
}

function callText(name, text) {
    // A maximum-length line is larger than the safe space on the Wasm stack.
    const size = text.length + 1;
    const buffer = engine._malloc(size);
    if (!buffer) throw new Error('Memoria insuficiente para leer la entrada.');
    // respond() releases the entire runtime if any of these calls traps.
    engine.stringToUTF8(text, buffer, size);
    const result = call(engine, name, ['number'], [buffer]);
    engine._free(buffer);
    return result;
}

async function openCache(wasm) {
    if (engine) return { ok: true, persistent: Boolean(storage) };
    if (!(wasm instanceof ArrayBuffer) || wasm.byteLength === 0) throw new Error('Falta el módulo WebAssembly.');

    storage = supportsOpfs() ? await openStorage() : undefined;
    const persistent = Boolean(storage);
    engine = await createPidModule({ wasmBinary: new Uint8Array(wasm), pidOpfs: storage?.bridge });
    const result = call(engine, 'open', ['number'], [Number(persistent)]);
    if (!result.ok) throw new Error(result.error || 'No se pudo abrir la caché local.');
    return { ...result, persistent };
}

async function closeCache(action) {
    const reset = action === 'reset';
    const runtime = engine;
    const previousStorage = storage;
    engine = undefined;
    storage = undefined;

    let release = previousStorage?.release;
    let root = previousStorage?.root;
    try {
        let result;
        try {
            result = action === 'close' && runtime ? call(runtime, 'close') : { ok: true };
        } finally {
            if (previousStorage) closeHandles(previousStorage.handles);
        }

        if (!result.ok) return { ...result, fatal: true };
        if (reset) {
            if (!root && supportsOpfs()) {
                try {
                    release = await lockCache();
                    root = await navigator.storage.getDirectory();
                } catch (error) {
                    if (!storageUnavailable(error)) throw error;
                }
            }
            if (root) {
                try {
                    await root.removeEntry(cacheDirectory, { recursive: true });
                } catch (error) {
                    if (runtime && !previousStorage && storageUnavailable(error)) {
                        // A RAM session has no open persistent cache to erase.
                        root = undefined;
                    } else if (error.name !== 'NotFoundError') {
                        throw error;
                    }
                }
            }
        }
        return { ...result, persistent: Boolean(root) };
    } finally {
        if (release) await release();
    }
}

async function evaluate(id, input) {
    const active = { id, cancelled: false };
    evaluation = active;
    let bytes = 0;
    let ms = 0;
    let rowsUntilYield = 16;
    let yieldAt = performance.now() + 12;
    try {
        let result = callText('evaluate', input);
        for (;;) {
            const { row, more, bytes: rowBytes = 0, ms: rowTime = 0, ...status } = result;
            bytes += rowBytes;
            ms += rowTime;
            if (typeof row === 'string') self.postMessage({ id, row, persistent: status.persistent });
            if (!status.ok || !more) return { ...status, bytes, ms };

            if (--rowsUntilYield === 0 || performance.now() >= yieldAt) {
                // A task boundary lets the Worker process cancel, close, or reset messages.
                await new Promise(resolve => setTimeout(resolve, 0));
                if (active.cancelled) return { ...status, bytes, ms, cancelled: true };
                rowsUntilYield = 16;
                yieldAt = performance.now() + 12;
            }
            result = call(engine, 'next');
        }
    } finally {
        evaluation = undefined;
    }
}

async function dispatch({ id, action, text, wasm }) {
    if (action === 'init') return openCache(wasm);
    if (action === 'close' || action === 'reset') return closeCache(action);
    if (!engine) return { error: 'La caché local está cerrada.', fatal: true };
    if (action === 'leave') return call(engine, 'leave');
    if (typeof text !== 'string' || text.length > lineLimit || /[^\x01-\x7f]/.test(text))
        return { invalid: true };
    if (action === 'select') return callText('select', text);
    if (action === 'evaluate') return evaluate(id, text);
    return { error: 'Solicitud desconocida.' };
}

async function respond(request) {
    let result;
    try {
        result = await dispatch(request);
    } catch (error) {
        result = { error: describeError(error), fatal: true };
        try {
            await closeCache('discard');
        } catch (closeError) {
            result.error += ` (${describeError(closeError)})`;
        }
    }
    self.postMessage({ id: request.id, result });
}

self.onmessage = ({ data }) => {
    if (!data || typeof data !== 'object') return;
    if (data.action === 'cancel') {
        const matched = Boolean(evaluation && (data.target === undefined || evaluation.id === data.target));
        if (matched) evaluation.cancelled = true;
        self.postMessage({ id: data.id, result: { ok: true, cancelled: matched } });
        return;
    }
    if (evaluation && (data.action === 'close' || data.action === 'reset')) evaluation.cancelled = true;
    queue = queue.then(() => respond(data));
};
