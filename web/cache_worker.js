/**
 * cache_worker.js
 * 后台 Web Worker：在独立线程执行 bundle_*.json 拉取、JSON 解析与 IndexedDB 分片写入，
 * 彻底消除主线程 15MB+ JSON 解析与入库造成的卡顿。
 */
'use strict';

const DB_NAME = 'pa_alert_cache_v1';
const DB_VERSION = 2;
const CHUNK_SIZE = 25;
let dbPromise = null;
let activeVersion = '';
let opChain = Promise.resolve();

function openDB() {
  if (dbPromise) return dbPromise;
  dbPromise = new Promise((resolve) => {
    try {
      if (typeof indexedDB === 'undefined') {
        resolve(null);
        return;
      }
      const req = indexedDB.open(DB_NAME, DB_VERSION);
      req.onupgradeneeded = (e) => {
        try {
          const db = e.target.result;
          if (!db.objectStoreNames.contains('meta')) {
            db.createObjectStore('meta');
          }
          if (!db.objectStoreNames.contains('symbols')) {
            db.createObjectStore('symbols');
          }
          if (!db.objectStoreNames.contains('history1d')) {
            db.createObjectStore('history1d');
          }
        } catch (_) {}
      };
      req.onsuccess = () => resolve(req.result);
      req.onerror = () => resolve(null);
      req.onblocked = () => resolve(null);
    } catch (_) {
      resolve(null);
    }
  });
  return dbPromise;
}

function getMeta(db, key) {
  return new Promise((resolve) => {
    try {
      const tx = db.transaction('meta', 'readonly');
      const req = tx.objectStore('meta').get(key);
      req.onsuccess = () => resolve(req.result !== undefined ? req.result : null);
      req.onerror = () => resolve(null);
    } catch (_) {
      resolve(null);
    }
  });
}

function putMeta(db, key, val) {
  return new Promise((resolve) => {
    try {
      const tx = db.transaction('meta', 'readwrite');
      tx.objectStore('meta').put(val, key);
      tx.oncomplete = () => resolve(true);
      tx.onerror = () => resolve(false);
    } catch (_) {
      resolve(false);
    }
  });
}

async function handleSyncVersion(versionKey) {
  if (!versionKey) {
    return { type: 'versionSynced', versionKey: versionKey || '', ok: false, cleared: false };
  }
  const db = await openDB();
  if (!db) {
    return { type: 'versionSynced', versionKey, ok: false, cleared: false };
  }
  const curVersion = (await getMeta(db, 'version')) || '';
  if (curVersion === versionKey) {
    return { type: 'versionSynced', versionKey, ok: true, cleared: false };
  }

  // 仅清理 symbols 以及 meta 中 board_loaded_* 键，绝不清理 history1d 与 latest_report
  const cleared = await new Promise((resolve) => {
    try {
      const tx = db.transaction(['meta', 'symbols'], 'readwrite');
      const metaStore = tx.objectStore('meta');
      const symbolsStore = tx.objectStore('symbols');
      symbolsStore.clear();

      const keysReq = metaStore.getAllKeys();
      keysReq.onsuccess = () => {
        const keys = keysReq.result || [];
        for (const k of keys) {
          if (typeof k === 'string' && k.startsWith('board_loaded_')) {
            metaStore.delete(k);
          }
        }
        metaStore.put(versionKey, 'version');
      };
      keysReq.onerror = () => {
        metaStore.put(versionKey, 'version');
      };

      tx.oncomplete = () => resolve(true);
      tx.onerror = () => resolve(false);
    } catch (_) {
      resolve(false);
    }
  });

  return { type: 'versionSynced', versionKey, ok: cleared, cleared };
}

