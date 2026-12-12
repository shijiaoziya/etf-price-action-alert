/**
 * app.js
 * A股ETF价格行为学关键位雷达 — 极简专业看盘前端 (TradingView Lightweight Charts v5)
 */
(function () {
  'use strict';

  const UP_COLOR = '#ef5350';
  const DOWN_COLOR = '#26a69a';

  class LRUCache {
    constructor(maxSize) {
      this._maxSize = maxSize || 30;
      this._map = new Map();
    }
    get(key) {
      if (!this._map.has(key)) return null;
      const val = this._map.get(key);
      this._map.delete(key);
      this._map.set(key, val);
      return val;
    }
    set(key, val) {
      if (this._map.has(key)) this._map.delete(key);
      else if (this._map.size >= this._maxSize) {
        const oldestKey = this._map.keys().next().value;
        this._map.delete(oldestKey);
      }
      this._map.set(key, val);
    }
    has(key) { return this._map.has(key); }
    clear() { this._map.clear(); }
  }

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
    ],
  };

  const state = {
    report: null,
    board: 'etf',
    items: [],
    filteredItems: [],
    selectedSymbol: null,
    symbolDetailCache: new LRUCache(30),
    timeframe: '1d',
    viewportBars: '150',
    farMode: 'dim', // 'dim' | 'hide'
    showHigherTf: false,
    overlays: { '1w': false, '1d': true, '1h': false },
    layers: {
      zigzag: true,
      zones: true,
      gaps: true,
      climax: true,
      vp: true,
      hsr: true,
      trendlines: true,
      patterns: true,
      fib: false,
      ma_level: false,
    },
    categoryFilter: 'all',
    searchQuery: '',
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
  };

  const els = {
    workspace: document.getElementById('workspace'),
    sidebarToggleBtn: document.getElementById('sidebarToggleBtn'),
    hdrName: document.getElementById('hdrName'),
    hdrCode: document.getElementById('hdrCode'),
    hdrPrice: document.getElementById('hdrPrice'),
    tfSwitcher: document.getElementById('tfSwitcher'),
    higherTfBtn: document.getElementById('higherTfBtn'),
    farModeBtn: document.getElementById('farModeBtn'),
    layersBtn: document.getElementById('layersBtn'),
    layersMenu: document.getElementById('layersMenu'),
    viewportSwitcher: document.getElementById('viewportSwitcher'),
    tfOverlayBar: document.getElementById('tfOverlayBar'),
    layersBar: document.getElementById('layersBar'),
    indicatorBtn: document.getElementById('indicatorBtn'),
    indicatorMenu: document.getElementById('indicatorMenu'),
    refreshBtn: document.getElementById('refreshBtn'),
    refreshBtnText: document.getElementById('refreshBtnText'),
    boardTabs: document.getElementById('boardTabs'),
    searchInput: document.getElementById('searchInput'),
    categoryFilters: document.getElementById('categoryFilters'),
    etfList: document.getElementById('etfList'),
    drawingToolbar: document.getElementById('drawingToolbar'),
    chartWrapper: document.getElementById('chartWrapper'),
    chartContainer: document.getElementById('chartContainer'),
    ohlcHud: document.getElementById('ohlcHud'),
    levelPopover: document.getElementById('levelPopover'),
    chartLoading: document.getElementById('chartLoading'),
    toast: document.getElementById('toast'),
  };

  let toastTimer = null;
  function showToast(msg, durationMs) {
    els.toast.textContent = msg;
    els.toast.classList.remove('hidden');
    if (toastTimer) clearTimeout(toastTimer);
    toastTimer = setTimeout(() => {
      els.toast.classList.add('hidden');
    }, durationMs || 2800);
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

  function getActiveFocusedIds() {
    if (!state.hoverFocusIds && !state.selectedLevelIds) return null;
    const merged = new Set();
    if (state.selectedLevelIds) {
      for (const id of state.selectedLevelIds) merged.add(id);
    }
    if (state.hoverFocusIds) {
      for (const id of state.hoverFocusIds) merged.add(id);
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
    if (tf === '1w') return '周线';
    if (tf === '1d') return '日线';
    if (tf === '1h') return '1H';
    return tf || '';
  }

  function hideLevelPopover() {
    els.levelPopover.classList.add('hidden');
    els.levelPopover.innerHTML = '';
  }

  function showLevelPopover(x, y, hits) {
    if (!hits || hits.length === 0) {
      hideLevelPopover();
      return;
    }
    const rowsHtml = hits.slice(0, 6).map(({ level: lv }) => {
      const cleanLbl = cleanLevelLabel(lv.label);
      const name = !lv.timeframe || cleanLbl.startsWith(tfLabel(lv.timeframe))
        ? cleanLbl
        : `${tfLabel(lv.timeframe)} · ${cleanLbl}`;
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
      const latestClose = bars && bars.length > 0 ? Number(bars[bars.length - 1].close) : Number(bar.close);
      const distPct = bar.close > 0 ? ((latestClose - bar.close) / bar.close) * 100 : 0;
      const distCls = distPct >= 0 ? 'up-text' : 'down-text';
      const distSign = distPct >= 0 ? '+' : '';
      const timeStr = formatChartTime(param.time);
      els.ohlcHud.innerHTML = `${timeStr} &nbsp; 开 ${Number(bar.open).toFixed(3)} &nbsp; 高 ${Number(bar.high).toFixed(3)} &nbsp; 低 ${Number(bar.low).toFixed(3)} &nbsp; 收 ${Number(bar.close).toFixed(3)} &nbsp; 距今 <span class="${distCls}">${distSign}${distPct.toFixed(2)}%</span>`;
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
        const hits = window.PAHitRegistry.hitTest(x, y, 8);
        const nextSet = hits.length > 0 ? new Set(hits.map((h) => h.level.id)) : null;
        els.chartContainer.style.cursor = nextSet ? 'pointer' : 'default';
        if (!setsEqual(state.hoverFocusIds, nextSet)) {
          state.hoverFocusIds = nextSet;
          refreshPrimitivesOnly();
        }
      });
    });

    els.chartContainer.addEventListener('mouseleave', () => {
      if (els.ohlcHud) els.ohlcHud.classList.add('hidden');
      if (state.hoverFocusIds) {
        state.hoverFocusIds = null;
        refreshPrimitivesOnly();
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

    els.chartContainer.addEventListener('click', (e) => {
      if (!isPointerMode() || !window.PAHitRegistry) return;
      if (Math.hypot(e.clientX - downX, e.clientY - downY) >= 4) return;

      const rect = els.chartContainer.getBoundingClientRect();
      const x = e.clientX - rect.left;
      const y = e.clientY - rect.top;
      const hits = window.PAHitRegistry.hitTestCluster(x, y, 8, 7);

      if (hits.length > 0) {
        const legHit = hits.find((h) => h.level && h.level.kind === 'zigzag_leg');
        if (legHit && hits[0].level.kind === 'zigzag_leg') {
          if (state.selectedLeg && state.selectedLeg.id === legHit.level.id) {
            state.selectedLeg = null;
          } else {
            state.selectedLeg = legHit.level;
          }
          state.selectedLevelIds = null;
          hideLevelPopover();
          refreshPrimitivesOnly();
        } else {
          state.selectedLevelIds = new Set(hits.map((h) => h.level.id));
          showLevelPopover(x, y, hits);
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

  function renderCategoryFilters() {
    if (!els.categoryFilters) return;
    const cats = BOARD_CATEGORIES[state.board] || BOARD_CATEGORIES.etf;
    els.categoryFilters.innerHTML = cats
      .map((c) => `<button class="pill${c.cat === state.categoryFilter ? ' active' : ''}" data-cat="${c.cat}">${c.label}</button>`)
      .join('');
  }

  async function switchBoard(board) {
    if (!board || board === state.board) return;
    state.board = board;
    if (els.boardTabs) {
      for (const tab of els.boardTabs.querySelectorAll('.board-tab')) {
        tab.classList.toggle('active', tab.dataset.board === board);
      }
    }
    state.categoryFilter = 'all';
    state.searchQuery = '';
    if (els.searchInput) els.searchInput.value = '';
    renderCategoryFilters();

    state.items = getBoardItems(state.report, board);
    applyFilters();

    if (state.filteredItems.length > 0) {
      await selectSymbol(getItemId(state.filteredItems[0]));
    } else {
      state.selectedSymbol = null;
    }
  }

  async function loadReport(bustCache) {
    try {
      const qs = bustCache ? `?t=${Date.now()}` : '';
      const resp = await fetch(`./data/latest_report.json${qs}`, { cache: 'no-store' });
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      const data = await resp.json();
      state.report = data;
      state.items = getBoardItems(data, state.board);

      applyFilters();

      const hasSelected = state.selectedSymbol && state.items.some((it) => getItemId(it) === state.selectedSymbol);
      if ((!state.selectedSymbol || !hasSelected) && state.filteredItems.length > 0) {
        await selectSymbol(getItemId(state.filteredItems[0]));
      } else if (state.selectedSymbol) {
        await selectSymbol(state.selectedSymbol, bustCache);
      }
    } catch (err) {
      els.etfList.innerHTML = `<div class="empty-hint">加载失败: ${err.message}</div>`;
    }
  }

  function applyFilters() {
    const q = state.searchQuery.trim().toLowerCase();
    const cat = state.categoryFilter;

    state.filteredItems = state.items.filter((item) => {
      if (cat !== 'all' && item.category !== cat) return false;
      if (q) {
        const hay = `${item.symbol || ''} ${item.code || ''} ${item.id || ''} ${item.name || ''} ${item.sub_category || ''}`.toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });

    renderEtfList();
  }

  function renderEtfList() {
    if (state.filteredItems.length === 0) {
      els.etfList.innerHTML = '<div class="empty-hint">无匹配标的</div>';
      return;
    }

    const frag = document.createDocumentFragment();
    for (const item of state.filteredItems) {
      const itemId = getItemId(item);
      const displayCode = item.code || item.symbol || itemId;
      const div = document.createElement('div');
      div.className = `etf-item${itemId === state.selectedSymbol ? ' active' : ''}`;
      div.dataset.symbol = itemId;

      const chg = item.change_pct;
      const hasChg = chg !== undefined && chg !== null && Number.isFinite(Number(chg));
      const chgNum = hasChg ? Number(chg) : 0;
      const chgCls = chgNum > 0 ? 'up-text' : chgNum < 0 ? 'down-text' : '';
      const chgStr = hasChg ? `${chgNum >= 0 ? '+' : ''}${chgNum.toFixed(2)}%` : '';
      const priceStr = formatItemPrice(item.latest_close);

      div.innerHTML = `
        <div class="etf-row-top">
          <span class="etf-name" title="${item.name}">${item.name}</span>
          <span class="etf-price ${chgCls}">${priceStr}</span>
        </div>
        <div class="etf-row-bot">
          <span class="etf-code">${displayCode}</span>
          ${hasChg ? `<span class="etf-chg ${chgCls}">${chgStr}</span>` : '<span class="etf-chg"></span>'}
        </div>
      `;

      div.addEventListener('click', () => {
        selectSymbol(itemId);
      });
      frag.appendChild(div);
    }

    els.etfList.innerHTML = '';
    els.etfList.appendChild(frag);
  }

  async function selectSymbol(symbol, forceReload) {
    state.selectedSymbol = symbol;
    state.selectedLevelIds = null;
    state.hoverFocusIds = null;
    state.selectedLeg = null;
    if (els.ohlcHud) els.ohlcHud.classList.add('hidden');
    hideLevelPopover();

    for (const node of els.etfList.querySelectorAll('.etf-item')) {
      const isAct = node.dataset.symbol === symbol;
      node.classList.toggle('active', isAct);
      if (isAct) {
        node.scrollIntoView({ block: 'nearest' });
      }
    }

    els.chartLoading.classList.remove('hidden');
    try {
      let detail = !forceReload ? state.symbolDetailCache.get(symbol) : null;
      if (!detail) {
        const qs = forceReload ? `?t=${Date.now()}` : '';
        const resp = await fetch(`./data/symbols/${symbol}.json${qs}`, { cache: 'no-store' });
        if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
        detail = await resp.json();
        state.symbolDetailCache.set(symbol, detail);
      }
      renderTopbarSymbol(detail);
      renderChartForTimeframe(detail, state.timeframe);
      scheduleIdlePrefetch();
    } catch (err) {
      showToast(`加载 ${symbol} 失败: ${err.message}`);
    } finally {
      els.chartLoading.classList.add('hidden');
    }
  }

  function scheduleIdlePrefetch() {
    const idleFn = window.requestIdleCallback || ((cb) => setTimeout(cb, 150));
    idleFn(() => {
      let prefetched = 0;
      for (const item of state.items) {
        if (prefetched >= 2) break;
        const itemId = getItemId(item);
        if (!itemId || itemId === state.selectedSymbol || state.symbolDetailCache.has(itemId)) continue;
        prefetched++;
        fetch(`./data/symbols/${itemId}.json`, { cache: 'no-store' })
          .then((r) => (r.ok ? r.json() : null))
          .then((d) => {
            if (d && !state.symbolDetailCache.has(itemId)) {
              state.symbolDetailCache.set(itemId, d);
            }
          })
          .catch(() => {});
      }
    });
  }

  function renderTopbarSymbol(detail) {
    els.hdrName.textContent = detail.name || '--';
    els.hdrCode.textContent = detail.code || detail.symbol || detail.id || '------';

    const chg = detail.change_pct;
    const hasChg = chg !== undefined && chg !== null && Number.isFinite(Number(chg));
    const pxStr = formatItemPrice(detail.latest_close);
    els.hdrPrice.textContent = hasChg
      ? `${pxStr} ${Number(chg) >= 0 ? '+' : ''}${Number(chg).toFixed(2)}%`
      : pxStr;
    els.hdrPrice.className = `symbol-price ${hasChg ? (Number(chg) >= 0 ? 'up-text' : 'down-text') : ''}`;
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
    return out;
  }

  function buildOverlayPayload(detail, currentTf) {
    const tfs = detail && detail.timeframes ? detail.timeframes : {};
    const curData = tfs[currentTf];
    if (!curData) return null;

    const allowedTfs = [];
    if (currentTf === '1w') {
      if (state.overlays['1w']) allowedTfs.push('1w');
    } else if (currentTf === '1d') {
      if (state.overlays['1d']) allowedTfs.push('1d');
      if (state.overlays['1w']) allowedTfs.push('1w');
    } else {
      if (state.overlays['1h']) allowedTfs.push('1h');
      if (state.overlays['1d']) allowedTfs.push('1d');
      if (state.overlays['1w']) allowedTfs.push('1w');
    }

    const combinedLevels = [];
    const combinedPatterns = [];
    const combinedFibLegs = [];
    const combinedZigzags = [];

    for (const tfKey of allowedTfs) {
      const td = tfs[tfKey];
      if (!td) continue;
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

    const zigzagTfs = currentTf === '1w' ? ['1w'] : currentTf === '1d' ? ['1d', '1w'] : ['1h', '1d', '1w'];
    for (const tfKey of zigzagTfs) {
      const td = tfs[tfKey];
      if (td && Array.isArray(td.zigzag) && td.zigzag.length > 0) {
        combinedZigzags.push({ tf: tfKey, points: td.zigzag.map(normPointTimes) });
      }
    }

    const climaxData = (tfs['1d'] && tfs['1d'].climax_bars) || [];
    const weeklyVp = (tfs['1w'] && tfs['1w'].vp) || (tfs['1d'] && tfs['1d'].vp) || curData.vp || null;
    const weeklyBars = (tfs['1w'] && tfs['1w'].bars) || [];
    const dailyBars = (tfs['1d'] && tfs['1d'].bars) || [];
    const hourlyBars = (tfs['1h'] && tfs['1h'].bars) || [];

    return {
      currentTf,
      bars: curData.bars || [],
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
      climax_bars: state.overlays['1d'] || currentTf === '1d' ? climaxData : [],
    };
  }

  function applyViewportRange(bars) {
    if (!state.chart || !bars || bars.length === 0) return;
    if (state.viewportBars === 'all') {
      state.chart.timeScale().fitContent();
      return;
    }
    const count = state.viewportBars === '250' ? 250 : (state.timeframe === '1w' ? 120 : 150);
    if (bars.length > count) {
      state.chart.timeScale().setVisibleLogicalRange({
        from: bars.length - count,
        to: bars.length + 8,
      });
    } else {
      state.chart.timeScale().fitContent();
    }
  }

  function applyHigherTfToOverlays() {
    if (state.timeframe === '1w') {
      state.overlays['1w'] = true;
    } else if (state.timeframe === '1d') {
      state.overlays['1d'] = true;
      state.overlays['1w'] = state.showHigherTf;
    } else {
      state.overlays['1h'] = true;
      state.overlays['1d'] = state.showHigherTf;
      state.overlays['1w'] = state.showHigherTf;
    }
  }

  function syncOverlayButtonsState() {
    for (const btn of els.tfOverlayBar.querySelectorAll('.layer-chip')) {
      const ov = btn.dataset.overlay;
      const applicable =
        (state.timeframe === '1w' && ov === '1w') ||
        (state.timeframe === '1d' && (ov === '1w' || ov === '1d')) ||
        state.timeframe === '1h';
      btn.classList.toggle('disabled', !applicable);
      btn.classList.toggle('active', applicable && state.overlays[ov]);
    }
    if (els.higherTfBtn) {
      const hasHigher = state.timeframe !== '1w';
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
      return;
    }

    state.chart.applyOptions({
      timeScale: { timeVisible: tf === '1h', secondsVisible: false },
    });

    const bars = tfData.bars;
    if (window.PALabelRegistry && window.PALabelRegistry.prepareBarsIndex) {
      window.PALabelRegistry.prepareBarsIndex(bars);
    }
    state.currentBars = bars;

    // 切换周期/标的时（如 1h Unix 时间戳切回 1d/1w yyyy-mm-dd），先清空指标、旧图元与主图旧时间轴索引，防止 LightweightCharts 混用时间格式报错
    if (state.indicatorManager) state.indicatorManager.setBars([]);
    if (state.drawingManager) state.drawingManager.setContext(getItemId(detail), tf, []);
    updatePrimitives(null);
    state.candleSeries.setData([]);

    state.candleSeries.setData(
      bars.map((b) => ({
        time: b.time,
        open: Number(b.open),
        high: Number(b.high),
        low: Number(b.low),
        close: Number(b.close),
      }))
    );

    if (state.indicatorManager) state.indicatorManager.setBars(bars);
    if (state.drawingManager) state.drawingManager.setContext(getItemId(detail), tf, bars);

    applyViewportRange(bars);
    refreshPrimitivesOnly();
  }

  function refreshPrimitivesOnly() {
    if (state.primRafPending) return;
    state.primRafPending = true;
    window.requestAnimationFrame(() => {
      state.primRafPending = false;
      const detail = state.symbolDetailCache.get(state.selectedSymbol);
      if (!detail) return;
      const payload = buildOverlayPayload(detail, state.timeframe);
      updatePrimitives(payload);
    });
  }

  function updatePrimitives(payload) {
    const opts = {
      showZigzag: state.layers.zigzag,
      showZones: state.layers.zones,
      showGaps: state.layers.gaps,
      showClimax: state.layers.climax,
      showVp: state.layers.vp,
      showHsr: state.layers.hsr,
      showTrendlines: state.layers.trendlines,
      showPatterns: state.layers.patterns,
      showFib: state.layers.fib,
      showMaLevel: state.layers.ma_level,
      farMode: state.farMode,
      focusedIds: getActiveFocusedIds(),
      selectedLeg: state.selectedLeg,
    };

    const bars = (payload && payload.bars) || [];
    const keyLevels = (payload && payload.key_levels) || [];

    if (state.primitives.zones) state.primitives.zones.setData(keyLevels, bars, opts);
    if (state.primitives.vp) state.primitives.vp.setData(payload, opts);
    if (state.primitives.trendlinePattern) state.primitives.trendlinePattern.setData(payload, opts);
    if (state.primitives.climax) state.primitives.climax.setData(payload, opts);
  }

  function setTimeframe(tf) {
    state.timeframe = tf;
    applyHigherTfToOverlays();
    state.selectedLevelIds = null;
    state.hoverFocusIds = null;
    state.selectedLeg = null;
    if (els.ohlcHud) els.ohlcHud.classList.add('hidden');
    hideLevelPopover();
    for (const btn of els.tfSwitcher.querySelectorAll('.tf-btn')) {
      btn.classList.toggle('active', btn.dataset.tf === tf);
    }
    const detail = state.symbolDetailCache.get(state.selectedSymbol);
    if (detail) renderChartForTimeframe(detail, tf);
  }

  function closeAllDropdowns() {
    els.layersMenu.classList.add('hidden');
    els.indicatorMenu.classList.add('hidden');
  }

  function bindEvents() {
    els.sidebarToggleBtn.addEventListener('click', () => {
      const collapsed = els.workspace.classList.toggle('sidebar-collapsed');
      els.sidebarToggleBtn.textContent = collapsed ? '▶' : '◀';
    });

    els.tfSwitcher.addEventListener('click', (e) => {
      const btn = e.target.closest('.tf-btn');
      if (!btn) return;
      setTimeframe(btn.dataset.tf);
    });

    if (els.higherTfBtn) {
      els.higherTfBtn.addEventListener('click', () => {
        if (state.timeframe === '1w') return;
        state.showHigherTf = !state.showHigherTf;
        applyHigherTfToOverlays();
        syncOverlayButtonsState();
        refreshPrimitivesOnly();
      });
    }

    els.farModeBtn.addEventListener('click', () => {
      state.farMode = state.farMode === 'dim' ? 'hide' : 'dim';
      const isHide = state.farMode === 'hide';
      els.farModeBtn.textContent = isHide ? '远端: 隐藏' : '远端: 淡化';
      els.farModeBtn.classList.toggle('active-hide', isHide);
      refreshPrimitivesOnly();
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
      if (!e.target.closest('#layersDropdownWrap') && !e.target.closest('#indicatorDropdownWrap')) {
        closeAllDropdowns();
      }
    });

    els.viewportSwitcher.addEventListener('click', (e) => {
      const btn = e.target.closest('.seg-btn');
      if (!btn) return;
      state.viewportBars = btn.dataset.bars;
      for (const b of els.viewportSwitcher.querySelectorAll('.seg-btn')) {
        b.classList.toggle('active', b === btn);
      }
      applyViewportRange(state.currentBars);
    });

    els.tfOverlayBar.addEventListener('click', (e) => {
      const chip = e.target.closest('.layer-chip');
      if (!chip || chip.classList.contains('disabled')) return;
      const ov = chip.dataset.overlay;
      state.overlays[ov] = !state.overlays[ov];
      if (state.timeframe === '1d') {
        state.showHigherTf = Boolean(state.overlays['1w']);
      } else if (state.timeframe === '1h') {
        state.showHigherTf = Boolean(state.overlays['1d'] || state.overlays['1w']);
      }
      syncOverlayButtonsState();
      refreshPrimitivesOnly();
    });

    els.layersBar.addEventListener('click', (e) => {
      const chip = e.target.closest('.layer-chip');
      if (!chip) return;
      const key = chip.dataset.layer;
      state.layers[key] = !state.layers[key];
      chip.classList.toggle('active', state.layers[key]);
      refreshPrimitivesOnly();
    });

    els.indicatorMenu.addEventListener('change', (e) => {
      const cb = e.target.closest('input[data-ind]');
      if (!cb || !state.indicatorManager) return;
      state.indicatorManager.toggle(cb.dataset.ind);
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
      state.categoryFilter = pill.dataset.cat;
      for (const p of els.categoryFilters.querySelectorAll('.pill')) {
        p.classList.toggle('active', p === pill);
      }
      applyFilters();
    });

    // Keyboard shortcuts: ↑/↓/Numpad8/2 switch symbol, ←/→/Numpad4/6 switch timeframe, Ctrl+←/→/Numpad4/6 switch board, 1/2/3 switch timeframe, Esc close popups
    const TF_ORDER = ['1h', '1d', '1w'];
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
          const tfIdx = TF_ORDER.indexOf(state.timeframe);
          const curIdx = tfIdx >= 0 ? tfIdx : 1;
          const nextTf = isLeft
            ? TF_ORDER[(curIdx + 1) % TF_ORDER.length]
            : TF_ORDER[(curIdx - 1 + TF_ORDER.length) % TF_ORDER.length];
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
        setTimeframe('1w');
      } else if (!hasMod && e.key === '2') {
        setTimeframe('1d');
      } else if (!hasMod && e.key === '3') {
        setTimeframe('1h');
      }
    });

    els.refreshBtn.addEventListener('click', async () => {
      if (els.refreshBtn.disabled) return;
      els.refreshBtn.disabled = true;
      els.refreshBtn.classList.add('loading');
      els.refreshBtnText.textContent = '刷新中';

      const isStaticHost = window.location.hostname.endsWith('github.io') || window.location.protocol === 'file:';
      const staticHint = '云端静态版每日 15:30 自动更新；如需立即重跑请在 GitHub Actions 点击 Run workflow';

      try {
        if (isStaticHost) {
          state.symbolDetailCache.clear();
          await loadReport(true);
          showToast(staticHint, 4000);
          return;
        }

        const resp = await fetch('./api/refresh', { method: 'POST' });
        if (resp.status === 404 || resp.status === 405) {
          state.symbolDetailCache.clear();
          await loadReport(true);
          showToast(staticHint, 4000);
          return;
        }
        const result = await resp.json().catch(() => ({}));
        if (!resp.ok) throw new Error(result.detail || result.message || `HTTP ${resp.status}`);
        state.symbolDetailCache.clear();
        await loadReport(true);
        showToast('已更新最新行情与关键位', 3000);
      } catch (_) {
        try {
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

  renderCategoryFilters();
  bindEvents();
  initChart();
  loadReport(false);
})();
