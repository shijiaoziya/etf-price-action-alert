/**
 * app.js
 * A股ETF价格行为学关键位雷达 — 极简专业看盘前端 (TradingView Lightweight Charts v5)
 */
(function () {
  'use strict';

  const UP_COLOR = '#ef5350';
  const DOWN_COLOR = '#26a69a';

  const DiskCache = (() => {
    const DB_NAME = 'pa_alert_cache_v1';
    const DB_VERSION = 2;
    let dbPromise = null;

    function open() {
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

    async function syncVersion(versionKey) {
      if (!versionKey) return false;
      try {
        const db = await open();
        if (!db) return false;
        const curVersion = await new Promise((resolve) => {
          try {
            const tx = db.transaction('meta', 'readonly');
            const req = tx.objectStore('meta').get('version');
            req.onsuccess = () => resolve(req.result || '');
            req.onerror = () => resolve('');
          } catch (_) {
            resolve('');
          }
        });
        if (curVersion === versionKey) return true;
        return await new Promise((resolve) => {
          try {
            const tx = db.transaction(['meta', 'symbols'], 'readwrite');
            const metaStore = tx.objectStore('meta');
            tx.objectStore('symbols').clear();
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
      } catch (_) {
        return false;
      }
    }

    async function getSymbol(id) {
      if (!id) return null;
      try {
        const db = await open();
        if (!db) return null;
        return await new Promise((resolve) => {
          try {
            const tx = db.transaction('symbols', 'readonly');
            const req = tx.objectStore('symbols').get(id);
            req.onsuccess = () => resolve(req.result || null);
            req.onerror = () => resolve(null);
          } catch (_) {
            resolve(null);
          }
        });
      } catch (_) {
        return null;
      }
    }

    async function putSymbol(id, raw) {
      if (!id || !raw) return false;
      try {
        const db = await open();
        if (!db) return false;
        return await new Promise((resolve) => {
          try {
            const tx = db.transaction('symbols', 'readwrite');
            tx.objectStore('symbols').put(raw, id);
            tx.oncomplete = () => resolve(true);
            tx.onerror = () => resolve(false);
          } catch (_) {
            resolve(false);
          }
        });
      } catch (_) {
        return false;
      }
    }

    async function putSymbolsBatch(entries) {
      if (!Array.isArray(entries) || entries.length === 0) return false;
      try {
        const db = await open();
        if (!db) return false;
        const CHUNK_SIZE = 30;
        for (let i = 0; i < entries.length; i += CHUNK_SIZE) {
          const chunk = entries.slice(i, i + CHUNK_SIZE);
          const ok = await new Promise((resolve) => {
            try {
              const tx = db.transaction('symbols', 'readwrite');
              const store = tx.objectStore('symbols');
              for (const entry of chunk) {
                const id = Array.isArray(entry) ? entry[0] : entry && entry.id;
                const raw = Array.isArray(entry) ? entry[1] : entry && entry.raw;
                if (id && raw) store.put(raw, id);
              }
              tx.oncomplete = () => resolve(true);
              tx.onerror = () => resolve(false);
            } catch (_) {
              resolve(false);
            }
          });
          if (!ok) return false;
          if (i + CHUNK_SIZE < entries.length) {
            await new Promise((resolve) => setTimeout(resolve, 0));
          }
        }
        return true;
      } catch (_) {
        return false;
      }
    }

    async function hasBoardLoaded(board) {
      if (!board) return false;
      try {
        const db = await open();
        if (!db) return false;
        return await new Promise((resolve) => {
          try {
            const tx = db.transaction('meta', 'readonly');
            const req = tx.objectStore('meta').get(`board_loaded_${board}`);
            req.onsuccess = () => resolve(Boolean(req.result));
            req.onerror = () => resolve(false);
          } catch (_) {
            resolve(false);
          }
        });
      } catch (_) {
        return false;
      }
    }

    async function markBoardLoaded(board) {
      if (!board) return false;
      try {
        const db = await open();
        if (!db) return false;
        return await new Promise((resolve) => {
          try {
            const tx = db.transaction('meta', 'readwrite');
            tx.objectStore('meta').put(true, `board_loaded_${board}`);
            tx.oncomplete = () => resolve(true);
            tx.onerror = () => resolve(false);
          } catch (_) {
            resolve(false);
          }
        });
      } catch (_) {
        return false;
      }
    }

    async function getMeta(key) {
      if (!key) return null;
      try {
        const db = await open();
        if (!db) return null;
        return await new Promise((resolve) => {
          try {
            const tx = db.transaction('meta', 'readonly');
            const req = tx.objectStore('meta').get(key);
            req.onsuccess = () => resolve(req.result || null);
            req.onerror = () => resolve(null);
          } catch (_) {
            resolve(null);
          }
        });
      } catch (_) {
        return null;
      }
    }

    async function putMeta(key, val) {
      if (!key) return false;
      try {
        const db = await open();
        if (!db) return false;
        return await new Promise((resolve) => {
          try {
            const tx = db.transaction('meta', 'readwrite');
            tx.objectStore('meta').put(val, key);
            tx.oncomplete = () => resolve(true);
            tx.onerror = () => resolve(false);
          } catch (_) {
            resolve(false);
          }
        });
      } catch (_) {
        return false;
      }
    }

    async function getHistory1d(id) {
      if (!id) return null;
      try {
        const db = await open();
        if (!db) return null;
        return await new Promise((resolve) => {
          try {
            const tx = db.transaction('history1d', 'readonly');
            const req = tx.objectStore('history1d').get(id);
            req.onsuccess = () => resolve(req.result || null);
            req.onerror = () => resolve(null);
          } catch (_) {
            resolve(null);
          }
        });
      } catch (_) {
        return null;
      }
    }

    async function putHistory1d(id, bars) {
      if (!id || !bars) return false;
      try {
        const db = await open();
        if (!db) return false;
        return await new Promise((resolve) => {
          try {
            const tx = db.transaction('history1d', 'readwrite');
            tx.objectStore('history1d').put(bars, id);
            tx.oncomplete = () => resolve(true);
            tx.onerror = () => resolve(false);
          } catch (_) {
            resolve(false);
          }
        });
      } catch (_) {
        return false;
      }
    }

    return {
      syncVersion,
      getSymbol,
      putSymbol,
      putSymbolsBatch,
      hasBoardLoaded,
      markBoardLoaded,
      getMeta,
      putMeta,
      getHistory1d,
      putHistory1d,
    };
  })();

  function normalizeVpObj(vp) {
    if (!vp || typeof vp !== 'object') return vp;
    if (vp.bins_format === 'tuple3' && Array.isArray(vp.bins)) {
      vp.bins = vp.bins.map((b) => {
        if (!Array.isArray(b)) return b;
        const low = Number(b[0]);
        const high = Number(b[1]);
        const pct = Number(b[2] !== undefined ? b[2] : 0);
        return {
          price_low: low,
          price_high: high,
          price_mid: (low + high) / 2,
          pct,
          volume: pct,
        };
      });
      delete vp.bins_format;
    }
    return vp;
  }

  function unpackSingleTimeframe(tfKey, tfData, sharedVp) {
    if (!tfData || typeof tfData !== 'object' || tfData._unpacked) return;
    if (!Array.isArray(tfData.candle_patterns)) {
      tfData.candle_patterns = [];
    }
    if (sharedVp && !tfData.volume_profile) {
      tfData.volume_profile = sharedVp[tfKey] !== undefined ? sharedVp[tfKey] : sharedVp;
    }
    if (tfData.vp) normalizeVpObj(tfData.vp);
    if (tfData.volume_profile) normalizeVpObj(tfData.volume_profile);
    if (!tfData.vp && tfData.volume_profile) tfData.vp = tfData.volume_profile;

    const rawBars = tfData.bars;
    if (Array.isArray(rawBars)) {
      let objBars = rawBars;
      if (rawBars.length > 0 && Array.isArray(rawBars[0])) {
        objBars = rawBars.map((b) => ({
          time: b[0],
          open: Number(b[1]),
          high: Number(b[2]),
          low: Number(b[3]),
          close: Number(b[4]),
          volume: b[5] !== undefined ? Number(b[5]) : 0,
        }));
        tfData.bars = objBars;
      }

      tfData._candles = objBars.map((b) => ({
        time: b.time,
        open: Number(b.open),
        high: Number(b.high),
        low: Number(b.low),
        close: Number(b.close),
      }));

      if (window.PALabelRegistry && window.PALabelRegistry.prepareBarsIndex) {
        window.PALabelRegistry.prepareBarsIndex(objBars);
      }
    }

    tfData._unpacked = true;
  }

  function unpackSymbolDetail(raw, targetTf) {
    if (!raw || typeof raw !== 'object') return raw;
    if (!targetTf && raw._unpacked) return raw;

    const tfs = raw.timeframes;
    if (!tfs || typeof tfs !== 'object') {
      raw._metaUnpacked = true;
      raw._unpacked = true;
      return raw;
    }

    if (!raw._metaUnpacked) {
      const sharedVp = raw.shared_vp;
      if (sharedVp && typeof sharedVp === 'object') {
        if (Array.isArray(sharedVp.bins)) {
          normalizeVpObj(sharedVp);
        } else {
          for (const v of Object.values(sharedVp)) {
            normalizeVpObj(v);
          }
        }
      }
      raw.skip_candle_patterns = Boolean(raw.skip_candle_patterns);
      raw.underlying_benchmark = raw.underlying_benchmark || null;
      raw._metaUnpacked = true;
    }

    const sharedVp = raw.shared_vp;
    if (targetTf) {
      if (tfs[targetTf]) {
        unpackSingleTimeframe(targetTf, tfs[targetTf], sharedVp);
      }
      return raw;
    }

    for (const [tfKey, tfData] of Object.entries(tfs)) {
      unpackSingleTimeframe(tfKey, tfData, sharedVp);
    }

    raw._unpacked = true;
    return raw;
  }

  const SORT_LABELS = {
    score: '关键度',
    change_pct: '涨幅',
    momentum: '动量',
    reversal: '反转',
    fund_flow: '净流入',
  };

  const BOARD_CATEGORIES = {
    etf: [
      { cat: 'all', label: '全部' },
      { cat: '行业', label: '行业' },
      { cat: '宽基策略', label: '宽基策略' },
      { cat: '跨境', label: '跨境' },
      { cat: '商品', label: '商品' },
    ],
    sector: [
      { cat: 'all', label: '全部' },
      { cat: '科技', label: '科技' },
      { cat: '周期', label: '周期' },
      { cat: '消费', label: '消费' },
      { cat: '医药', label: '医药' },
      { cat: '金融制造', label: '金融制造' },
    ],
    index: [
      { cat: 'all', label: '全部' },
      { cat: 'A股', label: 'A股' },
      { cat: '港股', label: '港股' },
      { cat: '美股', label: '美股' },
      { cat: '商品/海外', label: '商品/海外' },
    ],
  };

  const DEFAULT_LAYERS = {
    zigzag: true,
    zones: true,
    gaps: true,
    climax: true,
    candle_patterns: true,
    vp: true,
    hsr: true,
    trendlines: true,
    patterns: true,
    fib: false,
    ma_level: false,
  };

  const DEFAULT_INDICATORS = {
    ma: false,
    boll: false,
    vwap: false,
    supertrend: false,
    vol: true,
    macd: false,
    rsi: false,
    kdj: false,
  };

  const UserPrefsStore = (() => {
    const PREFS_KEY = 'pa_alert_user_prefs_v1';
    const VIEWPORTS_KEY = 'pa_alert_viewports_v1';
    const TTL_MS = 30 * 24 * 3600 * 1000;
    const MAX_VIEWPORTS = 120;

    function safeGet(key) {
      try {
        return window.localStorage.getItem(key);
      } catch (_) {
        return null;
      }
    }

    function safeSet(key, val) {
      try {
        window.localStorage.setItem(key, val);
      } catch (_) {}
    }

    function safeRemove(key) {
      try {
        window.localStorage.removeItem(key);
      } catch (_) {}
    }

    function loadPrefs() {
      const raw = safeGet(PREFS_KEY);
      if (!raw) return null;
      try {
        const parsed = JSON.parse(raw);
        if (!parsed || typeof parsed !== 'object') return null;
        if (!Number.isFinite(parsed.updatedAt) || Date.now() - parsed.updatedAt > TTL_MS) {
          safeRemove(PREFS_KEY);
          return null;
        }
        parsed.updatedAt = Date.now();
        safeSet(PREFS_KEY, JSON.stringify(parsed));
        return parsed;
      } catch (_) {
        safeRemove(PREFS_KEY);
        return null;
      }
    }

    function savePrefs(prefs) {
      if (!prefs || typeof prefs !== 'object') return;
      const payload = Object.assign({}, prefs, { updatedAt: Date.now() });
      try {
        safeSet(PREFS_KEY, JSON.stringify(payload));
      } catch (_) {}
    }

    function loadViewports() {
      const raw = safeGet(VIEWPORTS_KEY);
      if (!raw) return { updatedAt: Date.now(), entries: {} };
      try {
        const parsed = JSON.parse(raw);
        if (!parsed || typeof parsed !== 'object' || !parsed.entries || typeof parsed.entries !== 'object') {
          return { updatedAt: Date.now(), entries: {} };
        }
        if (!Number.isFinite(parsed.updatedAt) || Date.now() - parsed.updatedAt > TTL_MS) {
          safeRemove(VIEWPORTS_KEY);
          return { updatedAt: Date.now(), entries: {} };
        }
        parsed.updatedAt = Date.now();
        safeSet(VIEWPORTS_KEY, JSON.stringify(parsed));
        return parsed;
      } catch (_) {
        safeRemove(VIEWPORTS_KEY);
        return { updatedAt: Date.now(), entries: {} };
      }
    }

    function saveViewports(store) {
      try {
        store.updatedAt = Date.now();
        safeSet(VIEWPORTS_KEY, JSON.stringify(store));
      } catch (_) {}
    }

    function getViewport(symbol, tf) {
      if (!symbol || !tf) return null;
      const store = loadViewports();
      const key = `${symbol}|${tf}`;
      const entry = store.entries[key];
      if (!entry || !Number.isFinite(entry.from) || !Number.isFinite(entry.to)) return null;
      entry.ts = Date.now();
      saveViewports(store);
      return { from: entry.from, to: entry.to };
    }

    function setViewport(symbol, tf, range) {
      if (!symbol || !tf || !range || !Number.isFinite(range.from) || !Number.isFinite(range.to)) return;
      const store = loadViewports();
      const key = `${symbol}|${tf}`;
      store.entries[key] = { from: range.from, to: range.to, ts: Date.now() };
      const keys = Object.keys(store.entries);
      if (keys.length > MAX_VIEWPORTS) {
        keys.sort((a, b) => (store.entries[a].ts || 0) - (store.entries[b].ts || 0));
        const toDelete = keys.length - MAX_VIEWPORTS;
        for (let i = 0; i < toDelete; i++) {
          delete store.entries[keys[i]];
        }
      }
      saveViewports(store);
    }

    function deleteViewport(symbol, tf) {
      if (!symbol || !tf) return;
      const store = loadViewports();
      const key = `${symbol}|${tf}`;
      if (Object.prototype.hasOwnProperty.call(store.entries, key)) {
        delete store.entries[key];
        saveViewports(store);
      }
    }

    function clearAll() {
      safeRemove(PREFS_KEY);
      safeRemove(VIEWPORTS_KEY);
    }

    return {
      loadPrefs,
      savePrefs,
      getViewport,
      setViewport,
      deleteViewport,
      clearAll,
    };
  })();

  const FAVORITE_TOOLTIP = '收藏列表仅保存在您当前设备的浏览器本地缓存（localStorage），不上传服务器，他人完全不可见；缓存有效期 30 天（每次访问自动续期，连续 30 天未访问或清理浏览器缓存后自动清空）。';

  const StarredStore = (() => {
    const STARRED_KEY = 'pa_alert_starred_v1';
    const TTL_MS = 30 * 24 * 3600 * 1000;

    function emptyStore() {
      return { updatedAt: Date.now(), boards: { etf: [], sector: [], index: [] } };
    }

    function normalizeBoards(boards) {
      const src = boards && typeof boards === 'object' ? boards : {};
      const out = {};
      for (const b of ['etf', 'sector', 'index']) {
        const arr = Array.isArray(src[b]) ? src[b] : [];
        const seen = new Set();
        const clean = [];
        for (const raw of arr) {
          const id = String(raw || '').trim();
          if (id && !seen.has(id)) {
            seen.add(id);
            clean.push(id);
          }
        }
        out[b] = clean;
      }
      return out;
    }

    function load() {
      let raw = null;
      try {
        raw = window.localStorage.getItem(STARRED_KEY);
      } catch (_) {
        return emptyStore();
      }
      if (!raw) return emptyStore();
      try {
        const parsed = JSON.parse(raw);
        if (!parsed || typeof parsed !== 'object') {
          try { window.localStorage.removeItem(STARRED_KEY); } catch (_) {}
          return emptyStore();
        }
        if (!Number.isFinite(parsed.updatedAt) || Date.now() - parsed.updatedAt > TTL_MS) {
          try { window.localStorage.removeItem(STARRED_KEY); } catch (_) {}
          return emptyStore();
        }
        const normalized = {
          updatedAt: Date.now(),
          boards: normalizeBoards(parsed.boards),
        };
        try {
          window.localStorage.setItem(STARRED_KEY, JSON.stringify(normalized));
        } catch (_) {}
        return normalized;
      } catch (_) {
        try { window.localStorage.removeItem(STARRED_KEY); } catch (_) {}
        return emptyStore();
      }
    }

    function save(store) {
      if (!store || typeof store !== 'object') return;
      const payload = {
        updatedAt: Date.now(),
        boards: normalizeBoards(store.boards),
      };
      try {
        window.localStorage.setItem(STARRED_KEY, JSON.stringify(payload));
      } catch (_) {}
    }

    return { load, save };
  })();

  const state = {
    report: null,
    board: 'etf',
    items: [],
    filteredItems: [],
    selectedSymbol: null,
    currentBestEtf: null,
    currentUnderlyingBenchmark: null,
    rawDetailCache: new Map(),
    symbolDetailCache: new Map(),
    cacheVersion: '',
    loadedBoards: new Set(),
    preloadingBoards: new Set(),
    preloadQueue: [],
    preloadRunning: false,
    preloadNeedsRestart: false,
    activePreloadBoard: null,
    extraEtfs: [],
    extraEtfMap: new Map(),
    extraEtfsLoaded: false,
    extraEtfsLoading: false,
    extraEtfsPromise: null,
    loadingOlderHistory: new Set(),
    selectSeq: 0,
    lastRenderedTimeKind: null,
    timeframe: '1d',
    viewportBars: '150',
    farMode: 'dim', // 'dim' | 'hide'
    showHigherTf: false,
    overlays: { '1M': false, '1w': false, '1d': true, '1h': false },
    layers: Object.assign({}, DEFAULT_LAYERS),
    selectedCategories: new Set(),
    searchQuery: '',
    sortBy: 'score',
    sortDir: 'desc',
    scoreTfs: new Set(['1w', '1d']),
    sectorDedup: false,
    sectorSignals: new Set(),
    onlyTodayRec: false,
    starred: StarredStore.load(),
    fundFlowPeriod: '1d',
    catalogOpen: false,
    catalogHoverItem: null,
    catalogPinnedItem: null,
    _catalogItems: [],
    selectedLevelIds: null, // Set<string> | null
    hoverFocusIds: null,    // Set<string> | null
    selectedLeg: null,      // { id, timeframe, startTime, endTime, startTs, endTs, startPrice, endPrice } | null
    chart: null,
    candleSeries: null,
    indicatorManager: null,
    drawingManager: null,
    primitives: {
      zones: null,
      trendlinePattern: null,
      vp: null,
      climax: null,
    },
    currentBars: [],
    resizeObserver: null,
    primRafPending: false,
    focusRafPending: false,
    _overlayCache: new Map(),
    preloadDelayTimer: null,
    portraitHintDismissed: false,
    lastLayoutMode: null,
    userCollapsedInLandscape: false,
    savedSidebarCollapsed: false,
    pendingIndicators: null,
    isApplyingViewport: false,
    viewportSaveTimer: null,
    ephemeralSession: false,
    cleanMode: false,
    urlOverrideBoard: null,
    urlOverrideSymbol: null,
  };

  const els = {
    workspace: document.getElementById('workspace'),
    sidebarToggleBtn: document.getElementById('sidebarToggleBtn'),
    hdrStarBtn: document.getElementById('hdrStarBtn'),
    hdrName: document.getElementById('hdrName'),
    hdrCode: document.getElementById('hdrCode'),
    hdrPrice: document.getElementById('hdrPrice'),
    bestEtfBtn: document.getElementById('bestEtfBtn'),
    underlyingBtn: document.getElementById('underlyingBtn'),
    tfSwitcher: document.getElementById('tfSwitcher'),
    higherTfBtn: document.getElementById('higherTfBtn'),
    farModeBtn: document.getElementById('farModeBtn'),
    catalogToggleBtn: document.getElementById('catalogToggleBtn'),
    layersBtn: document.getElementById('layersBtn'),
    layersMenu: document.getElementById('layersMenu'),
    resetUserPrefsBtn: document.getElementById('resetUserPrefsBtn'),
    viewportSwitcher: document.getElementById('viewportSwitcher'),
    tfOverlayBar: document.getElementById('tfOverlayBar'),
    layersBar: document.getElementById('layersBar'),
    indicatorBtn: document.getElementById('indicatorBtn'),
    indicatorMenu: document.getElementById('indicatorMenu'),
    snapshotStatusBadge: document.getElementById('snapshotStatusBadge'),
    cacheStatusPill: document.getElementById('cacheStatusPill'),
    landscapeFullscreenBtn: document.getElementById('landscapeFullscreenBtn'),
    refreshBtn: document.getElementById('refreshBtn'),
    refreshBtnText: document.getElementById('refreshBtnText'),
    boardTabs: document.getElementById('boardTabs'),
    searchInput: document.getElementById('searchInput'),
    categoryFilters: document.getElementById('categoryFilters'),
    sortBar: document.getElementById('sortBar'),
    scoreSortWrap: document.getElementById('scoreSortWrap'),
    scoreSortBtn: document.getElementById('scoreSortBtn'),
    scoreTfDropdownBtn: document.getElementById('scoreTfDropdownBtn'),
    scoreTfMenu: document.getElementById('scoreTfMenu'),
    fundFlowSortWrap: document.getElementById('fundFlowSortWrap'),
    fundFlowSortBtn: document.getElementById('fundFlowSortBtn'),
    fundFlowPeriodBtn: document.getElementById('fundFlowPeriodBtn'),
    fundFlowMenu: document.getElementById('fundFlowMenu'),
    etfList: document.getElementById('etfList'),
    drawingToolbar: document.getElementById('drawingToolbar'),
    chartWrapper: document.getElementById('chartWrapper'),
    mobilePortraitHint: document.getElementById('mobilePortraitHint'),
    portraitEnterLandscapeBtn: document.getElementById('portraitEnterLandscapeBtn'),
    portraitHintDismissBtn: document.getElementById('portraitHintDismissBtn'),
    chartContainer: document.getElementById('chartContainer'),
    ohlcHud: document.getElementById('ohlcHud'),
    levelPopover: document.getElementById('levelPopover'),
    chartLoading: document.getElementById('chartLoading'),
    catalogDrawer: document.getElementById('catalogDrawer'),
    catalogSummary: document.getElementById('catalogSummary'),
    catalogCloseBtn: document.getElementById('catalogCloseBtn'),
    catalogList: document.getElementById('catalogList'),
    coldStartNotice: document.getElementById('coldStartNotice'),
    coldStartNoticeText: document.getElementById('coldStartNoticeText'),
    coldStartNoticeClose: document.getElementById('coldStartNoticeClose'),
    toast: document.getElementById('toast'),
  };

  function collectUserPrefs() {
    const enabledInds = state.indicatorManager
      ? state.indicatorManager.getEnabled()
      : (state.pendingIndicators || Object.assign({}, DEFAULT_INDICATORS));
    return {
      board: state.board,
      selectedSymbol: state.selectedSymbol || null,
      timeframe: state.timeframe,
      sortBy: state.sortBy,
      sortDir: state.sortDir,
      scoreTfs: Array.from(state.scoreTfs),
      fundFlowPeriod: state.fundFlowPeriod,
      sectorDedup: Boolean(state.sectorDedup),
      selectedCategories: Array.from(state.selectedCategories),
      sectorSignals: Array.from(state.sectorSignals),
      onlyTodayRec: Boolean(state.onlyTodayRec),
      showHigherTf: Boolean(state.showHigherTf),
      farMode: state.farMode,
      viewportBars: state.viewportBars,
      layers: Object.assign({}, state.layers),
      sidebarCollapsed: els.workspace ? els.workspace.classList.contains('sidebar-collapsed') : Boolean(state.savedSidebarCollapsed),
      catalogOpen: Boolean(state.catalogOpen),
      activeIndicators: Object.assign({}, enabledInds),
    };
  }

  function saveUserPrefs() {
    if (state.ephemeralSession) return;
    UserPrefsStore.savePrefs(collectUserPrefs());
  }

  function syncIndicatorMenuUI() {
    if (!els.indicatorMenu || !state.indicatorManager) return;
    const enabled = state.indicatorManager.getEnabled();
    for (const cb of els.indicatorMenu.querySelectorAll('input[data-ind]')) {
      cb.checked = Boolean(enabled[cb.dataset.ind]);
    }
  }

  function syncAllUIFromState() {
    if (els.boardTabs) {
      for (const tab of els.boardTabs.querySelectorAll('.board-tab')) {
        tab.classList.toggle('active', tab.dataset.board === state.board);
      }
    }
    if (els.tfSwitcher) {
      for (const btn of els.tfSwitcher.querySelectorAll('.tf-btn')) {
        btn.classList.toggle('active', btn.dataset.tf === state.timeframe);
      }
    }
    if (els.farModeBtn) {
      const isHide = state.farMode === 'hide';
      els.farModeBtn.textContent = isHide ? '远端: 隐藏' : '远端: 淡化';
      els.farModeBtn.classList.toggle('active-hide', isHide);
    }
    if (els.viewportSwitcher) {
      for (const b of els.viewportSwitcher.querySelectorAll('.seg-btn')) {
        b.classList.toggle('active', b.dataset.bars === state.viewportBars);
      }
    }
    if (els.layersBar) {
      for (const chip of els.layersBar.querySelectorAll('.layer-chip')) {
        chip.classList.toggle('active', Boolean(state.layers[chip.dataset.layer]));
      }
    }
    if (els.scoreTfMenu) {
      for (const cb of els.scoreTfMenu.querySelectorAll('input[type="checkbox"]')) {
        cb.checked = state.scoreTfs.has(cb.value);
      }
    }
    if (els.fundFlowMenu) {
      for (const node of els.fundFlowMenu.querySelectorAll('.fund-flow-item')) {
        node.classList.toggle('active', node.dataset.period === state.fundFlowPeriod);
      }
    }
    applyHigherTfToOverlays();
    syncOverlayButtonsState();
    renderCategoryFilters();
    syncSectorUI();
    syncTimeframeAvailability();
    syncIndicatorMenuUI();
    renderCatalogDrawer();
  }

  function restoreUserPrefs() {
    const prefs = UserPrefsStore.loadPrefs();
    if (!prefs) return;

    if (prefs.board === 'etf' || prefs.board === 'sector' || prefs.board === 'index') {
      state.board = prefs.board;
    }
    if (typeof prefs.selectedSymbol === 'string' && prefs.selectedSymbol.trim()) {
      state.selectedSymbol = prefs.selectedSymbol.trim();
    }
    if (prefs.timeframe === '1M' || prefs.timeframe === '1w' || prefs.timeframe === '1d' || prefs.timeframe === '1h') {
      state.timeframe = prefs.timeframe;
    }
    if (typeof prefs.sortBy === 'string' && SORT_LABELS[prefs.sortBy]) {
      state.sortBy = prefs.sortBy;
    }
    if (prefs.sortDir === 'asc' || prefs.sortDir === 'desc') {
      state.sortDir = prefs.sortDir;
    }
    if (Array.isArray(prefs.scoreTfs)) {
      const valid = prefs.scoreTfs.filter((tf) => tf === '1M' || tf === '1w' || tf === '1d' || tf === '1h');
      state.scoreTfs = new Set(valid.length > 0 ? valid : ['1w', '1d']);
    }
    if (typeof prefs.fundFlowPeriod === 'string' && ['1d', '3d', '5d', '10d', '20d'].includes(prefs.fundFlowPeriod)) {
      state.fundFlowPeriod = prefs.fundFlowPeriod;
    }
    if (typeof prefs.sectorDedup === 'boolean') {
      state.sectorDedup = prefs.sectorDedup;
    }
    if (Array.isArray(prefs.selectedCategories)) {
      state.selectedCategories = new Set(prefs.selectedCategories.filter((c) => typeof c === 'string' && c !== 'all'));
    }
    if (Array.isArray(prefs.sectorSignals)) {
      state.sectorSignals = new Set(prefs.sectorSignals.filter((s) => s === 'accumulation' || s === 'distribution'));
    }
    if (typeof prefs.onlyTodayRec === 'boolean') {
      state.onlyTodayRec = prefs.onlyTodayRec;
    }
    if (typeof prefs.showHigherTf === 'boolean') {
      state.showHigherTf = prefs.showHigherTf;
    }
    if (prefs.farMode === 'dim' || prefs.farMode === 'hide') {
      state.farMode = prefs.farMode;
    }
    if (prefs.viewportBars === '150' || prefs.viewportBars === '250' || prefs.viewportBars === 'all') {
      state.viewportBars = prefs.viewportBars;
    }
    if (prefs.layers && typeof prefs.layers === 'object') {
      const merged = Object.assign({}, DEFAULT_LAYERS);
      for (const k of Object.keys(DEFAULT_LAYERS)) {
        if (Object.prototype.hasOwnProperty.call(prefs.layers, k)) {
          merged[k] = Boolean(prefs.layers[k]);
        }
      }
      state.layers = merged;
    }
    if (typeof prefs.catalogOpen === 'boolean') {
      state.catalogOpen = prefs.catalogOpen;
    }
    if (typeof prefs.sidebarCollapsed === 'boolean') {
      state.savedSidebarCollapsed = prefs.sidebarCollapsed;
      if (isMobileLandscape()) {
        state.userCollapsedInLandscape = prefs.sidebarCollapsed;
      }
    }
    if (prefs.activeIndicators && typeof prefs.activeIndicators === 'object') {
      if (Array.isArray(prefs.activeIndicators)) {
        const indMap = {};
        for (const k of Object.keys(DEFAULT_INDICATORS)) indMap[k] = prefs.activeIndicators.includes(k);
        state.pendingIndicators = indMap;
      } else {
        const indMap = Object.assign({}, DEFAULT_INDICATORS);
        for (const k of Object.keys(DEFAULT_INDICATORS)) {
          if (Object.prototype.hasOwnProperty.call(prefs.activeIndicators, k)) {
            indMap[k] = Boolean(prefs.activeIndicators[k]);
          }
        }
        state.pendingIndicators = indMap;
      }
    }
  }

  function parseUrlLaunchParams() {
    let params;
    try {
      params = new URLSearchParams(window.location.search || '');
    } catch (_) {
      return null;
    }
    const rawBoard = (params.get('board') || '').trim().toLowerCase();
    const board = (rawBoard === 'etf' || rawBoard === 'sector' || rawBoard === 'index') ? rawBoard : null;
    const rawSymbol = (params.get('symbol') || '').trim();
    const symbol = rawSymbol || null;
    const rawTf = (params.get('tf') || '').trim();
    const tf = (rawTf === '1M' || rawTf === '1w' || rawTf === '1d' || rawTf === '1h') ? rawTf : null;
    const rawHigher = (params.get('higher_tf') || '').trim().toLowerCase();
    const higherTf = (rawHigher === '1' || rawHigher === 'true')
      ? true
      : ((rawHigher === '0' || rawHigher === 'false') ? false : null);
    const rawClean = (params.get('clean') || '').trim().toLowerCase();
    const clean = rawClean === '1' || rawClean === 'true';
    return { board, symbol, tf, higherTf, clean };
  }

  function applyUrlLaunchParams() {
    const p = parseUrlLaunchParams();
    if (!p) return;
    if (p.board || p.symbol || p.clean) {
      // 仅用于本次会话直达渲染，不覆盖 localStorage 中保存的用户偏好
      state.ephemeralSession = true;
    }
    if (p.board) {
      state.board = p.board;
      state.urlOverrideBoard = p.board;
    }
    if (p.symbol) {
      state.selectedSymbol = p.symbol;
      state.urlOverrideSymbol = p.symbol;
    }
    if (p.tf) {
      state.timeframe = p.tf;
    }
    if (p.higherTf !== null) {
      state.showHigherTf = p.higherTf;
    }
    if (p.clean) {
      state.cleanMode = true;
      state.savedSidebarCollapsed = true;
      state.catalogOpen = false;
      if (document.body) document.body.classList.add('agent-clean-mode');
      if (els.coldStartNotice) els.coldStartNotice.classList.add('hidden');
      if (els.mobilePortraitHint) els.mobilePortraitHint.classList.add('hidden');
    }
  }

  async function resetAllUserPrefs() {
    UserPrefsStore.clearAll();
    state.board = 'etf';
    state.timeframe = '1d';
    state.sortBy = 'score';
    state.sortDir = 'desc';
    state.scoreTfs = new Set(['1w', '1d']);
    state.fundFlowPeriod = '1d';
    state.sectorDedup = false;
    state.selectedCategories = new Set();
    state.sectorSignals = new Set();
    state.onlyTodayRec = false;
    state.showHigherTf = false;
    state.farMode = 'dim';
    state.viewportBars = '150';
    state.layers = Object.assign({}, DEFAULT_LAYERS);
    state.catalogOpen = false;
    state.catalogHoverItem = null;
    state.catalogPinnedItem = null;
    state.selectedLevelIds = null;
    state.hoverFocusIds = null;
    state.selectedLeg = null;
    hideLevelPopover();
    state.searchQuery = '';
    state.savedSidebarCollapsed = false;
    state.userCollapsedInLandscape = false;
    state.pendingIndicators = Object.assign({}, DEFAULT_INDICATORS);

    if (els.searchInput) els.searchInput.value = '';
    if (state.indicatorManager) {
      state.indicatorManager.setEnabledMap(DEFAULT_INDICATORS);
    }

    if (els.workspace && els.sidebarToggleBtn) {
      const collapse = isMobilePortrait();
      els.workspace.classList.toggle('sidebar-collapsed', collapse);
      els.sidebarToggleBtn.textContent = collapse ? '▶' : '◀';
    }

    syncAllUIFromState();
    state.items = getBoardItems(state.report, state.board);
    applyFilters();

    if (state.filteredItems.length > 0) {
      await selectSymbol(getItemId(state.filteredItems[0]));
    } else {
      state.selectedSymbol = null;
      applyViewportRange(state.currentBars);
      refreshPrimitivesOnly();
    }

    closeAllDropdowns();
    showToast('已恢复默认设置', 2200);
  }

  let toastTimer = null;
  function showToast(msg, durationMs) {
    els.toast.textContent = msg;
    els.toast.classList.remove('hidden');
    if (toastTimer) clearTimeout(toastTimer);
    toastTimer = setTimeout(() => {
      els.toast.classList.add('hidden');
    }, durationMs || 2800);
  }

  let coldStartTimer = null;
  let coldStartFadeTimer = null;
  function hideColdStartNotice() {
    if (coldStartTimer) {
      clearTimeout(coldStartTimer);
      coldStartTimer = null;
    }
    if (coldStartFadeTimer) {
      clearTimeout(coldStartFadeTimer);
      coldStartFadeTimer = null;
    }
    if (!els.coldStartNotice || els.coldStartNotice.classList.contains('hidden')) return;
    els.coldStartNotice.classList.add('is-fading');
    coldStartFadeTimer = setTimeout(() => {
      if (els.coldStartNotice) {
        els.coldStartNotice.classList.add('hidden');
        els.coldStartNotice.classList.remove('is-fading');
      }
      coldStartFadeTimer = null;
    }, 280);
  }

  function showColdStartNotice(text, autoHideMs) {
    if (state.cleanMode || !els.coldStartNotice) return;
    if (coldStartTimer) {
      clearTimeout(coldStartTimer);
      coldStartTimer = null;
    }
    if (coldStartFadeTimer) {
      clearTimeout(coldStartFadeTimer);
      coldStartFadeTimer = null;
    }
    if (els.coldStartNoticeText && text) {
      els.coldStartNoticeText.textContent = text;
    }
    els.coldStartNotice.classList.remove('is-fading', 'hidden');
    if (autoHideMs > 0) {
      coldStartTimer = setTimeout(() => {
        coldStartTimer = null;
        hideColdStartNotice();
      }, autoHideMs);
    }
  }

  function isCoarsePointer() {
    return Boolean(window.matchMedia && window.matchMedia('(pointer: coarse)').matches);
  }

  function isMobilePortrait() {
    return Boolean(window.matchMedia && window.matchMedia('(max-width: 767px) and (orientation: portrait)').matches);
  }

  function isMobileLandscape() {
    return Boolean(
      window.matchMedia &&
        window.matchMedia('(max-width: 960px) and (orientation: landscape), (max-height: 540px) and (orientation: landscape)').matches
    );
  }

  function getHitTolerance() {
    return isCoarsePointer() ? 12 : 8;
  }

  function getFullscreenElement() {
    return document.fullscreenElement || document.webkitFullscreenElement || null;
  }

  function syncFullscreenBtn() {
    if (!els.landscapeFullscreenBtn) return;
    const isFs = Boolean(getFullscreenElement());
    els.landscapeFullscreenBtn.textContent = isFs ? '退出全屏' : '横屏全屏';
    els.landscapeFullscreenBtn.title = isFs ? '退出全屏看盘' : '进入横屏全屏看盘';
  }

  function applyMobileLayoutState() {
    const portrait = isMobilePortrait();
    const landscape = isMobileLandscape();
    const nextMode = portrait ? 'portrait' : (landscape ? 'landscape' : 'desktop');
    const modeChanged = state.lastLayoutMode !== nextMode;

    if (els.workspace && els.sidebarToggleBtn) {
      if (state.cleanMode) {
        els.workspace.classList.add('sidebar-collapsed');
        els.sidebarToggleBtn.textContent = '▶';
      } else if (portrait && modeChanged) {
        els.workspace.classList.add('sidebar-collapsed');
        els.sidebarToggleBtn.textContent = '▶';
      } else if (landscape && modeChanged) {
        const shouldCollapse = Boolean(state.userCollapsedInLandscape);
        els.workspace.classList.toggle('sidebar-collapsed', shouldCollapse);
        els.sidebarToggleBtn.textContent = shouldCollapse ? '▶' : '◀';
      } else if (nextMode === 'desktop' && modeChanged && state.lastLayoutMode === 'portrait') {
        els.workspace.classList.remove('sidebar-collapsed');
        els.sidebarToggleBtn.textContent = '◀';
      }
    }

    if (els.mobilePortraitHint) {
      const showHint = !state.cleanMode && portrait && !state.portraitHintDismissed;
      els.mobilePortraitHint.classList.toggle('hidden', !showHint);
    }

    state.lastLayoutMode = nextMode;

    window.requestAnimationFrame(() => {
      if (state.chart && els.chartContainer) {
        const rect = els.chartContainer.getBoundingClientRect();
        if (rect.width > 0 && rect.height > 0) {
          state.chart.resize(Math.floor(rect.width), Math.floor(rect.height));
        }
      }
    });
  }

  async function enterLandscapeFullscreen() {
    const root = document.documentElement;
    const unsupportedMsg = '请关闭竖排锁定并横置手机；或添加到主屏幕获得横屏全屏体验';
    let enteredFs = Boolean(getFullscreenElement());

    if (!enteredFs) {
      const reqFs = root.requestFullscreen || root.webkitRequestFullscreen;
      if (typeof reqFs === 'function') {
        try {
          const ret = reqFs.call(root);
          if (ret && typeof ret.then === 'function') await ret;
          enteredFs = true;
        } catch (_) {
          enteredFs = false;
        }
      }
    }

    let locked = false;
    if (window.screen && window.screen.orientation && typeof window.screen.orientation.lock === 'function') {
      try {
        await window.screen.orientation.lock('landscape');
        locked = true;
      } catch (_) {
        locked = false;
      }
    }

    syncFullscreenBtn();
    applyMobileLayoutState();

    if (!enteredFs || (!locked && isMobilePortrait())) {
      showToast(unsupportedMsg, 4500);
    }
  }

  async function toggleLandscapeFullscreen() {
    if (getFullscreenElement()) {
      const exitFs = document.exitFullscreen || document.webkitExitFullscreen;
      if (typeof exitFs === 'function') {
        try {
          const ret = exitFs.call(document);
          if (ret && typeof ret.then === 'function') await ret;
        } catch (_) {}
      }
      if (window.screen && window.screen.orientation && typeof window.screen.orientation.unlock === 'function') {
        try {
          window.screen.orientation.unlock();
        } catch (_) {}
      }
      syncFullscreenBtn();
      applyMobileLayoutState();
      return;
    }
    await enterLandscapeFullscreen();
  }

  function formatBjTime(unixSec) {
    const dt = new Date(unixSec * 1000);
    const fmt = new Intl.DateTimeFormat('zh-CN', {
      timeZone: 'Asia/Shanghai',
      year: 'numeric',
      month: '2-digit',
      day: '2-digit',
      hour: '2-digit',
      minute: '2-digit',
      hour12: false,
    });
    const parts = fmt.formatToParts(dt).reduce((acc, p) => {
      acc[p.type] = p.value;
      return acc;
    }, {});
    return `${parts.year}-${parts.month}-${parts.day} ${parts.hour}:${parts.minute}`;
  }

  function formatChartTime(timeVal) {
    if (typeof timeVal === 'number') return formatBjTime(timeVal);
    if (typeof timeVal === 'string') return timeVal;
    if (timeVal && typeof timeVal === 'object' && 'year' in timeVal) {
      const m = String(timeVal.month).padStart(2, '0');
      const d = String(timeVal.day).padStart(2, '0');
      return `${timeVal.year}-${m}-${d}`;
    }
    return String(timeVal || '');
  }

  function getActiveCatalogItem() {
    if (!state.catalogOpen) return null;
    return state.catalogHoverItem || state.catalogPinnedItem || null;
  }

  function getActiveFocusedIds() {
    const activeCat = getActiveCatalogItem();
    if (!state.hoverFocusIds && !state.selectedLevelIds && !activeCat) return null;
    const merged = new Set();
    if (state.selectedLevelIds) {
      for (const id of state.selectedLevelIds) merged.add(id);
    }
    if (state.hoverFocusIds) {
      for (const id of state.hoverFocusIds) merged.add(id);
    }
    if (activeCat) {
      if (activeCat.id) merged.add(activeCat.id);
      if (activeCat.pattern_id) merged.add(activeCat.pattern_id);
    }
    return merged.size > 0 ? merged : null;
  }

  function setsEqual(a, b) {
    if (a === b) return true;
    if (!a || !b) return false;
    if (a.size !== b.size) return false;
    for (const v of a) {
      if (!b.has(v)) return false;
    }
    return true;
  }

  function cleanLevelLabel(raw) {
    let text = window.PALabelRegistry ? window.PALabelRegistry.normalizePatternLabel(raw) : String(raw || '');
    text = text.replace(/\s*\([^)]*(?:触|bar|根)[^)]*\)/gi, '').trim();
    return text || '关键位';
  }

  function tfLabel(tf) {
    if (tf === '1M') return '月线';
    if (tf === '1w') return '周线';
    if (tf === '1d') return '日线';
    if (tf === '1h') return '1H';
    return tf || '';
  }

  function hideLevelPopover() {
    els.levelPopover.classList.add('hidden');
    els.levelPopover.innerHTML = '';
  }

  function escapeHtml(str) {
    return String(str || '')
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
  }

  function showLevelPopover(x, y, hits) {
    if (!hits || hits.length === 0) {
      hideLevelPopover();
      return;
    }
    const rowsHtml = hits.slice(0, 6).map(({ level: lv }) => {
      if (lv.kind === 'candle_pattern') {
        const dirMap = {
          bull: { cls: 'cp-bull', text: '看涨' },
          bear: { cls: 'cp-bear', text: '看跌' },
          neutral: { cls: 'cp-neutral', text: '中性' },
        };
        const dirInfo = dirMap[lv.direction] || dirMap.neutral;
        const name = lv.timeframe
          ? `${tfLabel(lv.timeframe)} · ${escapeHtml(lv.label || '极端K线形态')}`
          : escapeHtml(lv.label || '极端K线形态');
        const metrics = [];
        if (lv.wick_ratio !== undefined && lv.wick_ratio !== null && Number.isFinite(Number(lv.wick_ratio))) {
          metrics.push(`影线/实体比 ${Number(lv.wick_ratio).toFixed(2)}`);
        }
        if (lv.strength !== undefined && lv.strength !== null && Number.isFinite(Number(lv.strength))) {
          metrics.push(`强度 ${Number(lv.strength).toFixed(2)}`);
        }
        if (lv.price_ref !== undefined && lv.price_ref !== null && Number.isFinite(Number(lv.price_ref))) {
          metrics.push(`收盘 ${Number(lv.price_ref).toFixed(3)}`);
        }
        const descHtml = lv.desc ? `<div class="popover-desc">${escapeHtml(lv.desc)}</div>` : '';
        return `
          <div class="popover-row">
            <div class="popover-top">
              <span class="popover-name">${name}</span>
              <span class="inter-badge ${dirInfo.cls}">${dirInfo.text}</span>
            </div>
            <div class="popover-price">${metrics.join(' · ')}</div>
            ${descHtml}
          </div>
        `;
      }

      const cleanLbl = cleanLevelLabel(lv.label);
      const lblWithInv = lv.invalidated && !cleanLbl.includes('已失效') ? `${cleanLbl}（已失效）` : cleanLbl;
      const name = !lv.timeframe || lblWithInv.startsWith(tfLabel(lv.timeframe))
        ? lblWithInv
        : `${tfLabel(lv.timeframe)} · ${lblWithInv}`;
      const priceStr = lv.kind === 'band'
        ? `${Number(lv.price_low).toFixed(3)} - ${Number(lv.price_high).toFixed(3)}`
        : `${Number(lv.price_ref).toFixed(3)}`;
      const hasInter = lv.interaction && lv.interaction !== 'none' && lv.interaction_label;
      const badgeHtml = hasInter
        ? `<span class="inter-badge ${lv.interaction}">${lv.interaction_label}</span>`
        : '';
      return `
        <div class="popover-row">
          <div class="popover-top">
            <span class="popover-name">${name}</span>
            ${badgeHtml}
          </div>
          <div class="popover-price">${priceStr}</div>
        </div>
      `;
    }).join('');

    els.levelPopover.innerHTML = rowsHtml;
    els.levelPopover.classList.remove('hidden');

    const wrapRect = els.chartWrapper.getBoundingClientRect();
    const popRect = els.levelPopover.getBoundingClientRect();
    const pad = 10;
    let left = x + 14;
    let top = y - 12;
    if (left + popRect.width > wrapRect.width - pad) {
      left = Math.max(pad, x - popRect.width - 14);
    }
    left = Math.max(pad, Math.min(left, wrapRect.width - popRect.width - pad));
    if (top + popRect.height > wrapRect.height - pad) {
      top = Math.max(pad, wrapRect.height - popRect.height - pad);
    }
    if (top < pad) top = pad;
    els.levelPopover.style.left = `${Math.round(left)}px`;
    els.levelPopover.style.top = `${Math.round(top)}px`;
  }

  function initChart() {
    if (state.chart) return;
    const LWC = window.LightweightCharts;
    if (!LWC) {
      showToast('Lightweight Charts v5 未加载，请检查本地 vendor 文件！', 6000);
      return;
    }

    const chart = LWC.createChart(els.chartContainer, {
      layout: {
        background: { type: LWC.ColorType.Solid, color: '#131722' },
        textColor: '#a3a8b8',
        fontFamily: '-apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang SC", sans-serif',
        fontSize: 11,
      },
      grid: {
        vertLines: { color: 'rgba(42, 46, 57, 0.48)' },
        horzLines: { color: 'rgba(42, 46, 57, 0.48)' },
      },
      crosshair: {
        mode: LWC.CrosshairMode.Normal,
        vertLine: { color: 'rgba(144, 164, 174, 0.42)', labelBackgroundColor: '#2962ff' },
        horzLine: { color: 'rgba(144, 164, 174, 0.42)', labelBackgroundColor: '#2962ff' },
      },
      rightPriceScale: {
        borderColor: '#262b38',
        scaleMargins: { top: 0.05, bottom: 0.16 },
      },
      timeScale: {
        borderColor: '#262b38',
        timeVisible: true,
        secondsVisible: false,
        rightOffset: 14,
        barSpacing: 7,
        tickMarkFormatter: (time, tickMarkType) => {
          if (typeof time === 'number') {
            const dt = new Date(time * 1000);
            const parts = new Intl.DateTimeFormat('zh-CN', {
              timeZone: 'Asia/Shanghai',
              month: '2-digit',
              day: '2-digit',
              hour: '2-digit',
              minute: '2-digit',
              hour12: false,
            }).formatToParts(dt).reduce((acc, p) => {
              acc[p.type] = p.value;
              return acc;
            }, {});
            if (tickMarkType <= 2) return `${parts.month}-${parts.day}`;
            return `${parts.hour}:${parts.minute}`;
          }
          return null;
        },
      },
      localization: {
        locale: 'zh-CN',
        timeFormatter: (time) => formatChartTime(time),
      },
    });

    const candleSeries = chart.addSeries(LWC.CandlestickSeries, {
      upColor: UP_COLOR,
      downColor: DOWN_COLOR,
      borderUpColor: UP_COLOR,
      borderDownColor: DOWN_COLOR,
      wickUpColor: UP_COLOR,
      wickDownColor: DOWN_COLOR,
      priceFormat: { type: 'price', precision: 3, minMove: 0.001 },
    }, 0);

    const indicatorManager = new window.OfflineIndicatorManager(chart);
    const drawingManager = new window.UserDrawingsManager({
      chart,
      series: candleSeries,
      container: els.chartContainer,
      onToolChange: (tool) => {
        for (const b of els.drawingToolbar.querySelectorAll('.draw-btn[data-tool]')) {
          b.classList.toggle('active', b.dataset.tool === tool);
        }
      },
      onStatus: (msg) => showToast(msg, 1800),
    });

    const zonesPrim = new window.HorizontalZonePrimitive();
    const tpPrim = new window.TrendlinePatternPrimitive();
    const vpPrim = new window.VolumeProfilePrimitive();
    const climaxPrim = new window.ClimaxHighlighterPrimitive();

    candleSeries.attachPrimitive(zonesPrim);
    candleSeries.attachPrimitive(vpPrim);
    candleSeries.attachPrimitive(tpPrim);
    candleSeries.attachPrimitive(climaxPrim);

    const ro = new ResizeObserver((entries) => {
      for (const entry of entries) {
        const { width, height } = entry.contentRect;
        if (width > 0 && height > 0) {
          chart.applyOptions({ width: Math.floor(width), height: Math.floor(height) });
        }
      }
    });
    ro.observe(els.chartContainer);

    state.chart = chart;
    state.candleSeries = candleSeries;
    state.indicatorManager = indicatorManager;
    state.drawingManager = drawingManager;
    state.primitives = { zones: zonesPrim, trendlinePattern: tpPrim, vp: vpPrim, climax: climaxPrim };
    state.resizeObserver = ro;

    chart.timeScale().subscribeVisibleLogicalRangeChange((range) => {
      if (state.timeframe === '1d' && range && range.from < 80 && state.selectedSymbol) {
        const detail = state.symbolDetailCache.get(state.selectedSymbol);
        if (detail) loadOlderDailyHistory(detail, false);
      }
      if (state.isApplyingViewport) return;
      if (!state.selectedSymbol || !state.timeframe || !range) return;
      if (!Number.isFinite(range.from) || !Number.isFinite(range.to) || (range.to - range.from) < 5) return;
      if (state.viewportSaveTimer) clearTimeout(state.viewportSaveTimer);
      const sym = state.selectedSymbol;
      const tf = state.timeframe;
      state.viewportSaveTimer = setTimeout(() => {
        state.viewportSaveTimer = null;
        if (!state.ephemeralSession) {
          UserPrefsStore.setViewport(sym, tf, range);
        }
      }, 250);
    });

    bindChartHitEvents();

    chart.subscribeCrosshairMove((param) => {
      if (!els.ohlcHud) return;
      if (!param || !param.time || !param.point || param.point.x < 0 || param.point.y < 0) {
        els.ohlcHud.classList.add('hidden');
        return;
      }
      const bar = param.seriesData ? param.seriesData.get(candleSeries) : null;
      if (!bar || !Number.isFinite(bar.close)) {
        els.ohlcHud.classList.add('hidden');
        return;
      }
      const bars = state.currentBars;
      let idx = -1;
      if (Array.isArray(bars) && bars.length > 0) {
        const rawTime = param.time;
        const normTime =
          rawTime && typeof rawTime === 'object' && 'year' in rawTime
            ? `${rawTime.year}-${String(rawTime.month).padStart(2, '0')}-${String(rawTime.day).padStart(2, '0')}`
            : rawTime;
        if (!bars._timeMap || bars._timeMapLen !== bars.length) {
          const map = new Map();
          for (let i = 0; i < bars.length; i++) {
            map.set(bars[i].time, i);
          }
          bars._timeMap = map;
          bars._timeMapLen = bars.length;
        }
        if (bars._timeMap.has(normTime)) {
          idx = bars._timeMap.get(normTime);
        } else if (normTime !== rawTime && bars._timeMap.has(rawTime)) {
          idx = bars._timeMap.get(rawTime);
        } else {
          for (let i = 0; i < bars.length; i++) {
            const bt = bars[i].time;
            if (bt === normTime || bt === rawTime) {
              idx = i;
              break;
            }
            if (bt && typeof bt === 'object' && 'year' in bt) {
              const btStr = `${bt.year}-${String(bt.month).padStart(2, '0')}-${String(bt.day).padStart(2, '0')}`;
              if (btStr === normTime) {
                idx = i;
                break;
              }
            }
          }
        }
      }
      const prevClose = idx > 0 ? Number(bars[idx - 1].close) : Number(bar.open);
      const chgPct = prevClose > 0 ? ((Number(bar.close) - prevClose) / prevClose) * 100 : 0;
      const chgCls = chgPct >= 0 ? 'up-text' : 'down-text';
      const chgSign = chgPct >= 0 ? '+' : '';

      const latestClose = bars && bars.length > 0 ? Number(bars[bars.length - 1].close) : Number(bar.close);
      const distPct = bar.close > 0 ? ((latestClose - bar.close) / bar.close) * 100 : 0;
      const distCls = distPct >= 0 ? 'up-text' : 'down-text';
      const distSign = distPct >= 0 ? '+' : '';
      const timeStr = formatChartTime(param.time);
      els.ohlcHud.innerHTML = `${timeStr} &nbsp; 开 ${Number(bar.open).toFixed(3)} &nbsp; 高 ${Number(bar.high).toFixed(3)} &nbsp; 低 ${Number(bar.low).toFixed(3)} &nbsp; 收 ${Number(bar.close).toFixed(3)} &nbsp; 涨跌 <span class="${chgCls}">${chgSign}${chgPct.toFixed(2)}%</span> &nbsp; 距今 <span class="${distCls}">${distSign}${distPct.toFixed(2)}%</span>`;
      els.ohlcHud.classList.remove('hidden');
    });
  }

  function isPointerMode() {
    return !state.drawingManager || state.drawingManager._tool === 'select';
  }

  function bindChartHitEvents() {
    let hoverRaf = false;
    let lastClientX = 0;
    let lastClientY = 0;
    let downX = 0;
    let downY = 0;

    els.chartContainer.addEventListener('mousemove', (e) => {
      if (!isPointerMode() || !window.PAHitRegistry) return;
      lastClientX = e.clientX;
      lastClientY = e.clientY;
      if (hoverRaf) return;
      hoverRaf = true;
      window.requestAnimationFrame(() => {
        hoverRaf = false;
        if (!isPointerMode()) return;
        const rect = els.chartContainer.getBoundingClientRect();
        const x = lastClientX - rect.left;
        const y = lastClientY - rect.top;
        const hits = window.PAHitRegistry.hitTest(x, y, getHitTolerance());
        const nextSet = hits.length > 0 ? new Set(hits.map((h) => h.level.id)) : null;
        els.chartContainer.style.cursor = nextSet ? 'pointer' : 'default';
        if (!setsEqual(state.hoverFocusIds, nextSet)) {
          state.hoverFocusIds = nextSet;
          updatePrimitivesFocusOnly();
        }
      });
    });

    els.chartContainer.addEventListener('mouseleave', () => {
      if (els.ohlcHud) els.ohlcHud.classList.add('hidden');
      if (state.hoverFocusIds) {
        state.hoverFocusIds = null;
        updatePrimitivesFocusOnly();
      }
      if (isPointerMode()) {
        els.chartContainer.style.cursor = 'default';
      }
    });

    els.chartContainer.addEventListener('mousedown', (e) => {
      if (e.button !== 0) return;
      downX = e.clientX;
      downY = e.clientY;
    });

    const PATTERN_LEVEL_TYPES = new Set([
      'pattern_structure',
      'pattern_top_bottom',
      'pattern_neckline',
      'pattern_measured_move',
      'pattern_origin',
      'pattern_upper',
      'pattern_lower',
    ]);

    function buildPatternLegFromHits(nonLegHits) {
      const patHit = nonLegHits.find((h) => {
        const lv = h && h.level;
        if (!lv) return false;
        return Boolean(lv.pattern_id || PATTERN_LEVEL_TYPES.has(lv.type) || lv.geometry_kind);
      });
      if (!patHit) return null;

      const detail = state.symbolDetailCache.get(state.selectedSymbol);
      const tfs = detail && detail.timeframes ? detail.timeframes : null;
      if (!tfs) return null;

      const lv = patHit.level;
      const tfOrder = [];
      if (lv.timeframe && tfs[lv.timeframe]) tfOrder.push(lv.timeframe);
      if (state.timeframe && !tfOrder.includes(state.timeframe) && tfs[state.timeframe]) tfOrder.push(state.timeframe);
      for (const k of Object.keys(tfs)) {
        if (!tfOrder.includes(k)) tfOrder.push(k);
      }

      let matchedPat = null;
      let matchedTf = lv.timeframe || state.timeframe || '1d';
      for (const tfKey of tfOrder) {
        const pats = (tfs[tfKey] && tfs[tfKey].patterns) || [];
        const found = pats.find((p) => {
          if (!p || !p.id) return false;
          if (lv.pattern_id && p.id === lv.pattern_id) return true;
          return Boolean(lv.id && String(lv.id).includes(String(p.id)));
        });
        if (found) {
          matchedPat = found;
          matchedTf = tfKey;
          break;
        }
      }
      if (!matchedPat) return null;

      const reg = window.PALabelRegistry;
      const parseTs = reg && reg.parseTimeToTs ? reg.parseTimeToTs : (t) => Number(t);
      const rawPts = []
        .concat(matchedPat.points || [])
        .concat(matchedPat.upper_points || [])
        .concat(matchedPat.lower_points || [])
        .concat(matchedPat.curve_points || [])
        .concat(matchedPat.neckline_points || []);

      let startTs = Infinity;
      let endTs = -Infinity;
      let startTime = null;
      let endTime = null;
      let minPrice = Infinity;
      let maxPrice = -Infinity;
      let startPtPrice = null;
      let endPtPrice = null;

      for (const pt of rawPts) {
        if (!pt) continue;
        const tVal = pt.exact_1d_time !== undefined ? pt.exact_1d_time : pt.time;
        const ts = parseTs(tVal);
        const px = Number(pt.price);
        if (Number.isFinite(ts)) {
          if (ts < startTs) {
            startTs = ts;
            startTime = normTimeVal(tVal);
            if (Number.isFinite(px)) startPtPrice = px;
          }
          if (ts > endTs) {
            endTs = ts;
            endTime = normTimeVal(tVal);
            if (Number.isFinite(px)) endPtPrice = px;
          }
        }
        if (Number.isFinite(px)) {
          if (px < minPrice) minPrice = px;
          if (px > maxPrice) maxPrice = px;
        }
      }

      if (!Number.isFinite(startTs) || !Number.isFinite(endTs)) {
        const sTs = parseTs(matchedPat.start_ts !== undefined ? matchedPat.start_ts : matchedPat.start_time);
        const eTs = parseTs(matchedPat.end_ts !== undefined ? matchedPat.end_ts : matchedPat.end_time);
        if (Number.isFinite(sTs) && Number.isFinite(eTs)) {
          startTs = Math.min(sTs, eTs);
          endTs = Math.max(sTs, eTs);
          startTime = normTimeVal(matchedPat.start_time || startTs);
          endTime = normTimeVal(matchedPat.end_time || endTs);
        }
      }

      if (!Number.isFinite(startTs) || !Number.isFinite(endTs) || !Number.isFinite(minPrice) || !Number.isFinite(maxPrice)) {
        return null;
      }

      let startPrice = minPrice;
      let endPrice = maxPrice;
      if (matchedPat.bias === 'bearish') {
        startPrice = maxPrice;
        endPrice = minPrice;
      } else if (matchedPat.bias !== 'bullish' && Number.isFinite(startPtPrice) && Number.isFinite(endPtPrice)) {
        startPrice = startPtPrice;
        endPrice = endPtPrice;
      }

      return {
        id: `pat_leg_${matchedPat.id}`,
        timeframe: matchedTf,
        startTime,
        endTime,
        startTs,
        endTs,
        startPrice,
        endPrice,
      };
    }

    els.chartContainer.addEventListener('click', (e) => {
      if (!isPointerMode() || !window.PAHitRegistry) return;
      if (Math.hypot(e.clientX - downX, e.clientY - downY) >= 4) return;

      const rect = els.chartContainer.getBoundingClientRect();
      const x = e.clientX - rect.left;
      const y = e.clientY - rect.top;
      const hits = window.PAHitRegistry.hitTestCluster(x, y, getHitTolerance(), 7);

      if (hits.length > 0) {
        const legHit = hits.find((h) => h.level && h.level.kind === 'zigzag_leg');
        const nonLegHits = hits.filter((h) => !h.level || h.level.kind !== 'zigzag_leg');

        if (legHit && nonLegHits.length === 0) {
          if (state.selectedLeg && state.selectedLeg.id === legHit.level.id) {
            state.selectedLeg = null;
          } else {
            state.selectedLeg = legHit.level;
          }
          state.selectedLevelIds = null;
          hideLevelPopover();
          refreshPrimitivesOnly();
        } else if (legHit && nonLegHits.length > 0) {
          state.selectedLeg = legHit.level;
          state.selectedLevelIds = new Set(nonLegHits.map((h) => h.level.id));
          showLevelPopover(x, y, nonLegHits);
          refreshPrimitivesOnly();
        } else {
          const patLeg = buildPatternLegFromHits(nonLegHits);
          state.selectedLeg = patLeg || null;
          state.selectedLevelIds = new Set(nonLegHits.map((h) => h.level.id));
          showLevelPopover(x, y, nonLegHits);
          refreshPrimitivesOnly();
        }
      } else if (state.selectedLevelIds || state.selectedLeg || !els.levelPopover.classList.contains('hidden')) {
        state.selectedLevelIds = null;
        state.selectedLeg = null;
        hideLevelPopover();
        refreshPrimitivesOnly();
      }
    });
  }

  function getItemId(item) {
    return item ? String(item.id || item.symbol || '') : '';
  }

  function formatItemPrice(val) {
    const px = Number(val || 0);
    return px >= 100 ? px.toFixed(2) : px.toFixed(3);
  }

  function getBoardItems(report, board) {
    if (!report) return [];
    let raw = null;
    if (report.boards && Array.isArray(report.boards[board])) {
      raw = report.boards[board];
    } else if (board === 'etf') {
      raw = Array.isArray(report.items) ? report.items : [];
    } else if (Array.isArray(report.items)) {
      raw = report.items.filter((it) => it && it.board === board);
    } else {
      raw = [];
    }
    return raw.slice().sort((a, b) => (b.total_score || 0) - (a.total_score || 0));
  }

  function getBeijingNowParts() {
    const now = new Date();
    try {
      const fmt = new Intl.DateTimeFormat('en-CA', {
        timeZone: 'Asia/Shanghai',
        year: 'numeric',
        month: '2-digit',
        day: '2-digit',
        hour: '2-digit',
        minute: '2-digit',
        hour12: false,
      });
      const parts = Object.fromEntries(fmt.formatToParts(now).map((p) => [p.type, p.value]));
      const hour = parts.hour === '24' ? '00' : parts.hour;
      return {
        date: `${parts.year}-${parts.month}-${parts.day}`,
        hhmm: `${hour}:${parts.minute}`,
      };
    } catch (_) {
      const utc8 = new Date(now.getTime() + 8 * 3600 * 1000);
      const iso = utc8.toISOString();
      return { date: iso.slice(0, 10), hhmm: iso.slice(11, 16) };
    }
  }

  function isStarred(board, itemId) {
    if (!board || !itemId || !state.starred || !state.starred.boards) return false;
    const list = state.starred.boards[board];
    return Array.isArray(list) && list.includes(itemId);
  }

  function getBoardStarCount(board) {
    if (!board || !state.starred || !state.starred.boards) return 0;
    const list = state.starred.boards[board];
    return Array.isArray(list) ? list.length : 0;
  }

  function syncHeaderStarBtn() {
    if (!els.hdrStarBtn) return;
    const sym = state.selectedSymbol;
    const starred = Boolean(sym && isStarred(state.board, sym));
    els.hdrStarBtn.textContent = starred ? '★' : '☆';
    els.hdrStarBtn.classList.toggle('starred', starred);
    els.hdrStarBtn.disabled = !sym;
    els.hdrStarBtn.setAttribute('aria-pressed', starred ? 'true' : 'false');
    els.hdrStarBtn.title = `点击${starred ? '取消' : '加入'}收藏 · ${FAVORITE_TOOLTIP}`;
  }

  function toggleStar(board, itemId) {
    if (!board || !itemId) return;
    if (!state.starred || !state.starred.boards) {
      state.starred = StarredStore.load();
    }
    const list = Array.isArray(state.starred.boards[board]) ? state.starred.boards[board] : [];
    const idx = list.indexOf(itemId);
    if (idx >= 0) {
      list.splice(idx, 1);
    } else {
      list.unshift(itemId);
    }
    state.starred.boards[board] = list;
    StarredStore.save(state.starred);
    syncHeaderStarBtn();
    renderCategoryFilters();
    if (state.report) applyFilters();
  }

  function clearBoardStars(board) {
    if (!board) return;
    if (!state.starred || !state.starred.boards) {
      state.starred = StarredStore.load();
    }
    state.starred.boards[board] = [];
    StarredStore.save(state.starred);
    syncHeaderStarBtn();
    renderCategoryFilters();
    if (state.report) applyFilters();
  }

  function syncCategoryFilterPills() {
    if (!els.categoryFilters) return;
    const isAllActive = state.selectedCategories.size === 0 && !state.sectorDedup && state.sectorSignals.size === 0 && !state.onlyTodayRec;
    for (const pill of els.categoryFilters.querySelectorAll('.pill')) {
      if (pill.dataset.cat === 'all') {
        pill.classList.toggle('active', isAllActive);
      } else if (pill.dataset.cat) {
        pill.classList.toggle('active', state.selectedCategories.has(pill.dataset.cat));
      } else if (pill.dataset.filterRole === 'dedup') {
        pill.classList.toggle('active', Boolean(state.sectorDedup));
      } else if (pill.dataset.filterRole === 'today_rec') {
        pill.classList.toggle('active', Boolean(state.onlyTodayRec));
      } else if (pill.dataset.signal) {
        pill.classList.toggle('active', state.sectorSignals.has(pill.dataset.signal));
      }
    }
  }

  function renderCategoryFilters() {
    if (!els.categoryFilters) return;
    const cats = BOARD_CATEGORIES[state.board] || BOARD_CATEGORIES.etf;
    const isAllActive = state.selectedCategories.size === 0 && !state.sectorDedup && state.sectorSignals.size === 0 && !state.onlyTodayRec;
    const parts = cats.map((c) => {
      const active = c.cat === 'all' ? isAllActive : state.selectedCategories.has(c.cat);
      return `<button class="pill${active ? ' active' : ''}" data-cat="${c.cat}">${c.label}</button>`;
    });

    const favCount = getBoardStarCount(state.board);
    parts.push(
      `<button class="pill rec-pill${state.onlyTodayRec ? ' active' : ''}" id="todayRecBtn" data-filter-role="today_rec" type="button" title="${escapeHtml(FAVORITE_TOOLTIP)}">收藏 (${favCount})</button>`
    );

    if (state.board === 'sector') {
      const rawDays = state.report && state.report.fund_flow_history_days;
      const days = Array.isArray(rawDays) ? rawDays.length : Number(rawDays);
      const snapDays = Number.isFinite(days) && days >= 0 ? days : 0;
      let accCount = 0;
      let distCount = 0;
      for (const it of state.items) {
        if (state.sectorDedup && it.dedup_keep === false) continue;
        if (state.selectedCategories.size > 0 && !state.selectedCategories.has(it.category)) continue;
        if (it.flow_signal === 'accumulation') accCount++;
        else if (it.flow_signal === 'distribution') distCount++;
      }
      parts.push(
        `<button class="pill dedup-toggle-btn${state.sectorDedup ? ' active' : ''}" id="sectorDedupBtn" data-filter-role="dedup" type="button" title="隐藏日收益率相关性≥0.92的同质细分行业">去重</button>`,
        `<button class="pill signal-pill signal-acc${state.sectorSignals.has('accumulation') ? ' active' : ''}" id="sectorAccBtn" data-signal="accumulation" type="button" title="归一化净流入占比前25%且波动率归一化涨幅后一半，或多日持续前30%且累计波幅后一半（快照 ${snapDays} 天）">流入背离 (${accCount})</button>`,
        `<button class="pill signal-pill signal-dist${state.sectorSignals.has('distribution') ? ' active' : ''}" id="sectorDistBtn" data-signal="distribution" type="button" title="归一化净流出占比前25%且波动率归一化涨幅前一半，或多日持续前30%且累计波幅前一半（快照 ${snapDays} 天）">流出背离 (${distCount})</button>`,
      );
    }

    els.categoryFilters.innerHTML = parts.join('');
  }

  function updateSortBarUI() {
    if (!els.sortBar) return;
    for (const btn of els.sortBar.querySelectorAll('.sort-btn')) {
      const key = btn.dataset.sort;
      const isAct = key === state.sortBy;
      btn.classList.toggle('active', isAct);
      const label = SORT_LABELS[key] || key;
      btn.textContent = isAct ? `${label} ${state.sortDir === 'asc' ? '↑' : '↓'}` : label;
    }
  }

  function is1hAllowed(detailOverride) {
    if (state.board === 'sector') return false;
    const detail = detailOverride || (state.selectedSymbol ? state.symbolDetailCache.get(state.selectedSymbol) : null);
    if (detail && detail.has_1h === false) return false;
    const listItem = state.selectedSymbol ? state.items.find((it) => getItemId(it) === state.selectedSymbol) : null;
    if (listItem && listItem.has_1h === false) return false;
    return true;
  }

  function getActiveScoreTfs(detailOverride) {
    if (is1hAllowed(detailOverride)) return state.scoreTfs;
    const filtered = new Set();
    for (const tf of state.scoreTfs) {
      if (tf !== '1h') filtered.add(tf);
    }
    return filtered;
  }

  function syncTimeframeAvailability(detailOverride) {
    const allow1h = is1hAllowed(detailOverride);
    if (els.tfSwitcher) {
      for (const btn of els.tfSwitcher.querySelectorAll('.tf-btn')) {
        if (btn.dataset.tf === '1h') {
          btn.classList.toggle('hidden', !allow1h);
          btn.disabled = !allow1h;
        }
      }
    }
    if (els.scoreTfMenu) {
      const cb1h = els.scoreTfMenu.querySelector('input[type="checkbox"][value="1h"]');
      const item1h = cb1h ? cb1h.closest('.score-tf-item') : null;
      if (item1h) item1h.classList.toggle('hidden', !allow1h);
    }
    if (els.tfOverlayBar) {
      const chip1h = els.tfOverlayBar.querySelector('.layer-chip[data-overlay="1h"]');
      if (chip1h) chip1h.classList.toggle('hidden', !allow1h);
    }
    if (!allow1h && state.timeframe === '1h') {
      state.timeframe = '1d';
      applyHigherTfToOverlays();
      if (els.tfSwitcher) {
        for (const btn of els.tfSwitcher.querySelectorAll('.tf-btn')) {
          btn.classList.toggle('active', btn.dataset.tf === '1d');
        }
      }
    }
  }

  function syncSectorUI() {
    const isSector = state.board === 'sector';
    if (els.fundFlowSortWrap) els.fundFlowSortWrap.classList.toggle('hidden', !isSector);

    if (!isSector && state.sortBy === 'fund_flow') {
      state.sortBy = 'score';
      state.sortDir = 'desc';
    }

    updateSortBarUI();
  }

  function getCriticalityScore(item) {
    if (!item || !item.scores) return 0;
    let sum = 0;
    for (const tf of getActiveScoreTfs(item)) {
      const v = Number(item.scores[tf]);
      if (Number.isFinite(v)) sum += v;
    }
    return Number(sum.toFixed(1));
  }

  function getSortScore(item, sortBy) {
    if (!item) return null;
    let val = null;
    if (sortBy === 'score') {
      if (item.scores) return getCriticalityScore(item);
      val = item.total_score;
    } else if (sortBy === 'change_pct') {
      val = item.change_pct;
    } else if (sortBy === 'momentum') {
      val = item.momentum_score !== undefined ? item.momentum_score
        : item.momentum !== undefined ? item.momentum
          : (item.factors && item.factors.momentum_score);
    } else if (sortBy === 'reversal') {
      val = item.reversal_score !== undefined ? item.reversal_score
        : item.reversal !== undefined ? item.reversal
          : (item.factors && item.factors.reversal_score);
    } else if (sortBy === 'fund_flow') {
      const ff = item.fund_flow;
      val = ff ? ff[`net_${state.fundFlowPeriod}`] : null;
    }
    if (val === undefined || val === null || val === '') return null;
    const num = Number(val);
    return Number.isFinite(num) ? num : null;
  }

  const BOARD_PRELOAD_ORDER = ['etf', 'sector', 'index'];
  const CACHE_PILL_LABELS = {
    index: '缓存指数…',
    sector: '缓存行业…',
    etf: '缓存ETF…',
  };

  function updateCacheStatusPill() {
    if (!els.cacheStatusPill) return;
    const allDone = BOARD_PRELOAD_ORDER.every((b) => state.loadedBoards.has(b));
    if (allDone || !state.activePreloadBoard) {
      els.cacheStatusPill.classList.add('hidden');
      els.cacheStatusPill.textContent = '';
      return;
    }
    els.cacheStatusPill.textContent = CACHE_PILL_LABELS[state.activePreloadBoard] || '缓存中…';
    els.cacheStatusPill.classList.remove('hidden');
  }

  const CacheWorkerClient = (() => {
    let worker = null;
    let disabled = false;
    const versionWaiters = [];
    const boardWaiters = new Map();

    function getWorker() {
      if (disabled || typeof Worker === 'undefined') return null;
      if (worker) return worker;
      try {
        worker = new Worker('./cache_worker.js');
        worker.onmessage = (e) => {
          const msg = e && e.data;
          if (!msg || typeof msg !== 'object') return;
          if (msg.type === 'versionSynced') {
            const idx = versionWaiters.findIndex((w) => w.versionKey === msg.versionKey);
            if (idx >= 0) {
              const [waiter] = versionWaiters.splice(idx, 1);
              waiter.resolve(msg);
            } else if (versionWaiters.length > 0) {
              const waiter = versionWaiters.shift();
              waiter.resolve(msg);
            }
          } else if (msg.type === 'boardDone') {
            const list = boardWaiters.get(msg.board);
            if (list && list.length > 0) {
              boardWaiters.delete(msg.board);
              for (const resolve of list) resolve(msg);
            }
          }
        };
        worker.onerror = () => {
          disabled = true;
          worker = null;
          while (versionWaiters.length > 0) {
            const waiter = versionWaiters.shift();
            waiter.resolve(null);
          }
          for (const [, list] of boardWaiters.entries()) {
            for (const resolve of list) resolve(null);
          }
          boardWaiters.clear();
        };
        return worker;
      } catch (_) {
        disabled = true;
        worker = null;
        return null;
      }
    }

    function syncVersion(versionKey) {
      const w = getWorker();
      if (!w) return Promise.resolve(null);
      return new Promise((resolve) => {
        const waiter = { versionKey, resolve };
        versionWaiters.push(waiter);
        try {
          w.postMessage({ type: 'syncVersion', versionKey });
        } catch (_) {
          const idx = versionWaiters.indexOf(waiter);
          if (idx >= 0) versionWaiters.splice(idx, 1);
          resolve(null);
        }
      });
    }

    function preloadBoard(board, url) {
      const w = getWorker();
      if (!w) return Promise.resolve(null);
      return new Promise((resolve) => {
        const list = boardWaiters.get(board) || [];
        list.push(resolve);
        boardWaiters.set(board, list);
        try {
          w.postMessage({ type: 'preloadBoard', board, url });
        } catch (_) {
          const cur = boardWaiters.get(board) || [];
          const idx = cur.indexOf(resolve);
          if (idx >= 0) cur.splice(idx, 1);
          resolve(null);
        }
      });
    }

    return {
      isSupported: () => !disabled && typeof Worker !== 'undefined',
      syncVersion,
      preloadBoard,
    };
  })();

  function scheduleAllBoardsPreload(priorityBoard) {
    const ordered = priorityBoard && BOARD_PRELOAD_ORDER.includes(priorityBoard)
      ? [priorityBoard, ...BOARD_PRELOAD_ORDER.filter((b) => b !== priorityBoard)]
      : [...BOARD_PRELOAD_ORDER];
    state.preloadQueue = ordered.filter((b) => !state.loadedBoards.has(b));
    updateCacheStatusPill();
    if (state.preloadRunning) {
      state.preloadNeedsRestart = true;
      return;
    }
    if (state.preloadQueue.length === 0) return;

    if (state.preloadDelayTimer) {
      clearTimeout(state.preloadDelayTimer);
      state.preloadDelayTimer = null;
    }
    state.preloadDelayTimer = setTimeout(() => {
      state.preloadDelayTimer = null;
      const idleFn = window.requestIdleCallback
        ? (cb) => window.requestIdleCallback(cb, { timeout: 1000 })
        : (cb) => cb();
      idleFn(() => {
        if (!state.preloadRunning && state.preloadQueue.length > 0) {
          runPreloadQueue();
        }
      });
    }, 1500);
  }

  async function runPreloadQueue() {
    if (state.preloadRunning) return;
    state.preloadRunning = true;
    try {
      while (state.preloadQueue.length > 0) {
        const board = state.preloadQueue.shift();
        if (!board || state.loadedBoards.has(board)) continue;
        state.activePreloadBoard = board;
        updateCacheStatusPill();
        await preloadBoardBundle(board);
      }
    } finally {
      state.activePreloadBoard = null;
      state.preloadRunning = false;
      updateCacheStatusPill();
      if (state.preloadNeedsRestart) {
        state.preloadNeedsRestart = false;
        scheduleAllBoardsPreload(state.board);
        return;
      }
      const allMemDone = BOARD_PRELOAD_ORDER.every((b) => state.loadedBoards.has(b));
      let allDiskDone = allMemDone;
      if (allMemDone) {
        const diskChecks = await Promise.all(
          BOARD_PRELOAD_ORDER.map((b) => DiskCache.hasBoardLoaded(b))
        );
        allDiskDone = diskChecks.every(Boolean);
      }
      if (
        allDiskDone &&
        els.coldStartNotice &&
        !els.coldStartNotice.classList.contains('hidden') &&
        !els.coldStartNotice.classList.contains('is-fading')
      ) {
        showColdStartNotice('本地缓存已完成，后续切换与重开即可秒开', 1500);
      }
    }
  }

  async function switchBoard(board) {
    if (!board || board === state.board) return;
    state.board = board;
    if (els.boardTabs) {
      for (const tab of els.boardTabs.querySelectorAll('.board-tab')) {
        tab.classList.toggle('active', tab.dataset.board === board);
      }
    }
    state.selectedCategories.clear();
    state.sectorSignals.clear();
    state.sectorDedup = false;
    state.onlyTodayRec = false;
    state.searchQuery = '';
    if (state._overlayCache) state._overlayCache.clear();
    if (els.searchInput) els.searchInput.value = '';
    renderCategoryFilters();
    syncSectorUI();
    syncTimeframeAvailability();

    state.items = getBoardItems(state.report, board);
    applyFilters();

    if (state.filteredItems.length > 0) {
      await selectSymbol(getItemId(state.filteredItems[0]));
    } else {
      state.selectedSymbol = null;
      syncHeaderStarBtn();
      state.currentBars = [];
      if (state.candleSeries) state.candleSeries.setData([]);
      if (state.indicatorManager) state.indicatorManager.setBars([]);
      updatePrimitives(null);
    }
    saveUserPrefs();
    scheduleAllBoardsPreload(board);
  }

  async function preloadBoardBundle(board) {
    if (!board || state.loadedBoards.has(board) || state.preloadingBoards.has(board)) return;
    state.preloadingBoards.add(board);
    try {
      const diskLoaded = await DiskCache.hasBoardLoaded(board);
      if (diskLoaded) {
        state.loadedBoards.add(board);
        updateCacheStatusPill();
        return;
      }

      const ver = encodeURIComponent(state.cacheVersion || '');
      const url = `./data/bundle_${board}.json?v=${ver}`;

      if (CacheWorkerClient.isSupported()) {
        const res = await CacheWorkerClient.preloadBoard(board, url);
        if (res && !res.error) {
          state.loadedBoards.add(board);
          updateCacheStatusPill();
          return;
        }
      }

      // 降级方案：浏览器不支持 Worker 时在主线程分片入库（不常驻 rawDetailCache）
      const resp = await fetch(url, { cache: 'force-cache' });
      if (!resp.ok) return;
      const bundle = await resp.json();
      const rawContainer = (bundle && bundle.items !== undefined)
        ? bundle.items
        : (bundle && bundle.symbols !== undefined)
          ? bundle.symbols
          : bundle;
      if (!rawContainer || typeof rawContainer !== 'object') return;

      const entries = [];
      if (Array.isArray(rawContainer)) {
        for (const raw of rawContainer) {
          const id = raw && getItemId(raw);
          if (id) entries.push([id, raw]);
        }
      } else {
        for (const [id, raw] of Object.entries(rawContainer)) {
          if (!id || !raw || typeof raw !== 'object') continue;
          entries.push([id, raw]);
        }
      }

      if (entries.length > 0) {
        const ok = await DiskCache.putSymbolsBatch(entries);
        if (ok) await DiskCache.markBoardLoaded(board);
      }
      state.loadedBoards.add(board);
      updateCacheStatusPill();
    } catch (_) {
      // 网络/缓存异常静默降级为单标的按需拉取
    } finally {
      state.preloadingBoards.delete(board);
    }
  }

  async function loadExtraEtfsIndex() {
    if (state.extraEtfsLoaded) return;
    if (state.extraEtfsPromise) return state.extraEtfsPromise;
    state.extraEtfsLoading = true;
    state.extraEtfsPromise = (async () => {
      try {
        const cached = await DiskCache.getMeta('etf_extra_index');
        if (cached && cached.version === state.cacheVersion && Array.isArray(cached.items)) {
          state.extraEtfs = cached.items;
          state.extraEtfMap = new Map(cached.items.map((it) => [getItemId(it), it]));
          state.extraEtfsLoaded = true;
          if (state.board === 'etf' && state.searchQuery.trim()) {
            applyFilters();
          }
          return;
        }

        const ver = encodeURIComponent(state.cacheVersion || '');
        const resp = await fetch(`./data/etf_extra_index.json?v=${ver}`, { cache: 'force-cache' });
        if (!resp.ok) {
          state.extraEtfsLoaded = true;
          return;
        }
        const data = await resp.json();
        const rawList = Array.isArray(data) ? data : (data && Array.isArray(data.items) ? data.items : []);
        const normalized = rawList.map((it) => (it && it.in_pool === undefined ? { ...it, in_pool: false } : it));
        state.extraEtfs = normalized;
        state.extraEtfMap = new Map(normalized.map((it) => [getItemId(it), it]));
        state.extraEtfsLoaded = true;
        await DiskCache.putMeta('etf_extra_index', { version: state.cacheVersion, items: normalized });
        if (state.board === 'etf' && state.searchQuery.trim()) {
          applyFilters();
        }
      } catch (_) {
        state.extraEtfsLoaded = true;
      } finally {
        state.extraEtfsLoading = false;
        state.extraEtfsPromise = null;
      }
    })();
    return state.extraEtfsPromise;
  }

  function getReportVersion(data) {
    if (!data || typeof data !== 'object') return '';
    if (data.data_version) return String(data.data_version);
    return `${data.trading_date || ''}|${data.update_mode || 'post_close'}|${data.snapshot_slot || 'close'}|${data.generated_at || ''}`;
  }

  function renderSnapshotStatusBadge(report) {
    const badge = els.snapshotStatusBadge;
    if (!badge) return;
    if (!report || typeof report !== 'object') {
      badge.classList.add('hidden');
      badge.classList.remove('is-intraday', 'is-postclose');
      badge.textContent = '';
      badge.title = '';
      return;
    }
    const slot = report.snapshot_slot || '';
    const tradingDate = report.trading_date || '';
    if (report.update_mode === 'intraday') {
      badge.textContent = `最新数据 · ${slot || tradingDate} · 延迟3-15m`;
      badge.title = '最新数据（盘中1h准点快照；通常延迟约 3–15 分钟，原因：数据源整点落稳约 1 分钟 + GitHub Actions 免费版定时调度队列与全市场计算发布耗时约 2–14 分钟；交易时段每 15 分钟自动过时巡检补齐）';
      badge.classList.remove('hidden', 'is-postclose');
      badge.classList.add('is-intraday');
    } else {
      badge.textContent = `最新数据 · ${tradingDate || '--'} 收盘`;
      badge.title = '最新数据（15:30 盘后总检收盘定稿；因使用 GitHub Actions 免费版全市场拉取计算与发布，通常于 15:40–15:50 间上线）';
      badge.classList.remove('hidden', 'is-intraday');
      badge.classList.add('is-postclose');
    }
  }

  async function applyReportData(data, forceSymbolReload) {
    state.report = data;
    state._overlayCache.clear();
    renderSnapshotStatusBadge(data);
    const cacheVersion = getReportVersion(data);
    state.cacheVersion = cacheVersion;
    const workerRes = await CacheWorkerClient.syncVersion(cacheVersion);
    if (!workerRes || !workerRes.ok) {
      await DiskCache.syncVersion(cacheVersion);
    }
    DiskCache.putMeta('latest_report', data);

    state.items = getBoardItems(data, state.board);
    if (state.urlOverrideSymbol && !state.urlOverrideBoard && !state.items.some((it) => getItemId(it) === state.urlOverrideSymbol)) {
      for (const candidateBoard of ['etf', 'sector', 'index']) {
        if (candidateBoard === state.board) continue;
        const candidateItems = getBoardItems(data, candidateBoard);
        if (candidateItems.some((it) => getItemId(it) === state.urlOverrideSymbol)) {
          state.board = candidateBoard;
          state.items = candidateItems;
          if (els.boardTabs) {
            for (const tab of els.boardTabs.querySelectorAll('.board-tab')) {
              tab.classList.toggle('active', tab.dataset.board === state.board);
            }
          }
          break;
        }
      }
    }
    syncSectorUI();
    syncTimeframeAvailability();
    applyFilters();

    const hasSelected = state.selectedSymbol && (
      state.items.some((it) => getItemId(it) === state.selectedSymbol) ||
      state.extraEtfMap.has(state.selectedSymbol) ||
      state.urlOverrideSymbol === state.selectedSymbol
    );
    if ((!state.selectedSymbol || !hasSelected) && state.filteredItems.length > 0) {
      await selectSymbol(getItemId(state.filteredItems[0]), forceSymbolReload);
    } else if (state.selectedSymbol) {
      await selectSymbol(state.selectedSymbol, forceSymbolReload);
    }

    scheduleAllBoardsPreload(state.board);
    const idleFn = window.requestIdleCallback || ((cb) => setTimeout(cb, 200));
    idleFn(() => loadExtraEtfsIndex());
  }

  async function loadReport(bustCache) {
    let renderedFromCache = false;
    try {
      if (!bustCache) {
        const cachedReport = await DiskCache.getMeta('latest_report');
        if (cachedReport && typeof cachedReport === 'object') {
          renderedFromCache = true;
          await applyReportData(cachedReport, false);
        } else {
          showColdStartNotice('首次打开正在本地缓存全部标的与关键位（需几秒），后续打开即可秒开', 15000);
        }
      }

      const resp = await fetch(`./data/latest_report.json?t=${Date.now()}`, { cache: 'no-store' });
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      const data = await resp.json();
      const netVersion = getReportVersion(data);

      if (renderedFromCache && netVersion && netVersion === state.cacheVersion) {
        return;
      }

      if (renderedFromCache && netVersion && netVersion !== state.cacheVersion) {
        showColdStartNotice('发现最新交易日行情，正在更新本地缓存…', 15000);
      }

      if (bustCache || renderedFromCache) {
        state.rawDetailCache.clear();
        state.symbolDetailCache.clear();
        state.loadedBoards.clear();
        state.extraEtfsLoaded = false;
      }

      await applyReportData(data, Boolean(bustCache || renderedFromCache));
    } catch (err) {
      if (bustCache && state.report) {
        showToast(`刷新失败: ${err.message}`, 3500);
      } else if (!renderedFromCache) {
        els.etfList.innerHTML = `<div class="empty-hint">加载失败: ${err.message}</div>`;
      }
    }
  }

  // 2026-12-21: 保持开启时自动无感刷新机制（前台 2 分钟轮询 + 切回标签页/恢复联网检测，30s 防抖）
  const AUTO_POLL_INTERVAL_MS = 120 * 1000;
  const AUTO_POLL_MIN_GAP_MS = 30 * 1000;
  let autoCheckInFlight = false;
  let lastAutoCheckAt = 0;

  async function checkForRemoteDataUpdate(forceCheck = false) {
    if (location.protocol === 'file:') return false;
    if (autoCheckInFlight || !state.report || document.hidden) return false;
    const now = Date.now();
    if (!forceCheck && now - lastAutoCheckAt < AUTO_POLL_MIN_GAP_MS) return false;

    autoCheckInFlight = true;
    lastAutoCheckAt = now;
    try {
      const resp = await fetch(`./data/latest_report.json?t=${Date.now()}`, { cache: 'no-store' });
      if (!resp.ok) return false;
      const remoteData = await resp.json();
      const remoteVer = getReportVersion(remoteData);
      const currentVer = state.cacheVersion || getReportVersion(state.report);
      if (!remoteVer || remoteVer === currentVer) return false;

      state.rawDetailCache.clear();
      state.symbolDetailCache.clear();
      state.loadedBoards.clear();
      state.extraEtfsLoaded = false;
      if (CacheWorkerClient && typeof CacheWorkerClient.syncVersion === 'function') {
        await CacheWorkerClient.syncVersion(remoteVer);
      }
      await loadReport(true);
      const slotLabel = remoteData.update_mode === 'intraday'
        ? (remoteData.snapshot_slot || remoteData.trading_date || '盘中')
        : `${remoteData.trading_date || ''} 收盘`.trim();
      showToast(`已自动同步最新数据（${slotLabel}）`, 3500);
      return true;
    } catch (_) {
      // 后台静默轮询异常不打扰用户
      return false;
    } finally {
      autoCheckInFlight = false;
    }
  }

  window.__paCheckRemoteUpdate = () => checkForRemoteDataUpdate(true);

  function applyFilters() {
    const q = state.searchQuery.trim().toLowerCase();

    const matchBase = (item) => {
      if (state.board === 'sector' && state.sectorDedup && item.dedup_keep === false) return false;
      if (state.selectedCategories.size > 0 && !state.selectedCategories.has(item.category)) return false;
      if (q) {
        const hay = `${item.symbol || ''} ${item.code || ''} ${item.id || ''} ${item.name || ''} ${item.sub_category || ''}`.toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    };

    const baseFiltered = state.items.filter(matchBase);
    if (state.board === 'sector') {
      let accCount = 0;
      let distCount = 0;
      for (const it of baseFiltered) {
        if (it.flow_signal === 'accumulation') accCount++;
        else if (it.flow_signal === 'distribution') distCount++;
      }
      const accBtn = document.getElementById('sectorAccBtn');
      const distBtn = document.getElementById('sectorDistBtn');
      if (accBtn) accBtn.textContent = `流入背离 (${accCount})`;
      if (distBtn) distBtn.textContent = `流出背离 (${distCount})`;
    }

    const favCount = getBoardStarCount(state.board);
    const todayRecBtn = document.getElementById('todayRecBtn');
    if (todayRecBtn) {
      todayRecBtn.textContent = `收藏 (${favCount})`;
      todayRecBtn.title = FAVORITE_TOOLTIP;
    }

    let filtered = state.board === 'sector' && state.sectorSignals.size > 0
      ? baseFiltered.filter((it) => state.sectorSignals.has(it.flow_signal))
      : baseFiltered;

    if (state.onlyTodayRec) {
      filtered = filtered.filter((it) => isStarred(state.board, getItemId(it)));
    }

    if (state.board === 'etf' && state.onlyTodayRec && !state.extraEtfsLoaded && !state.extraEtfsLoading) {
      loadExtraEtfsIndex().then(() => {
        if (state.board === 'etf' && state.onlyTodayRec) applyFilters();
      });
    }

    if (state.board === 'etf' && (q || state.onlyTodayRec) && state.extraEtfs.length > 0) {
      const seenIds = new Set(filtered.map((it) => getItemId(it)));
      for (const extra of state.extraEtfs) {
        const eid = getItemId(extra);
        if (!eid || seenIds.has(eid)) continue;
        if (state.onlyTodayRec && !isStarred('etf', eid)) continue;
        if (matchBase(extra)) {
          filtered.push(extra);
          seenIds.add(eid);
        }
      }
    }

    const sortBy = state.sortBy;
    const dir = state.sortDir === 'asc' ? 1 : -1;
    filtered.sort((a, b) => {
      const aInPool = a.in_pool !== false ? 1 : 0;
      const bInPool = b.in_pool !== false ? 1 : 0;
      if (aInPool !== bInPool) return bInPool - aInPool;

      const va = getSortScore(a, sortBy);
      const vb = getSortScore(b, sortBy);
      if (va !== null && vb !== null) {
        if (va !== vb) return (va - vb) * dir;
      } else if (va !== null || vb !== null) {
        return va !== null ? -1 : 1;
      }
      const ra = Number.isFinite(Number(a.rank)) ? Number(a.rank) : Infinity;
      const rb = Number.isFinite(Number(b.rank)) ? Number(b.rank) : Infinity;
      return ra - rb;
    });

    state.filteredItems = filtered;
    renderEtfList();
  }

  function renderEtfList() {
    if (state.filteredItems.length === 0) {
      if (state.onlyTodayRec) {
        els.etfList.innerHTML = `<div class="rec-gap-hint">${escapeHtml('当前板块暂无收藏标的；点击标的旁 ☆ 即可加入收藏（仅存本机浏览器，他人不可见，缓存 30 天，访问自动续期）。')}</div>`;
      } else {
        els.etfList.innerHTML = '<div class="empty-hint">无匹配标的</div>';
      }
      return;
    }

    const showFactorBadge = state.sortBy === 'momentum' || state.sortBy === 'reversal' || state.sortBy === 'score';
    const badgePrefix = state.sortBy === 'momentum' ? '动' : state.sortBy === 'reversal' ? '反' : '';
    const frag = document.createDocumentFragment();
    if (state.onlyTodayRec) {
      const cacheBar = document.createElement('div');
      cacheBar.className = 'fav-cache-bar';
      cacheBar.title = FAVORITE_TOOLTIP;
      cacheBar.innerHTML = '<span>仅存本机 · 缓存30天（他人不可见）</span><button type="button" class="fav-clear-btn" id="clearFavBoardBtn">清空</button>';
      const clearBtn = cacheBar.querySelector('#clearFavBoardBtn');
      if (clearBtn) {
        clearBtn.addEventListener('click', (e) => {
          e.stopPropagation();
          clearBoardStars(state.board);
        });
      }
      frag.appendChild(cacheBar);
    }
    for (const item of state.filteredItems) {
      const itemId = getItemId(item);
      const displayCode = item.code || item.symbol || itemId;
      const starred = isStarred(state.board, itemId);
      const div = document.createElement('div');
      div.className = `etf-item${itemId === state.selectedSymbol ? ' active' : ''}`;
      div.dataset.symbol = itemId;
      if ((state.board === 'sector' || state.board === 'index') && item.best_etf && item.best_etf.code) {
        div.title = `关联ETF: ${item.best_etf.name} (${item.best_etf.code})`;
      }

      const chg = item.change_pct;
      const hasChg = chg !== undefined && chg !== null && Number.isFinite(Number(chg));
      const chgNum = hasChg ? Number(chg) : 0;
      const chgCls = chgNum > 0 ? 'up-text' : chgNum < 0 ? 'down-text' : '';
      const chgStr = hasChg ? `${chgNum >= 0 ? '+' : ''}${chgNum.toFixed(2)}%` : '';
      const priceStr = formatItemPrice(item.latest_close);

      let factorBadgeHtml = '';
      if (showFactorBadge) {
        const fVal = getSortScore(item, state.sortBy);
        if (fVal !== null) {
          if (state.sortBy === 'score') {
            factorBadgeHtml = `<span class="etf-factor-badge score-badge">${fVal.toFixed(1)}</span>`;
          } else {
            factorBadgeHtml = `<span class="etf-factor-badge">${badgePrefix} ${fVal.toFixed(1)}</span>`;
          }
        }
      } else if (state.board === 'sector' && state.sortBy === 'fund_flow') {
        const ffVal = getSortScore(item, 'fund_flow');
        if (ffVal !== null) {
          const cls = ffVal > 0 ? 'flow-in' : ffVal < 0 ? 'flow-out' : 'flow-flat';
          const absVal = Math.abs(ffVal);
          const numStr = absVal < 1 && ffVal !== 0 ? ffVal.toFixed(2) : ffVal.toFixed(1);
          const sign = ffVal > 0 ? '+' : '';
          factorBadgeHtml = `<span class="fund-flow-badge ${cls}">${sign}${numStr}亿</span>`;
        }
      }

      let signalBadgeHtml = '';
      if (state.board === 'sector' && (item.flow_signal === 'accumulation' || item.flow_signal === 'distribution')) {
        const isAcc = item.flow_signal === 'accumulation';
        const prefix = isAcc ? '流入背离' : '流出背离';
        const reason = String(item.flow_signal_reason || '').trim();
        const shortReason = reason.startsWith('当日逆势') ? '当日逆势' : reason;
        const label = shortReason ? `${prefix}·${shortReason}` : prefix;
        const titleParts = [];
        if (reason) titleParts.push(reason);
        const ff = item.fund_flow;
        if (ff && ff.norm_flow !== null && ff.norm_flow !== undefined && ff.norm_ret_1d !== null && ff.norm_ret_1d !== undefined) {
          const nf = Number(ff.norm_flow);
          const nr = Number(ff.norm_ret_1d);
          if (Number.isFinite(nf) && Number.isFinite(nr)) {
            const pct = `${nf > 0 ? '+' : ''}${(nf * 100).toFixed(1)}`;
            const sigma = `${nr > 0 ? '+' : ''}${nr.toFixed(2)}`;
            titleParts.push(`净流入占比 ${pct}% · 波动涨幅 ${sigma}σ`);
          }
        }
        const titleText = titleParts.join(' | ');
        const titleAttr = titleText ? ` title="${escapeHtml(titleText)}"` : '';
        signalBadgeHtml = `<span class="signal-badge ${isAcc ? 'acc' : 'dist'}"${titleAttr}>${escapeHtml(label)}</span>`;
      }
      const extraBadgeHtml = item.in_pool === false ? '<span class="extra-badge">库外</span>' : '';

      div.innerHTML = `
        <div class="etf-row-top">
          <button type="button" class="star-btn${starred ? ' starred' : ''}" title="${escapeHtml(FAVORITE_TOOLTIP)}" aria-label="${starred ? '取消收藏' : '加入收藏'}">${starred ? '★' : '☆'}</button>
          <span class="etf-name" title="${item.name}">${item.name}</span>
          <span class="etf-price ${chgCls}">${priceStr}</span>
        </div>
        <div class="etf-row-bot">
          <span class="etf-code-wrap"><span class="etf-code">${displayCode}</span>${extraBadgeHtml}${signalBadgeHtml}${factorBadgeHtml}</span>
          ${hasChg ? `<span class="etf-chg ${chgCls}">${chgStr}</span>` : '<span class="etf-chg"></span>'}
        </div>
      `;

      const starBtn = div.querySelector('.star-btn');
      if (starBtn) {
        starBtn.addEventListener('click', (e) => {
          e.stopPropagation();
          toggleStar(state.board, itemId);
        });
      }

      div.addEventListener('click', () => {
        selectSymbol(itemId);
      });
      frag.appendChild(div);
    }

    els.etfList.innerHTML = '';
    els.etfList.appendChild(frag);
  }

  async function selectSymbol(symbol, forceReload) {
    const seq = ++state.selectSeq;
    state.selectedSymbol = symbol;
    saveUserPrefs();
    state.selectedLevelIds = null;
    state.hoverFocusIds = null;
    state.selectedLeg = null;
    state.catalogHoverItem = null;
    state.catalogPinnedItem = null;
    if (els.ohlcHud) els.ohlcHud.classList.add('hidden');
    hideLevelPopover();

    if (isMobilePortrait() && els.workspace && !els.workspace.classList.contains('sidebar-collapsed')) {
      els.workspace.classList.add('sidebar-collapsed');
      if (els.sidebarToggleBtn) els.sidebarToggleBtn.textContent = '▶';
    }

    for (const node of els.etfList.querySelectorAll('.etf-item')) {
      const isAct = node.dataset.symbol === symbol;
      node.classList.toggle('active', isAct);
      if (isAct) {
        node.scrollIntoView({ block: 'nearest' });
      }
    }

    let showedLoading = false;
    try {
      if (forceReload) {
        state._overlayCache.clear();
      }
      let detail = !forceReload ? state.symbolDetailCache.get(symbol) : null;
      if (!detail && !forceReload) {
        const rawMem = state.rawDetailCache.get(symbol);
        if (rawMem) {
          detail = unpackSymbolDetail(rawMem, state.timeframe);
          state.symbolDetailCache.set(symbol, detail);
        }
      }
      if (!detail && !forceReload) {
        const rawDisk = await DiskCache.getSymbol(symbol);
        if (seq !== state.selectSeq) return;
        if (rawDisk) {
          detail = unpackSymbolDetail(rawDisk, state.timeframe);
          state.symbolDetailCache.set(symbol, detail);
        }
      }
      if (!detail) {
        showedLoading = true;
        els.chartLoading.classList.remove('hidden');
        const isExtra = state.extraEtfMap.has(symbol) && !state.items.some((it) => getItemId(it) === symbol);
        const ver = encodeURIComponent(state.cacheVersion || '');
        const url = isExtra
          ? `./data/symbols_extra/${symbol}.json?v=${ver}${forceReload ? `&t=${Date.now()}` : ''}`
          : `./data/symbols/${symbol}.json?v=${ver}${forceReload ? `&t=${Date.now()}` : ''}`;
        let resp = await fetch(url, { cache: forceReload ? 'no-store' : 'default', priority: 'high' });
        if (seq !== state.selectSeq) return;
        if (!resp.ok && resp.status === 404 && !isExtra) {
          const fallbackUrl = `./data/symbols_extra/${symbol}.json?v=${ver}${forceReload ? `&t=${Date.now()}` : ''}`;
          resp = await fetch(fallbackUrl, { cache: forceReload ? 'no-store' : 'default', priority: 'high' });
          if (seq !== state.selectSeq) return;
        }
        if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
        const rawNet = await resp.json();
        if (seq !== state.selectSeq) return;
        DiskCache.putSymbol(symbol, rawNet);
        detail = unpackSymbolDetail(rawNet, state.timeframe);
        state.symbolDetailCache.set(symbol, detail);
      }
      if (seq !== state.selectSeq) return;
      syncTimeframeAvailability(detail);
      renderTopbarSymbol(detail);
      renderCatalogDrawer();
      renderChartForTimeframe(detail, state.timeframe);
      const idleFn = window.requestIdleCallback || ((cb) => setTimeout(cb, 30));
      idleFn(async () => {
        if (seq !== state.selectSeq) return;
        const idx = state.filteredItems.findIndex((it) => getItemId(it) === symbol);
        if (idx >= 0 && idx + 1 < state.filteredItems.length) {
          const nextId = getItemId(state.filteredItems[idx + 1]);
          if (nextId && !state.symbolDetailCache.has(nextId)) {
            const nextRaw = state.rawDetailCache.get(nextId) || (await DiskCache.getSymbol(nextId));
            if (nextRaw && seq === state.selectSeq && !state.symbolDetailCache.has(nextId)) {
              state.symbolDetailCache.set(nextId, unpackSymbolDetail(nextRaw, state.timeframe));
            }
          }
        }
      });
    } catch (err) {
      if (seq === state.selectSeq) {
        showToast(`加载 ${symbol} 失败: ${err.message}`);
      }
    } finally {
      if (showedLoading && seq === state.selectSeq) {
        els.chartLoading.classList.add('hidden');
      }
    }
  }

  async function loadOlderDailyHistory(detail, fitAfter) {
    if (!detail || !detail.timeframes || !detail.timeframes['1d']) return;
    const tfData = detail.timeframes['1d'];
    if (!tfData.has_older_1d || tfData._older1dLoaded) return;
    const itemId = getItemId(detail);
    if (!itemId || state.loadingOlderHistory.has(itemId)) return;
    state.loadingOlderHistory.add(itemId);

    try {
      let olderRaw = await DiskCache.getHistory1d(itemId);
      if (!olderRaw) {
        const ver = encodeURIComponent(state.cacheVersion || '');
        const resp = await fetch(`./data/history_1d/${itemId}.json?v=${ver}`, { cache: 'force-cache' });
        if (!resp.ok) {
          tfData._older1dLoaded = true;
          return;
        }
        const json = await resp.json();
        olderRaw = Array.isArray(json) ? json : (json && Array.isArray(json.bars) ? json.bars : null);
        if (!olderRaw) {
          tfData._older1dLoaded = true;
          return;
        }
        DiskCache.putHistory1d(itemId, olderRaw);
      }

      const olderBars = olderRaw.map((b) => (Array.isArray(b) ? {
        time: b[0],
        open: Number(b[1]),
        high: Number(b[2]),
        low: Number(b[3]),
        close: Number(b[4]),
        volume: b[5] !== undefined ? Number(b[5]) : 0,
      } : b));

      const existingTimes = new Set((tfData.bars || []).map((b) => b.time));
      const newOlderBars = olderBars.filter((b) => b && b.time && !existingTimes.has(b.time));
      tfData._older1dLoaded = true;

      if (newOlderBars.length === 0) {
        if (fitAfter && state.selectedSymbol === itemId && state.timeframe === '1d' && state.chart) {
          state.chart.timeScale().fitContent();
        }
        return;
      }

      const merged = newOlderBars.concat(tfData.bars || []);
      tfData.bars = merged;
      if (state._overlayCache) state._overlayCache.clear();
      tfData._candles = merged.map((b) => ({
        time: b.time,
        open: Number(b.open),
        high: Number(b.high),
        low: Number(b.low),
        close: Number(b.close),
      }));
      if (window.PALabelRegistry && window.PALabelRegistry.prepareBarsIndex) {
        window.PALabelRegistry.prepareBarsIndex(merged);
      }

      if (state.selectedSymbol === itemId && state.timeframe === '1d' && state.chart && state.candleSeries) {
        const ts = state.chart.timeScale();
        const prevRange = ts.getVisibleLogicalRange();
        state.currentBars = merged;
        state.candleSeries.setData(tfData._candles);
        if (state.indicatorManager) state.indicatorManager.setBars(merged);
        if (state.drawingManager) state.drawingManager.setContext(itemId, '1d', merged);

        if (fitAfter) {
          ts.fitContent();
        } else if (prevRange) {
          ts.setVisibleLogicalRange({
            from: prevRange.from + newOlderBars.length,
            to: prevRange.to + newOlderBars.length,
          });
        }
        refreshPrimitivesOnly();
      }
    } catch (_) {
      // 历史懒加载失败静默降级
    } finally {
      state.loadingOlderHistory.delete(itemId);
    }
  }

  function renderTopbarSymbol(detail) {
    els.hdrName.textContent = detail.name || '--';
    els.hdrCode.textContent = detail.code || detail.symbol || detail.id || '------';
    syncHeaderStarBtn();

    const chg = detail.change_pct;
    const hasChg = chg !== undefined && chg !== null && Number.isFinite(Number(chg));
    const pxStr = formatItemPrice(detail.latest_close);
    els.hdrPrice.textContent = hasChg
      ? `${pxStr} ${Number(chg) >= 0 ? '+' : ''}${Number(chg).toFixed(2)}%`
      : pxStr;
    els.hdrPrice.className = `symbol-price ${hasChg ? (Number(chg) >= 0 ? 'up-text' : 'down-text') : ''}`;

    if (els.bestEtfBtn) {
      const itemId = getItemId(detail);
      const listItem = state.items.find((it) => getItemId(it) === itemId);
      const best = (detail && detail.best_etf) || (listItem && listItem.best_etf) || null;
      if ((state.board === 'sector' || state.board === 'index') && best && best.id) {
        state.currentBestEtf = best;
        els.bestEtfBtn.textContent = `关联ETF · ${best.name} ${best.code} ↗`;
        const corrPrefix = Number.isFinite(Number(best.corr))
          ? `相关性 ${(Number(best.corr) * 100).toFixed(1)}% · `
          : '';
        els.bestEtfBtn.title = `${corrPrefix}点击查看走势`;
        els.bestEtfBtn.classList.remove('hidden');
      } else {
        state.currentBestEtf = null;
        els.bestEtfBtn.classList.add('hidden');
        els.bestEtfBtn.textContent = '';
      }
    }

    if (els.underlyingBtn) {
      const itemId = getItemId(detail);
      const listItem = state.items.find((it) => getItemId(it) === itemId);
      const ub = (detail && detail.underlying_benchmark) || (listItem && listItem.underlying_benchmark) || null;
      if (ub && ub.id) {
        state.currentUnderlyingBenchmark = ub;
        const codeStr = ub.code ? ` (${ub.code})` : '';
        els.underlyingBtn.textContent = `原K线 · ${ub.name}${codeStr} ↗`;
        els.underlyingBtn.title = `点击跳转查看对应原生指数/期货 K 线: ${ub.name}${codeStr}`;
        els.underlyingBtn.classList.remove('hidden');
      } else {
        state.currentUnderlyingBenchmark = null;
        els.underlyingBtn.classList.add('hidden');
        els.underlyingBtn.textContent = '';
      }
    }
  }

  function normTimeVal(v) {
    return typeof v === 'string' && /^\d+$/.test(v) ? Number(v) : v;
  }

  function normPointTimes(pt) {
    if (!pt || typeof pt !== 'object') return pt;
    const t = normTimeVal(pt.time);
    const e = normTimeVal(pt.exact_1d_time);
    if (t === pt.time && e === pt.exact_1d_time) return pt;
    return Object.assign({}, pt, { time: t, exact_1d_time: e });
  }

  function normLevelTimes(obj) {
    if (!obj || typeof obj !== 'object') return obj;
    const out = Object.assign({}, obj);
    if (out.start_time !== undefined) out.start_time = normTimeVal(out.start_time);
    if (out.end_time !== undefined) out.end_time = normTimeVal(out.end_time);
    if (out.startTime !== undefined) out.startTime = normTimeVal(out.startTime);
    if (out.endTime !== undefined) out.endTime = normTimeVal(out.endTime);
    if (out.time !== undefined) out.time = normTimeVal(out.time);
    if (Array.isArray(out.points)) out.points = out.points.map(normPointTimes);
    if (Array.isArray(out.curve_points)) out.curve_points = out.curve_points.map(normPointTimes);
    if (Array.isArray(out.upper_points)) out.upper_points = out.upper_points.map(normPointTimes);
    if (Array.isArray(out.lower_points)) out.lower_points = out.lower_points.map(normPointTimes);
    if (Array.isArray(out.neckline_points)) out.neckline_points = out.neckline_points.map(normPointTimes);
    return out;
  }

  function tfShortBadge(tf) {
    if (tf === '1M') return '月';
    if (tf === '1w') return '周';
    if (tf === '1d') return '日';
    if (tf === '1h') return '1H';
    return tf || '--';
  }

  function isSameCatalogItem(a, b) {
    if (!a || !b) return false;
    return a.id === b.id && a.timeframe === b.timeframe && a.label === b.label;
  }

  function getCatalogItems(detail) {
    const raw = detail && Array.isArray(detail.triggered_structures) ? detail.triggered_structures : [];
    const activeTfs = getActiveScoreTfs(detail);
    const filtered = raw.filter((it) => it && activeTfs.has(it.timeframe));
    filtered.sort((a, b) => Number(b.score || 0) - Number(a.score || 0));
    return filtered;
  }

  function renderCatalogDrawer() {
    const detail = state.selectedSymbol ? state.symbolDetailCache.get(state.selectedSymbol) : null;
    const activeTfs = getActiveScoreTfs(detail);

    if (!state.catalogOpen) {
      const raw = detail && Array.isArray(detail.triggered_structures) ? detail.triggered_structures : [];
      let count = 0;
      for (let i = 0; i < raw.length; i++) {
        const it = raw[i];
        if (it && activeTfs.has(it.timeframe)) count++;
      }
      if (els.catalogToggleBtn) {
        els.catalogToggleBtn.textContent = `结构目录 (${count})`;
        els.catalogToggleBtn.classList.remove('active-higher');
      }
      if (els.catalogDrawer && !els.catalogDrawer.classList.contains('hidden')) {
        els.catalogDrawer.classList.add('hidden');
      }
      if (els.catalogList) {
        for (const el of els.catalogList.querySelectorAll('.catalog-item.pinned')) {
          el.classList.remove('pinned');
        }
      }
      return;
    }

    const items = getCatalogItems(detail);
    state._catalogItems = items;

    if (els.catalogToggleBtn) {
      els.catalogToggleBtn.textContent = `结构目录 (${items.length})`;
      els.catalogToggleBtn.classList.add('active-higher');
    }

    if (!els.catalogDrawer || !els.catalogList) return;
    els.catalogDrawer.classList.remove('hidden');

    if (els.catalogSummary) {
      const tfOrder = is1hAllowed(detail) ? ['1M', '1w', '1d', '1h'] : ['1M', '1w', '1d'];
      const activeTfNames = tfOrder.filter((tf) => activeTfs.has(tf)).map(tfShortBadge);
      const tfText = activeTfNames.length > 0 ? activeTfNames.join('+') : '未选级别';
      const totalScore = items.reduce((acc, it) => acc + (Number(it.score) || 0), 0);
      els.catalogSummary.textContent = `${tfText} · 总分 ${totalScore.toFixed(1)}`;
    }

    if (items.length === 0) {
      els.catalogList.innerHTML = '<div class="catalog-empty">当前所选级别暂无触发结构</div>';
      return;
    }

    els.catalogList.innerHTML = items.map((it, idx) => {
      const tf = it.timeframe || '';
      const badge = tfShortBadge(tf);
      const label = escapeHtml(cleanLevelLabel(it.label || it.type || '关键结构'));
      const reason = escapeHtml(it.reason || '');
      const priceNum = Number(it.price_ref);
      const priceStr = Number.isFinite(priceNum) ? formatItemPrice(priceNum) : '--';
      const scoreNum = Number(it.score || 0);
      const isPinned = isSameCatalogItem(it, state.catalogPinnedItem);
      return `
        <div class="catalog-item${isPinned ? ' pinned' : ''}" data-cat-idx="${idx}">
          <div class="catalog-item-top">
            <div class="catalog-item-title">
              <span class="catalog-tf-badge tf-${escapeHtml(tf)}">${escapeHtml(badge)}</span>
              <span class="catalog-label" title="${label}">${label}</span>
            </div>
            <span class="catalog-score">+${scoreNum.toFixed(1)}</span>
          </div>
          <div class="catalog-item-bot">
            <span class="catalog-reason" title="${reason}">${reason || '结构触发'}</span>
            <span class="catalog-price">${priceStr}</span>
          </div>
        </div>
      `;
    }).join('');
  }

  const TF_RANK = { '1h': 0, '1d': 1, '1w': 2, '1M': 3 };

  function buildOverlayPayload(detail, currentTf) {
    const tfs = detail && detail.timeframes ? detail.timeframes : {};
    const curData = tfs[currentTf];
    if (!curData) return null;
    if (!curData._unpacked) {
      unpackSymbolDetail(detail, currentTf);
    }

    const activeCatItem = getActiveCatalogItem();
    const catTf = activeCatItem && activeCatItem.timeframe ? activeCatItem.timeframe : null;

    const curRank = TF_RANK[currentTf] !== undefined ? TF_RANK[currentTf] : 1;
    const allTfKeys = ['1h', '1d', '1w', '1M'];
    const allowedTfs = allTfKeys.filter(
      (tfKey) =>
        (state.overlays[tfKey] && (TF_RANK[tfKey] !== undefined ? TF_RANK[tfKey] : 1) >= curRank) ||
        tfKey === catTf
    );

    const combinedLevels = [];
    const combinedPatterns = [];
    const combinedFibLegs = [];
    const combinedZigzags = [];

    for (const tfKey of allowedTfs) {
      const td = tfs[tfKey];
      if (!td) continue;
      if (!td._unpacked) unpackSymbolDetail(detail, tfKey);
      for (const lv of td.key_levels || []) {
        combinedLevels.push(normLevelTimes(lv));
      }
      for (const p of td.patterns || []) {
        combinedPatterns.push(normLevelTimes(Object.assign({}, p, { timeframe: tfKey })));
      }
      if (td.fib_leg) {
        combinedFibLegs.push(normLevelTimes(Object.assign({}, td.fib_leg, { timeframe: tfKey })));
      }
    }

    const defaultZigzagTfs =
      currentTf === '1M' ? ['1M']
        : currentTf === '1w' ? ['1w', '1M']
          : currentTf === '1d' ? ['1d', '1w']
            : ['1h', '1d'];
    const zigzagTfs = allTfKeys.filter(
      (tfKey) =>
        defaultZigzagTfs.includes(tfKey) ||
        ((TF_RANK[tfKey] !== undefined ? TF_RANK[tfKey] : 1) > curRank && state.overlays[tfKey])
    );
    for (const tfKey of zigzagTfs) {
      const td = tfs[tfKey];
      if (td && !td._unpacked) unpackSymbolDetail(detail, tfKey);
      if (td && Array.isArray(td.zigzag) && td.zigzag.length > 0) {
        combinedZigzags.push({ tf: tfKey, points: td.zigzag.map(normPointTimes) });
      }
    }

    const needClimax1d = state.overlays['1d'] || currentTf === '1d' || catTf === '1d';
    if (needClimax1d && tfs['1d'] && !tfs['1d']._unpacked) {
      unpackSymbolDetail(detail, '1d');
    }
    const climaxData = (tfs['1d'] && tfs['1d'].climax_bars) || [];
    const candlePatternsRaw = Array.isArray(curData.candle_patterns) ? curData.candle_patterns : [];
    const skipCandlePatterns = Boolean(detail && detail.skip_candle_patterns);
    let candlePatterns = skipCandlePatterns
      ? []
      : candlePatternsRaw.map((cp) => normLevelTimes(Object.assign({}, cp, { timeframe: cp.timeframe || currentTf })));
    if (
      !skipCandlePatterns &&
      catTf &&
      catTf !== currentTf &&
      activeCatItem &&
      activeCatItem.type === 'candle_pattern' &&
      tfs[catTf]
    ) {
      if (!tfs[catTf]._unpacked) unpackSymbolDetail(detail, catTf);
      if (Array.isArray(tfs[catTf].candle_patterns)) {
        const extraCp = tfs[catTf].candle_patterns.map((cp) =>
          normLevelTimes(Object.assign({}, cp, { timeframe: cp.timeframe || catTf }))
        );
        candlePatterns = candlePatterns.concat(extraCp);
      }
    }

    if (tfs['1w'] && tfs['1w'].vp) normalizeVpObj(tfs['1w'].vp);
    if (tfs['1d'] && tfs['1d'].vp) normalizeVpObj(tfs['1d'].vp);
    const weeklyVp = (tfs['1w'] && tfs['1w'].vp) || (tfs['1d'] && tfs['1d'].vp) || curData.vp || null;

    if (state.selectedLeg) {
      for (const tfKey of allTfKeys) {
        if (tfs[tfKey] && !tfs[tfKey]._unpacked) {
          unpackSymbolDetail(detail, tfKey);
        }
      }
    }
    if (catTf && tfs[catTf] && !tfs[catTf]._unpacked) {
      unpackSymbolDetail(detail, catTf);
    }
    const monthlyBars = (tfs['1M'] && tfs['1M']._unpacked && tfs['1M'].bars) || [];
    const weeklyBars = (tfs['1w'] && tfs['1w']._unpacked && tfs['1w'].bars) || [];
    const dailyBars = (tfs['1d'] && tfs['1d']._unpacked && tfs['1d'].bars) || [];
    const hourlyBars = (tfs['1h'] && tfs['1h']._unpacked && tfs['1h'].bars) || [];

    return {
      symbolKey: `${state.selectedSymbol || getItemId(detail)}|${state.cacheVersion || ''}|${(curData.bars || []).length}`,
      currentTf,
      bars: curData.bars || [],
      monthlyBars,
      weeklyBars,
      dailyBars,
      hourlyBars,
      vp: weeklyVp,
      latestClose: detail.latest_close,
      zigzag: (curData.zigzag || []).map(normPointTimes),
      zigzags: combinedZigzags,
      calc_window_start_time: normTimeVal(curData.calc_window_start_time) || null,
      calc_window_start_ts: curData.calc_window_start_ts || null,
      key_levels: combinedLevels,
      patterns: combinedPatterns,
      fib_legs: combinedFibLegs,
      climax_bars: state.overlays['1d'] || currentTf === '1d' || catTf === '1d' ? climaxData : [],
      candle_patterns: candlePatterns,
      skip_candle_patterns: skipCandlePatterns,
      underlying_benchmark: (detail && detail.underlying_benchmark) || null,
    };
  }

  function applyViewportRange(bars) {
    if (!state.chart || !bars || bars.length === 0) return;
    if (state.viewportSaveTimer) {
      clearTimeout(state.viewportSaveTimer);
      state.viewportSaveTimer = null;
    }
    state.isApplyingViewport = true;
    try {
      const saved = UserPrefsStore.getViewport(state.selectedSymbol, state.timeframe);
      if (saved && saved.from < bars.length && saved.to > 0 && (saved.to - saved.from) >= 5) {
        state.chart.timeScale().setVisibleLogicalRange({
          from: saved.from,
          to: saved.to,
        });
        return;
      }
      if (state.viewportBars === 'all') {
        state.chart.timeScale().fitContent();
        if (state.timeframe === '1d' && state.selectedSymbol) {
          const detail = state.symbolDetailCache.get(state.selectedSymbol);
          if (detail) loadOlderDailyHistory(detail, true);
        }
        return;
      }
      const count =
        state.viewportBars === '250' ? 250
          : state.timeframe === '1M' ? 96
            : state.timeframe === '1w' ? 120
              : 150;
      if (bars.length > count) {
        state.chart.timeScale().setVisibleLogicalRange({
          from: bars.length - count,
          to: bars.length + 8,
        });
      } else {
        state.chart.timeScale().fitContent();
      }
    } finally {
      window.requestAnimationFrame(() => {
        state.isApplyingViewport = false;
      });
    }
  }

  function applyHigherTfToOverlays() {
    if (state.timeframe === '1M') {
      state.overlays['1M'] = true;
      state.overlays['1w'] = false;
      state.overlays['1d'] = false;
      state.overlays['1h'] = false;
    } else if (state.timeframe === '1w') {
      state.overlays['1M'] = state.showHigherTf;
      state.overlays['1w'] = true;
      state.overlays['1d'] = false;
      state.overlays['1h'] = false;
    } else if (state.timeframe === '1d') {
      state.overlays['1M'] = false;
      state.overlays['1w'] = state.showHigherTf;
      state.overlays['1d'] = true;
      state.overlays['1h'] = false;
    } else {
      state.overlays['1M'] = false;
      state.overlays['1w'] = false;
      state.overlays['1d'] = state.showHigherTf;
      state.overlays['1h'] = true;
    }
  }

  function syncOverlayButtonsState() {
    const curRank = TF_RANK[state.timeframe] !== undefined ? TF_RANK[state.timeframe] : 1;
    for (const btn of els.tfOverlayBar.querySelectorAll('.layer-chip')) {
      const ov = btn.dataset.overlay;
      const ovRank = TF_RANK[ov] !== undefined ? TF_RANK[ov] : 1;
      const applicable = ovRank >= curRank;
      btn.classList.toggle('disabled', !applicable);
      btn.classList.toggle('active', applicable && Boolean(state.overlays[ov]));
    }
    if (els.higherTfBtn) {
      const hasHigher = state.timeframe !== '1M';
      els.higherTfBtn.disabled = !hasHigher;
      els.higherTfBtn.classList.toggle('disabled', !hasHigher);
      els.higherTfBtn.classList.toggle('active-higher', hasHigher && state.showHigherTf);
    }
  }

  function renderChartForTimeframe(detail, tf) {
    initChart();
    syncOverlayButtonsState();
    if (!state.chart || !detail || !detail.timeframes) return;
    const tfData = detail.timeframes[tf];
    if (!tfData || !Array.isArray(tfData.bars) || tfData.bars.length === 0) {
      if (state.indicatorManager) state.indicatorManager.setBars([]);
      if (state.drawingManager) state.drawingManager.setContext(getItemId(detail), tf, []);
      updatePrimitives(null);
      state.candleSeries.setData([]);
      state.currentBars = [];
      state.lastRenderedTimeKind = null;
      return;
    }

    const timeKind = tf === '1h' ? 'num' : 'str';
    const isCrossTimeFormat = state.lastRenderedTimeKind !== null && state.lastRenderedTimeKind !== timeKind;

    if (isCrossTimeFormat || state.lastRenderedTimeKind === null) {
      state.chart.applyOptions({
        timeScale: { timeVisible: tf === '1h', secondsVisible: false },
      });
    }

    if (!tfData._unpacked || !tfData._candles) {
      unpackSymbolDetail(detail, tf);
    }
    const bars = tfData.bars;
    state.currentBars = bars;

    state.isApplyingViewport = true;
    if (state.viewportSaveTimer) {
      clearTimeout(state.viewportSaveTimer);
      state.viewportSaveTimer = null;
    }
    // 仅当跨时间格式切换（1h <-> 1d/1w）时先清空指标、旧图元与主图旧时间轴索引，防止 LightweightCharts 混用时间格式报错
    if (isCrossTimeFormat) {
      if (state.indicatorManager) state.indicatorManager.setBars([]);
      if (state.drawingManager) state.drawingManager.setContext(getItemId(detail), tf, []);
      updatePrimitives(null);
      state.candleSeries.setData([]);
    }

    const candles = tfData._candles || bars.map((b) => ({
      time: b.time,
      open: Number(b.open),
      high: Number(b.high),
      low: Number(b.low),
      close: Number(b.close),
    }));
    state.candleSeries.setData(candles);
    state.lastRenderedTimeKind = timeKind;

    if (state.indicatorManager) state.indicatorManager.setBars(bars);
    if (state.drawingManager) state.drawingManager.setContext(getItemId(detail), tf, bars);

    applyViewportRange(bars);
    refreshPrimitivesOnly();
  }

  function buildPrimitiveOptions() {
    const activeCatItem = getActiveCatalogItem();
    const opts = {
      showZigzag: state.layers.zigzag,
      showZones: state.layers.zones,
      showGaps: state.layers.gaps,
      showClimax: state.layers.climax,
      showCandlePatterns: state.layers.candle_patterns,
      showVp: state.layers.vp,
      showHsr: state.layers.hsr,
      showTrendlines: state.layers.trendlines,
      showPatterns: state.layers.patterns,
      showFib: state.layers.fib,
      showMaLevel: state.layers.ma_level,
      farMode: state.farMode,
      focusedIds: getActiveFocusedIds(),
      selectedLeg: state.selectedLeg,
      catalogDimAll: Boolean(state.catalogOpen),
      focusedCatalogItem: activeCatItem,
    };

    if (activeCatItem) {
      const t = String(activeCatItem.type || '');
      const idStr = String(activeCatItem.id || '');
      if (t === 'consolidation_zone') opts.showZones = true;
      else if (t === 'gap') opts.showGaps = true;
      else if (t === 'horizontal_sr') opts.showHsr = true;
      else if (t === 'trendline') opts.showTrendlines = true;
      else if (t.startsWith('fib_') || t === 'fib_leg') opts.showFib = true;
      else if (t === 'ma_level' || activeCatItem.category === 'ma_level' || idStr.includes('_ma')) opts.showMaLevel = true;
      else if (t === 'vp_poc' || idStr.includes('vp_poc')) opts.showVp = true;
      else if (t.startsWith('climax') || idStr.includes('climax')) opts.showClimax = true;
      else if (t === 'candle_pattern' || idStr.includes('_cp_')) opts.showCandlePatterns = true;
      else if (activeCatItem.pattern_id || t.includes('pattern') || t.includes('triangle') || t.includes('wedge') || t.includes('channel') || t.includes('rounding') || t.includes('top') || t.includes('bottom')) {
        opts.showPatterns = true;
      }
    }

    return opts;
  }

  function updatePrimitivesFocusOnly() {
    if (state.focusRafPending) return;
    state.focusRafPending = true;
    window.requestAnimationFrame(() => {
      state.focusRafPending = false;
      const opts = buildPrimitiveOptions();
      if (state.primitives.zones && state.primitives.zones.setOptions) state.primitives.zones.setOptions(opts);
      if (state.primitives.vp && state.primitives.vp.setOptions) state.primitives.vp.setOptions(opts);
      if (state.primitives.trendlinePattern && state.primitives.trendlinePattern.setOptions) state.primitives.trendlinePattern.setOptions(opts);
      if (state.primitives.climax && state.primitives.climax.setOptions) state.primitives.climax.setOptions(opts);
    });
  }

  function refreshPrimitivesOnly() {
    if (state.primRafPending) return;
    state.primRafPending = true;
    window.requestAnimationFrame(() => {
      state.primRafPending = false;
      const detail = state.symbolDetailCache.get(state.selectedSymbol);
      if (!detail) return;
      const activeCatItem = getActiveCatalogItem();
      const catTf = activeCatItem && activeCatItem.timeframe
        ? `${activeCatItem.timeframe}:${activeCatItem.type === 'candle_pattern' ? 'cp' : ''}`
        : '';
      const overlaysKey = ['1M', '1w', '1d', '1h'].map((k) => (state.overlays[k] ? '1' : '0')).join('');
      const selectedLegKey = state.selectedLeg ? state.selectedLeg.id : '';
      const cacheKey = `${state.selectedSymbol}|${state.timeframe}|${overlaysKey}|${catTf}|${selectedLegKey}`;
      let payload = state._overlayCache.get(cacheKey);
      if (!payload) {
        payload = buildOverlayPayload(detail, state.timeframe);
        if (payload) {
          if (state._overlayCache.size >= 12) {
            const firstKey = state._overlayCache.keys().next().value;
            state._overlayCache.delete(firstKey);
          }
          state._overlayCache.set(cacheKey, payload);
        }
      }
      updatePrimitives(payload);
    });
  }

  function updatePrimitives(payload) {
    const opts = buildPrimitiveOptions();

    const bars = (payload && payload.bars) || [];
    const keyLevels = (payload && payload.key_levels) || [];

    if (state.primitives.zones) state.primitives.zones.setData(keyLevels, bars, opts);
    if (state.primitives.vp) state.primitives.vp.setData(payload, opts);
    if (state.primitives.trendlinePattern) state.primitives.trendlinePattern.setData(payload, opts);
    if (state.primitives.climax) state.primitives.climax.setData(payload, opts);
  }

  function setTimeframe(tf) {
    if (tf === '1h' && !is1hAllowed()) {
      tf = '1d';
    }
    state.timeframe = tf;
    applyHigherTfToOverlays();
    state.selectedLevelIds = null;
    state.hoverFocusIds = null;
    state.selectedLeg = null;
    if (els.ohlcHud) els.ohlcHud.classList.add('hidden');
    hideLevelPopover();

    if (isMobilePortrait() && els.workspace && !els.workspace.classList.contains('sidebar-collapsed')) {
      els.workspace.classList.add('sidebar-collapsed');
      if (els.sidebarToggleBtn) els.sidebarToggleBtn.textContent = '▶';
    }
    for (const btn of els.tfSwitcher.querySelectorAll('.tf-btn')) {
      btn.classList.toggle('active', btn.dataset.tf === tf);
    }
    saveUserPrefs();
    const detail = state.symbolDetailCache.get(state.selectedSymbol);
    if (detail) renderChartForTimeframe(detail, tf);
  }

  function closeAllDropdowns() {
    els.layersMenu.classList.add('hidden');
    els.indicatorMenu.classList.add('hidden');
    if (els.scoreTfMenu) els.scoreTfMenu.classList.add('hidden');
    if (els.fundFlowMenu) els.fundFlowMenu.classList.add('hidden');
  }

  function bindEvents() {
    if (els.bestEtfBtn) {
      els.bestEtfBtn.addEventListener('click', async () => {
        const best = state.currentBestEtf;
        if (!best || !best.id) return;
        state.board = 'etf';
        if (els.boardTabs) {
          for (const tab of els.boardTabs.querySelectorAll('.board-tab')) {
            tab.classList.toggle('active', tab.dataset.board === 'etf');
          }
        }
        state.selectedCategories.clear();
        state.sectorSignals.clear();
        state.sectorDedup = false;
        state.searchQuery = '';
        if (els.searchInput) els.searchInput.value = '';
        renderCategoryFilters();
        syncSectorUI();
        syncTimeframeAvailability();
        state.items = getBoardItems(state.report, 'etf');
        applyFilters();
        scheduleAllBoardsPreload('etf');
        if (best.in_pool === false && !state.extraEtfsLoaded) {
          await loadExtraEtfsIndex();
        }
        await selectSymbol(best.id);
        showToast(`已跳转至关联ETF: ${best.name} (${best.code})`, 2600);
      });
    }

    if (els.underlyingBtn) {
      els.underlyingBtn.addEventListener('click', async () => {
        const ub = state.currentUnderlyingBenchmark;
        if (!ub || !ub.id) return;
        if (state.board !== 'index') {
          await switchBoard('index');
        }
        await selectSymbol(ub.id);
        const codeStr = ub.code ? ` (${ub.code})` : '';
        showToast(`已跳转至原K线: ${ub.name}${codeStr}`, 2600);
      });
    }

    els.sidebarToggleBtn.addEventListener('click', () => {
      const collapsed = els.workspace.classList.toggle('sidebar-collapsed');
      els.sidebarToggleBtn.textContent = collapsed ? '▶' : '◀';
      if (isMobileLandscape()) {
        state.userCollapsedInLandscape = collapsed;
      }
      state.savedSidebarCollapsed = collapsed;
      saveUserPrefs();
    });

    if (els.landscapeFullscreenBtn) {
      els.landscapeFullscreenBtn.addEventListener('click', () => {
        toggleLandscapeFullscreen();
      });
    }

    if (els.portraitEnterLandscapeBtn) {
      els.portraitEnterLandscapeBtn.addEventListener('click', () => {
        enterLandscapeFullscreen();
      });
    }

    if (els.portraitHintDismissBtn) {
      els.portraitHintDismissBtn.addEventListener('click', () => {
        state.portraitHintDismissed = true;
        if (els.mobilePortraitHint) els.mobilePortraitHint.classList.add('hidden');
      });
    }

    document.addEventListener('fullscreenchange', () => {
      syncFullscreenBtn();
      applyMobileLayoutState();
    });
    document.addEventListener('webkitfullscreenchange', () => {
      syncFullscreenBtn();
      applyMobileLayoutState();
    });
    window.addEventListener('resize', applyMobileLayoutState);
    window.addEventListener('orientationchange', applyMobileLayoutState);

    els.tfSwitcher.addEventListener('click', (e) => {
      const btn = e.target.closest('.tf-btn');
      if (!btn) return;
      setTimeframe(btn.dataset.tf);
    });

    if (els.higherTfBtn) {
      els.higherTfBtn.addEventListener('click', () => {
        if (state.timeframe === '1M') return;
        state.showHigherTf = !state.showHigherTf;
        applyHigherTfToOverlays();
        syncOverlayButtonsState();
        refreshPrimitivesOnly();
        saveUserPrefs();
      });
    }

    els.farModeBtn.addEventListener('click', () => {
      state.farMode = state.farMode === 'dim' ? 'hide' : 'dim';
      const isHide = state.farMode === 'hide';
      els.farModeBtn.textContent = isHide ? '远端: 隐藏' : '远端: 淡化';
      els.farModeBtn.classList.toggle('active-hide', isHide);
      refreshPrimitivesOnly();
      saveUserPrefs();
    });

    els.layersBtn.addEventListener('click', (e) => {
      e.stopPropagation();
      const willShow = els.layersMenu.classList.contains('hidden');
      closeAllDropdowns();
      if (willShow) els.layersMenu.classList.remove('hidden');
    });

    els.indicatorBtn.addEventListener('click', (e) => {
      e.stopPropagation();
      const willShow = els.indicatorMenu.classList.contains('hidden');
      closeAllDropdowns();
      if (willShow) els.indicatorMenu.classList.remove('hidden');
    });

    document.addEventListener('click', (e) => {
      if (
        !e.target.closest('#layersDropdownWrap') &&
        !e.target.closest('#indicatorDropdownWrap') &&
        !e.target.closest('#scoreSortWrap') &&
        !e.target.closest('#fundFlowSortWrap')
      ) {
        closeAllDropdowns();
      }
    });

    if (els.scoreTfDropdownBtn && els.scoreTfMenu) {
      els.scoreTfDropdownBtn.addEventListener('click', (e) => {
        e.stopPropagation();
        const willShow = els.scoreTfMenu.classList.contains('hidden');
        closeAllDropdowns();
        if (willShow) {
          els.scoreTfMenu.style.left = '';
          els.scoreTfMenu.style.right = '0';
          els.scoreTfMenu.classList.remove('hidden');
          const menuRect = els.scoreTfMenu.getBoundingClientRect();
          if (menuRect.left < 8) {
            els.scoreTfMenu.style.right = 'auto';
            els.scoreTfMenu.style.left = '0';
          }
          const updatedRect = els.scoreTfMenu.getBoundingClientRect();
          if (updatedRect.right > window.innerWidth - 8) {
            els.scoreTfMenu.style.left = 'auto';
            els.scoreTfMenu.style.right = '0';
          }
        }
      });

      els.scoreTfMenu.addEventListener('click', (e) => {
        e.stopPropagation();
      });

      els.scoreTfMenu.addEventListener('change', (e) => {
        const cb = e.target.closest('input[type="checkbox"]');
        if (!cb) return;
        if (cb.checked) state.scoreTfs.add(cb.value);
        else state.scoreTfs.delete(cb.value);
        let clearedPin = false;
        if (state.catalogPinnedItem && !state.scoreTfs.has(state.catalogPinnedItem.timeframe)) {
          state.catalogPinnedItem = null;
          clearedPin = true;
        }
        saveUserPrefs();
        applyFilters();
        renderCatalogDrawer();
        if (clearedPin) refreshPrimitivesOnly();
      });
    }

    if (els.fundFlowPeriodBtn && els.fundFlowMenu) {
      els.fundFlowPeriodBtn.addEventListener('click', (e) => {
        e.stopPropagation();
        const willShow = els.fundFlowMenu.classList.contains('hidden');
        closeAllDropdowns();
        if (willShow) {
          els.fundFlowMenu.style.left = '';
          els.fundFlowMenu.style.right = '0';
          els.fundFlowMenu.classList.remove('hidden');
          const menuRect = els.fundFlowMenu.getBoundingClientRect();
          if (menuRect.left < 8) {
            els.fundFlowMenu.style.right = 'auto';
            els.fundFlowMenu.style.left = '0';
          }
          const updatedRect = els.fundFlowMenu.getBoundingClientRect();
          if (updatedRect.right > window.innerWidth - 8) {
            els.fundFlowMenu.style.left = 'auto';
            els.fundFlowMenu.style.right = '0';
          }
        }
      });

      els.fundFlowMenu.addEventListener('click', (e) => {
        e.stopPropagation();
        const itemBtn = e.target.closest('.fund-flow-item');
        if (!itemBtn || !itemBtn.dataset.period) return;
        state.fundFlowPeriod = itemBtn.dataset.period;
        for (const node of els.fundFlowMenu.querySelectorAll('.fund-flow-item')) {
          node.classList.toggle('active', node === itemBtn);
        }
        state.sortBy = 'fund_flow';
        state.sortDir = 'desc';
        els.fundFlowMenu.classList.add('hidden');
        updateSortBarUI();
        saveUserPrefs();
        applyFilters();
      });
    }

    if (els.catalogToggleBtn) {
      els.catalogToggleBtn.addEventListener('click', () => {
        state.catalogOpen = !state.catalogOpen;
        if (!state.catalogOpen) {
          state.catalogHoverItem = null;
          state.catalogPinnedItem = null;
        }
        renderCatalogDrawer();
        refreshPrimitivesOnly();
        saveUserPrefs();
      });
    }

    if (els.catalogCloseBtn) {
      els.catalogCloseBtn.addEventListener('click', () => {
        state.catalogOpen = false;
        state.catalogHoverItem = null;
        state.catalogPinnedItem = null;
        renderCatalogDrawer();
        refreshPrimitivesOnly();
        saveUserPrefs();
      });
    }

    if (els.catalogList) {
      const needsCatalogPayloadRefresh = (it) =>
        Boolean(it && (it.timeframe !== state.timeframe || it.type === 'climax' || it.type === 'candle_pattern'));

      els.catalogList.addEventListener('mouseover', (e) => {
        const row = e.target.closest('.catalog-item');
        if (!row) return;
        const idx = Number(row.dataset.catIdx);
        const item = Number.isFinite(idx) ? state._catalogItems[idx] : null;
        if (!item || isSameCatalogItem(item, state.catalogHoverItem)) return;
        const prevHover = state.catalogHoverItem;
        state.catalogHoverItem = item;
        if (needsCatalogPayloadRefresh(item) || needsCatalogPayloadRefresh(prevHover)) {
          refreshPrimitivesOnly();
        } else {
          updatePrimitivesFocusOnly();
        }
      });

      els.catalogList.addEventListener('mouseleave', () => {
        const prevHover = state.catalogHoverItem;
        if (!prevHover) return;
        state.catalogHoverItem = null;
        if (needsCatalogPayloadRefresh(prevHover)) {
          refreshPrimitivesOnly();
        } else {
          updatePrimitivesFocusOnly();
        }
      });

      els.catalogList.addEventListener('click', (e) => {
        const row = e.target.closest('.catalog-item');
        if (!row) return;
        const idx = Number(row.dataset.catIdx);
        const item = Number.isFinite(idx) ? state._catalogItems[idx] : null;
        if (!item) return;
        if (isSameCatalogItem(item, state.catalogPinnedItem)) {
          state.catalogPinnedItem = null;
        } else {
          state.catalogPinnedItem = item;
        }
        for (const node of els.catalogList.querySelectorAll('.catalog-item')) {
          node.classList.toggle('pinned', Number(node.dataset.catIdx) === idx && state.catalogPinnedItem !== null);
        }
        refreshPrimitivesOnly();
      });
    }

    els.viewportSwitcher.addEventListener('click', (e) => {
      const btn = e.target.closest('.seg-btn');
      if (!btn) return;
      state.viewportBars = btn.dataset.bars;
      for (const b of els.viewportSwitcher.querySelectorAll('.seg-btn')) {
        b.classList.toggle('active', b === btn);
      }
      if (state.selectedSymbol && state.timeframe) {
        UserPrefsStore.deleteViewport(state.selectedSymbol, state.timeframe);
      }
      saveUserPrefs();
      applyViewportRange(state.currentBars);
    });

    els.tfOverlayBar.addEventListener('click', (e) => {
      const chip = e.target.closest('.layer-chip');
      if (!chip || chip.classList.contains('disabled')) return;
      const ov = chip.dataset.overlay;
      state.overlays[ov] = !state.overlays[ov];
      if (state.timeframe === '1w') {
        state.showHigherTf = Boolean(state.overlays['1M']);
      } else if (state.timeframe === '1d') {
        state.showHigherTf = Boolean(state.overlays['1w'] || state.overlays['1M']);
      } else if (state.timeframe === '1h') {
        state.showHigherTf = Boolean(state.overlays['1d'] || state.overlays['1w'] || state.overlays['1M']);
      }
      syncOverlayButtonsState();
      refreshPrimitivesOnly();
      saveUserPrefs();
    });

    els.layersBar.addEventListener('click', (e) => {
      const chip = e.target.closest('.layer-chip');
      if (!chip) return;
      const key = chip.dataset.layer;
      state.layers[key] = !state.layers[key];
      chip.classList.toggle('active', state.layers[key]);
      refreshPrimitivesOnly();
      saveUserPrefs();
    });

    if (els.resetUserPrefsBtn) {
      els.resetUserPrefsBtn.addEventListener('click', () => {
        resetAllUserPrefs();
      });
    }

    els.indicatorMenu.addEventListener('change', (e) => {
      const cb = e.target.closest('input[data-ind]');
      if (!cb || !state.indicatorManager) return;
      state.indicatorManager.toggle(cb.dataset.ind);
      saveUserPrefs();
    });

    els.drawingToolbar.addEventListener('click', (e) => {
      const btn = e.target.closest('.draw-btn');
      if (!btn || !state.drawingManager) return;
      if (btn.dataset.tool) {
        state.drawingManager.setTool(btn.dataset.tool);
      } else if (btn.dataset.action === 'undo') {
        state.drawingManager.undo();
      } else if (btn.dataset.action === 'delete') {
        state.drawingManager.deleteSelected();
      } else if (btn.dataset.action === 'clear') {
        state.drawingManager.clearAll();
      }
    });

    if (els.hdrStarBtn) {
      els.hdrStarBtn.addEventListener('click', () => {
        if (state.selectedSymbol) toggleStar(state.board, state.selectedSymbol);
      });
    }

    if (els.boardTabs) {
      els.boardTabs.addEventListener('click', (e) => {
        const tab = e.target.closest('.board-tab');
        if (!tab || !tab.dataset.board) return;
        switchBoard(tab.dataset.board);
      });
    }

    els.searchInput.addEventListener('input', (e) => {
      state.searchQuery = e.target.value;
      applyFilters();
    });

    els.categoryFilters.addEventListener('click', (e) => {
      const pill = e.target.closest('.pill');
      if (!pill) return;
      if (pill.dataset.cat === 'all') {
        state.selectedCategories.clear();
        state.sectorSignals.clear();
        state.sectorDedup = false;
        state.onlyTodayRec = false;
      } else if (pill.dataset.cat) {
        const cat = pill.dataset.cat;
        if (state.selectedCategories.has(cat)) state.selectedCategories.delete(cat);
        else state.selectedCategories.add(cat);
      } else if (pill.dataset.filterRole === 'dedup') {
        state.sectorDedup = !state.sectorDedup;
      } else if (pill.dataset.filterRole === 'today_rec') {
        state.onlyTodayRec = !state.onlyTodayRec;
      } else if (pill.dataset.signal) {
        const sig = pill.dataset.signal;
        if (state.sectorSignals.has(sig)) state.sectorSignals.delete(sig);
        else state.sectorSignals.add(sig);
      }
      syncCategoryFilterPills();
      saveUserPrefs();
      applyFilters();
    });

    if (els.sortBar) {
      els.sortBar.addEventListener('click', (e) => {
        const btn = e.target.closest('.sort-btn');
        if (!btn || !btn.dataset.sort) return;
        const nextSort = btn.dataset.sort;
        if (state.sortBy === nextSort) {
          state.sortDir = state.sortDir === 'desc' ? 'asc' : 'desc';
        } else {
          state.sortBy = nextSort;
          state.sortDir = 'desc';
        }
        updateSortBarUI();
        saveUserPrefs();
        applyFilters();
      });
    }

    // Keyboard shortcuts: ↑/↓/Numpad8/2 switch symbol, ←/→/Numpad4/6 switch timeframe, Ctrl+←/→/Numpad4/6 switch board, 1/2/3/4 switch timeframe, Esc close popups
    const TF_ORDER = ['1M', '1w', '1d', '1h'];
    const BOARD_ORDER = ['etf', 'sector', 'index'];
    document.addEventListener('keydown', (e) => {
      const activeEl = document.activeElement;
      const tag = activeEl ? activeEl.tagName : '';
      const inInput = tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT' || Boolean(activeEl && activeEl.isContentEditable);

      if (e.key === 'Escape') {
        closeAllDropdowns();
        hideLevelPopover();
        if (state.selectedLevelIds || state.selectedLeg) {
          state.selectedLevelIds = null;
          state.selectedLeg = null;
          refreshPrimitivesOnly();
        }
        if (inInput && activeEl) activeEl.blur();
        return;
      }

      if (inInput) return;

      const hasMod = e.ctrlKey || e.metaKey;
      const isLeft = e.key === 'ArrowLeft' || e.code === 'Numpad4';
      const isRight = e.key === 'ArrowRight' || e.code === 'Numpad6';
      const isUp = e.key === 'ArrowUp' || e.code === 'Numpad8';
      const isDown = e.key === 'ArrowDown' || e.code === 'Numpad2';

      if (isLeft || isRight) {
        e.preventDefault();
        if (hasMod) {
          const bIdx = BOARD_ORDER.indexOf(state.board);
          const nextBoard = isRight
            ? BOARD_ORDER[(bIdx + 1) % BOARD_ORDER.length]
            : BOARD_ORDER[(bIdx - 1 + BOARD_ORDER.length) % BOARD_ORDER.length];
          switchBoard(nextBoard);
        } else {
          const tfOrder = is1hAllowed() ? TF_ORDER : ['1M', '1w', '1d'];
          const tfIdx = tfOrder.indexOf(state.timeframe);
          const curIdx = tfIdx >= 0 ? tfIdx : tfOrder.length - 1;
          const nextTf = isRight
            ? tfOrder[(curIdx + 1) % tfOrder.length]
            : tfOrder[(curIdx - 1 + tfOrder.length) % tfOrder.length];
          setTimeframe(nextTf);
        }
      } else if (isUp || isDown) {
        e.preventDefault();
        if (state.filteredItems.length === 0) return;
        const idx = state.filteredItems.findIndex((it) => getItemId(it) === state.selectedSymbol);
        let nextIdx = 0;
        if (idx >= 0) {
          nextIdx = isDown
            ? (idx + 1) % state.filteredItems.length
            : (idx - 1 + state.filteredItems.length) % state.filteredItems.length;
        }
        selectSymbol(getItemId(state.filteredItems[nextIdx]));
      } else if (!hasMod && e.key === '1') {
        setTimeframe('1M');
      } else if (!hasMod && e.key === '2') {
        setTimeframe('1w');
      } else if (!hasMod && e.key === '3') {
        setTimeframe('1d');
      } else if (!hasMod && e.key === '4') {
        if (is1hAllowed()) setTimeframe('1h');
      }
    });

    if (els.coldStartNoticeClose) {
      els.coldStartNoticeClose.addEventListener('click', () => hideColdStartNotice());
    }

    els.refreshBtn.addEventListener('click', async () => {
      if (els.refreshBtn.disabled) return;
      els.refreshBtn.disabled = true;
      els.refreshBtn.classList.add('loading');
      els.refreshBtnText.textContent = '刷新中';

      const isStaticHost = window.location.hostname.endsWith('github.io') || window.location.protocol === 'file:';
      const staticHint = '云端盘中 10:30/11:30/14:00/15:00 及 15:30 收盘自动更新，网页保持开启会自动同步最新数据';

      try {
        if (isStaticHost) {
          state.rawDetailCache.clear();
          state.symbolDetailCache.clear();
          await loadReport(true);
          showToast(staticHint, 4000);
          return;
        }

        const resp = await fetch('./api/refresh', { method: 'POST' });
        if (resp.status === 404 || resp.status === 405) {
          state.rawDetailCache.clear();
          state.symbolDetailCache.clear();
          await loadReport(true);
          showToast(staticHint, 4000);
          return;
        }
        const result = await resp.json().catch(() => ({}));
        if (!resp.ok) throw new Error(result.detail || result.message || `HTTP ${resp.status}`);
        state.rawDetailCache.clear();
        state.symbolDetailCache.clear();
        await loadReport(true);
        showToast('已更新最新行情与关键位', 3000);
      } catch (_) {
        try {
          state.rawDetailCache.clear();
          state.symbolDetailCache.clear();
          await loadReport(true);
          showToast(staticHint, 4000);
        } catch (err) {
          showToast(`刷新失败: ${err.message}`, 3500);
        }
      } finally {
        els.refreshBtn.disabled = false;
        els.refreshBtn.classList.remove('loading');
        els.refreshBtnText.textContent = '刷新';
      }
    });
  }

  if ('serviceWorker' in navigator && location.protocol !== 'file:') {
    navigator.serviceWorker.register('./sw.js', { updateViaCache: 'none' }).catch(() => {});
  }

  restoreUserPrefs();
  applyUrlLaunchParams();
  syncAllUIFromState();
  bindEvents();
  initChart();
  if (state.indicatorManager && state.pendingIndicators) {
    state.indicatorManager.setEnabledMap(state.pendingIndicators);
    syncIndicatorMenuUI();
  }
  if (!isMobilePortrait() && els.workspace && els.sidebarToggleBtn) {
    els.workspace.classList.toggle('sidebar-collapsed', Boolean(state.savedSidebarCollapsed));
    els.sidebarToggleBtn.textContent = state.savedSidebarCollapsed ? '▶' : '◀';
  }
  applyMobileLayoutState();
  syncFullscreenBtn();
  loadReport(false);

  // 2026-12-21: 启动前台自动轮询与切回/恢复联网检测
  setInterval(() => {
    checkForRemoteDataUpdate(false);
  }, AUTO_POLL_INTERVAL_MS);
  document.addEventListener('visibilitychange', () => {
    if (!document.hidden) checkForRemoteDataUpdate(false);
  });
  window.addEventListener('online', () => {
    if (!document.hidden) checkForRemoteDataUpdate(false);
  });
})();