function extractEntries(bundle) {
  const rawContainer =
    bundle && bundle.items !== undefined
      ? bundle.items
      : bundle && bundle.symbols !== undefined
        ? bundle.symbols
        : bundle;
  if (!rawContainer || typeof rawContainer !== 'object') return [];

  const entries = [];
  if (Array.isArray(rawContainer)) {
    for (const raw of rawContainer) {
      if (!raw || typeof raw !== 'object') continue;
      const id = raw.id || raw.symbol ? String(raw.id || raw.symbol) : '';
      if (id) entries.push([id, raw]);
    }
  } else {
    for (const [id, raw] of Object.entries(rawContainer)) {
      if (!id || !raw || typeof raw !== 'object') continue;
      entries.push([id, raw]);
    }
  }
  return entries;
}

async function handlePreloadBoard(board, url, expectedVersion) {
  if (!board || !url) {
    return { type: 'boardDone', board, count: 0 };
  }
  if (expectedVersion !== activeVersion) {
    return { type: 'boardDone', board, count: 0, aborted: true };
  }
  const db = await openDB();
  if (!db) {
    return { type: 'boardDone', board, count: 0 };
  }
  if (expectedVersion !== activeVersion) {
    return { type: 'boardDone', board, count: 0, aborted: true };
  }

  const loaded = await getMeta(db, `board_loaded_${board}`);
  if (loaded === true) {
    return { type: 'boardDone', board, cached: true };
  }

  const resp = await fetch(url, { cache: 'force-cache' });
  if (expectedVersion !== activeVersion) {
    return { type: 'boardDone', board, count: 0, aborted: true };
  }
  if (!resp.ok) {
    return { type: 'boardDone', board, count: 0, error: `HTTP ${resp.status}` };
  }

  const bundle = await resp.json();
  if (expectedVersion !== activeVersion) {
    return { type: 'boardDone', board, count: 0, aborted: true };
  }
  const entries = extractEntries(bundle);

  for (let i = 0; i < entries.length; i += CHUNK_SIZE) {
    if (expectedVersion !== activeVersion) {
      return { type: 'boardDone', board, count: i, aborted: true };
    }
    const chunk = entries.slice(i, i + CHUNK_SIZE);
    const ok = await new Promise((resolve) => {
      try {
        const tx = db.transaction('symbols', 'readwrite');
        const store = tx.objectStore('symbols');
        for (const [id, raw] of chunk) {
          store.put(raw, id);
        }
        tx.oncomplete = () => resolve(true);
        tx.onerror = () => resolve(false);
      } catch (_) {
        resolve(false);
      }
    });
    if (!ok) {
      return { type: 'boardDone', board, count: i, error: 'idb_write_failed' };
    }
    if (i + CHUNK_SIZE < entries.length) {
      if (expectedVersion !== activeVersion) {
        return { type: 'boardDone', board, count: i + chunk.length, aborted: true };
      }
      await new Promise((r) => setTimeout(r, 10));
      if (expectedVersion !== activeVersion) {
        return { type: 'boardDone', board, count: i + chunk.length, aborted: true };
      }
    }
  }

  if (expectedVersion !== activeVersion) {
    return { type: 'boardDone', board, count: entries.length, aborted: true };
  }
  if (entries.length > 0) {
    await putMeta(db, `board_loaded_${board}`, true);
  }
  return { type: 'boardDone', board, count: entries.length };
}

self.onmessage = (event) => {
  const msg = event && event.data;
  if (!msg || typeof msg !== 'object') return;

  if (msg.type === 'syncVersion') {
    activeVersion = msg.versionKey ? String(msg.versionKey) : '';
  }
  const expectedVersion = activeVersion;

  opChain = opChain.then(async () => {
    try {
      if (msg.type === 'syncVersion') {
        const res = await handleSyncVersion(msg.versionKey);
        self.postMessage(res);
      } else if (msg.type === 'preloadBoard') {
        const res = await handlePreloadBoard(msg.board, msg.url, expectedVersion);
        self.postMessage(res);
      }
    } catch (err) {
      if (msg.type === 'syncVersion') {
        self.postMessage({ type: 'versionSynced', versionKey: msg.versionKey || '', ok: false, cleared: false });
      } else if (msg.type === 'preloadBoard') {
        self.postMessage({
          type: 'boardDone',
          board: msg.board,
          count: 0,
          error: err && err.message ? err.message : 'worker_error',
        });
      }
    }
  });
};
