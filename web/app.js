/**
 * app.js
 * A股ETF价格行为学关键位雷达 — 主控前端 (TradingView Lightweight Charts v5)
 * 支持：全历史K线+视口切换、大周期粗线叠加到小周期、摆动高低点连线、共振簇悬停/点击聚焦、防杂糅清晰度模式
 */
(function () {
  'use strict';

  const UP_COLOR = '#ef5350';   // A股红涨
  const DOWN_COLOR = '#26a69a'; // A股绿跌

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

  const state = {
    report: null,
    items: [],
    filteredItems: [],
    selectedSymbol: null,
    symbolDetailCache: new LRUCache(30),
    timeframe: '1d',       // 默认日线
    viewportBars: '150',   // '150' | '250' | 'all'
    viewMode: 'focus',     // 'focus' | 'all' | 'clean'
    overlays: {
      '1w': true,
      '1d': true,
      '1h': true,
    },
    layers: {
      zigzag: true,
      zones: true,
      gaps: true,
      climax: true,
      vp: true,
      hsr: true,
      trendlines: true,
      patterns: true,
      fib: true,
    },
    onlyNear: false,
    categoryFilter: 'all',
    interactionFilter: 'all',
    searchQuery: '',
    lockedFocusIds: null,  // Set<string> | null
    hoverFocusIds: null,   // Set<string> | null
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
    hoverRafPending: false,
  };

  const els = {
    reportMeta: document.getElementById('reportMeta'),
    tfSwitcher: document.getElementById('tfSwitcher'),
    viewportSwitcher: document.getElementById('viewportSwitcher'),
    tfOverlayBar: document.getElementById('tfOverlayBar'),
    layersBar: document.getElementById('layersBar'),
    viewModeSwitcher: document.getElementById('viewModeSwitcher'),
    indicatorBtn: document.getElementById('indicatorBtn'),
    indicatorMenu: document.getElementById('indicatorMenu'),
    drawingToolbar: document.getElementById('drawingToolbar'),
    scopeToggleBtn: document.getElementById('scopeToggleBtn'),
    refreshBtn: document.getElementById('refreshBtn'),
    refreshBtnText: document.getElementById('refreshBtnText'),
    searchInput: document.getElementById('searchInput'),
    listCountBadge: document.getElementById('listCountBadge'),
    categoryFilters: document.getElementById('categoryFilters'),
    interactionFilters: document.getElementById('interactionFilters'),
    etfList: document.getElementById('etfList'),
    hdrRank: document.getElementById('hdrRank'),
    hdrName: document.getElementById('hdrName'),
    hdrCode: document.getElementById('hdrCode'),
    hdrCat: document.getElementById('hdrCat'),
    hdrInterBadge: document.getElementById('hdrInterBadge'),
    hdrPrice: document.getElementById('hdrPrice'),
    hdrAtr: document.getElementById('hdrAtr'),
    hdrProx: document.getElementById('hdrProx'),
    hdrScore: document.getElementById('hdrScore'),
    crosshairBar: document.getElementById('crosshairBar'),
    chartContainer: document.getElementById('chartContainer'),
    chartLoading: document.getElementById('chartLoading'),
    sb1w: document.getElementById('sb1w'),
    sb1d: document.getElementById('sb1d'),
    sb1h: document.getElementById('sb1h'),
    sbTotal: document.getElementById('sbTotal'),
    clustersList: document.getElementById('clustersList'),
    clearFocusBtn: document.getElementById('clearFocusBtn'),
    nearLevelsCount: document.getElementById('nearLevelsCount'),
    nearLevelsList: document.getElementById('nearLevelsList'),
    aiStatusTag: document.getElementById('aiStatusTag'),
    aiNoteBody: document.getElementById('aiNoteBody'),
    toast: document.getElementById('toast'),
  };

  let toastTimer = null;
  function showToast(msg, durationMs) {
    els.toast.textContent = msg;
    els.toast.classList.remove('hidden');
    if (toastTimer) clearTimeout(toastTimer);
    toastTimer = setTimeout(() => {
      els.toast.classList.add('hidden');
    }, durationMs || 3200);
  }

  function formatBjTime(unixSec, includeDate) {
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
    if (includeDate) {
      return `${parts.year}-${parts.month}-${parts.day} ${parts.hour}:${parts.minute}`;
    }
    return `${parts.month}-${parts.day} ${parts.hour}:${parts.minute}`;
  }

  function formatChartTime(timeVal) {
    if (typeof timeVal === 'number') return formatBjTime(timeVal, true);
    if (typeof timeVal === 'string') return timeVal;
    if (timeVal && typeof timeVal === 'object' && 'year' in timeVal) {
      const m = String(timeVal.month).padStart(2, '0');
      const d = String(timeVal.day).padStart(2, '0');
      return `${timeVal.year}-${m}-${d}`;
    }
    return String(timeVal || '');
  }

  function getActiveFocusedIds() {
    return state.hoverFocusIds || state.lockedFocusIds || null;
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
        vertLines: { color: 'rgba(42, 46, 57, 0.55)' },
        horzLines: { color: 'rgba(42, 46, 57, 0.55)' },
      },
      crosshair: {
        mode: LWC.CrosshairMode.Normal,
        vertLine: { color: 'rgba(144, 164, 174, 0.45)', labelBackgroundColor: '#2962ff' },
        horzLine: { color: 'rgba(144, 164, 174, 0.45)', labelBackgroundColor: '#2962ff' },
      },
      rightPriceScale: {
        borderColor: '#2a2e39',
        scaleMargins: { top: 0.06, bottom: 0.06 },
      },
      timeScale: {
        borderColor: '#2a2e39',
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

    let crosshairRaf = false;
    chart.subscribeCrosshairMove((param) => {
      if (crosshairRaf) return;
      crosshairRaf = true;
      window.requestAnimationFrame(() => {
        crosshairRaf = false;
        if (!param || !param.time || !param.seriesData) {
          updateCrosshairLatest();
          return;
        }
        const cBar = param.seriesData.get(candleSeries);
        if (!cBar) {
          updateCrosshairLatest();
          return;
        }
        const chg = cBar.open > 0 ? ((cBar.close - cBar.open) / cBar.open) * 100 : 0;
        const cls = cBar.close >= cBar.open ? 'up-text' : 'down-text';
        const barIdx = state.currentBars && state.currentBars._timeMap ? state.currentBars._timeMap.get(param.time) : undefined;
        const volVal = barIdx !== undefined ? state.currentBars[barIdx].volume : null;
        const volText = volVal !== null && volVal !== undefined ? Number(volVal).toLocaleString('zh-CN', { maximumFractionDigits: 0 }) : '--';
        els.crosshairBar.innerHTML =
          `<span>时间: <b>${formatChartTime(param.time)}</b></span> &nbsp;|&nbsp; ` +
          `开: <span class="${cls}">${cBar.open.toFixed(3)}</span> &nbsp; ` +
          `高: <span class="${cls}">${cBar.high.toFixed(3)}</span> &nbsp; ` +
          `低: <span class="${cls}">${cBar.low.toFixed(3)}</span> &nbsp; ` +
          `收: <span class="${cls}"><b>${cBar.close.toFixed(3)}</b> (${chg >= 0 ? '+' : ''}${chg.toFixed(2)}%)</span> &nbsp;|&nbsp; ` +
          `量: <span>${volText}</span>`;
      });
    });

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
  }

  function updateCrosshairLatest() {
    const bars = state.currentBars;
    if (!bars || bars.length === 0) {
      els.crosshairBar.textContent = '移动光标查看 K 线 OHLCV 详情';
      return;
    }
    const last = bars[bars.length - 1];
    const cls = last.close >= last.open ? 'up-text' : 'down-text';
    els.crosshairBar.innerHTML =
      `<span>最新 [${state.timeframe.toUpperCase()}] <b>${formatChartTime(last.time)}</b></span> &nbsp;|&nbsp; ` +
      `开: <span class="${cls}">${Number(last.open).toFixed(3)}</span> &nbsp; ` +
      `高: <span class="${cls}">${Number(last.high).toFixed(3)}</span> &nbsp; ` +
      `低: <span class="${cls}">${Number(last.low).toFixed(3)}</span> &nbsp; ` +
      `收: <span class="${cls}"><b>${Number(last.close).toFixed(3)}</b></span> &nbsp;|&nbsp; ` +
      `量: <span>${Number(last.volume || 0).toLocaleString('zh-CN', { maximumFractionDigits: 0 })}</span>`;
  }

  async function loadReport(bustCache) {
    try {
      const qs = bustCache ? `?t=${Date.now()}` : '';
      const resp = await fetch(`./data/latest_report.json${qs}`, { cache: 'no-store' });
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      const data = await resp.json();
      state.report = data;
      const items = (data.items || []).slice().sort((a, b) => (b.total_score || 0) - (a.total_score || 0));
      state.items = items;

      const genTime = data.generated_at ? data.generated_at.replace('T', ' ').slice(0, 19) : '--';
      els.reportMeta.textContent = `最新交易日: ${data.trading_date || '--'} · 标的数: ${items.length} · 更新于: ${genTime}`;

      applyFilters();

      if (!state.selectedSymbol && state.filteredItems.length > 0) {
        await selectSymbol(state.filteredItems[0].symbol);
      } else if (state.selectedSymbol) {
        await selectSymbol(state.selectedSymbol, bustCache);
      }
    } catch (err) {
      els.reportMeta.textContent = '未检测到报告数据，请先运行跑批或点击右侧刷新';
      els.etfList.innerHTML = `<div class="empty-hint">读取 latest_report.json 失败: ${err.message}</div>`;
    }
  }

  function applyFilters() {
    const q = state.searchQuery.trim().toLowerCase();
    const cat = state.categoryFilter;
    const inter = state.interactionFilter;

    state.filteredItems = state.items.filter((item) => {
      if (cat !== 'all' && item.category !== cat) return false;
      if (inter !== 'all' && item.primary_interaction !== inter) return false;
      if (q) {
        const hay = `${item.symbol} ${item.name} ${item.sub_category || ''}`.toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });

    els.listCountBadge.textContent = `${state.filteredItems.length} / ${state.items.length}`;
    renderEtfList();
  }

  function renderEtfList() {
    if (state.filteredItems.length === 0) {
      els.etfList.innerHTML = '<div class="empty-hint">无符合筛选条件的 ETF</div>';
      return;
    }

    const frag = document.createDocumentFragment();
    for (const item of state.filteredItems) {
      const div = document.createElement('div');
      div.className = `etf-item${item.symbol === state.selectedSymbol ? ' active' : ''}`;
      div.dataset.symbol = item.symbol;

      const chg = item.change_pct;
      const hasChg = chg !== undefined && chg !== null && Number.isFinite(Number(chg));
      const chgNum = hasChg ? Number(chg) : 0;
      const chgCls = chgNum > 0 ? 'up-text' : chgNum < 0 ? 'down-text' : '';
      const chgStr = hasChg ? `${chgNum >= 0 ? '+' : ''}${chgNum.toFixed(2)}%` : '';

      const s1w = item.scores ? item.scores['1w'] || 0 : 0;
      const s1d = item.scores ? item.scores['1d'] || 0 : 0;
      const s1h = item.scores ? item.scores['1h'] || 0 : 0;
      const rankCls = item.rank <= 3 ? 'etf-rank top3' : 'etf-rank';
      const interCode = item.primary_interaction || 'none';
      const interLabel = item.primary_interaction_label || '无近价交互';

      div.innerHTML = `
        <div class="etf-row-top">
          <div class="etf-id-group">
            <span class="${rankCls}">#${item.rank}</span>
            <span class="etf-name" title="${item.name}">${item.name}</span>
            <span class="etf-code">${item.symbol}</span>
          </div>
          <div class="etf-price-group">
            <span class="etf-price ${chgCls}">${Number(item.latest_close || 0).toFixed(3)}</span>
            ${hasChg ? `<span class="etf-chg ${chgCls}">${chgStr}</span>` : ''}
          </div>
        </div>
        <div class="etf-row-bot">
          <div class="wdh-capsules">
            <span class="wdh-cap ${s1w > 0 ? 'hit' : ''}">W:${s1w}</span>
            <span class="wdh-cap ${s1d > 0 ? 'hit' : ''}">D:${s1d}</span>
            <span class="wdh-cap ${s1h > 0 ? 'hit' : ''}">H:${s1h}</span>
          </div>
          <div style="display:flex;align-items:center;gap:5px;">
            <span class="inter-badge ${interCode}">${interLabel}</span>
            <span class="score-badge">${item.total_score}分</span>
          </div>
        </div>
      `;

      div.addEventListener('click', () => {
        selectSymbol(item.symbol);
      });
      frag.appendChild(div);
    }

    els.etfList.innerHTML = '';
    els.etfList.appendChild(frag);
  }

  async function selectSymbol(symbol, forceReload) {
    state.selectedSymbol = symbol;
    state.lockedFocusIds = null;
    state.hoverFocusIds = null;
    els.clearFocusBtn.classList.add('hidden');

    for (const node of els.etfList.querySelectorAll('.etf-item')) {
      node.classList.toggle('active', node.dataset.symbol === symbol);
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
      renderSymbolDetail(detail);
      renderChartForTimeframe(detail, state.timeframe);
      scheduleIdlePrefetch();
    } catch (err) {
      showToast(`加载 ${symbol} 详情失败: ${err.message}`);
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
        if (item.symbol === state.selectedSymbol || state.symbolDetailCache.has(item.symbol)) continue;
        prefetched++;
        fetch(`./data/symbols/${item.symbol}.json`, { cache: 'no-store' })
          .then((r) => (r.ok ? r.json() : null))
          .then((d) => {
            if (d && !state.symbolDetailCache.has(item.symbol)) {
              state.symbolDetailCache.set(item.symbol, d);
            }
          })
          .catch(() => {});
      }
    });
  }

  function setLockedFocus(idArray) {
    if (!idArray || idArray.length === 0) {
      state.lockedFocusIds = null;
      els.clearFocusBtn.classList.add('hidden');
    } else {
      state.lockedFocusIds = new Set(idArray);
      els.clearFocusBtn.classList.remove('hidden');
    }
    refreshPrimitivesOnly();
  }

  function renderSymbolDetail(detail) {
    els.hdrRank.textContent = `#${detail.rank || '-'}`;
    els.hdrName.textContent = detail.name || '--';
    els.hdrCode.textContent = `${detail.symbol}.${(detail.exchange || '').toUpperCase()}`;
    els.hdrCat.textContent = `${detail.category || ''}${detail.sub_category ? ' · ' + detail.sub_category : ''}`;

    const interCode = detail.primary_interaction || 'none';
    els.hdrInterBadge.className = `inter-badge ${interCode}`;
    els.hdrInterBadge.textContent = detail.primary_interaction_label || '无近价交互';

    const chg = detail.change_pct;
    const hasChg = chg !== undefined && chg !== null && Number.isFinite(Number(chg));
    els.hdrPrice.textContent = hasChg
      ? `${Number(detail.latest_close || 0).toFixed(3)} (${Number(chg) >= 0 ? '+' : ''}${Number(chg).toFixed(2)}%)`
      : `${Number(detail.latest_close || 0).toFixed(3)}`;
    els.hdrPrice.className = `metric-v ${hasChg ? (Number(chg) >= 0 ? 'up-text' : 'down-text') : ''}`;

    els.hdrAtr.textContent = Number(detail.atr_1d || 0).toFixed(4);
    els.hdrProx.textContent = Number(detail.proximity_threshold || 0).toFixed(4);
    els.hdrScore.textContent = `${detail.total_score || 0} 分`;

    const scores = detail.scores || {};
    els.sb1w.textContent = scores['1w'] || 0;
    els.sb1d.textContent = scores['1d'] || 0;
    els.sb1h.textContent = scores['1h'] || 0;
    els.sbTotal.textContent = detail.total_score || 0;

    // Confluence Clusters
    const clusters = detail.confluence_clusters || [];
    if (clusters.length === 0) {
      els.clustersList.innerHTML = '<div class="empty-hint">暂无价格共振簇</div>';
    } else {
      const frag = document.createDocumentFragment();
      for (const cl of clusters) {
        const row = document.createElement('div');
        row.className = 'level-row';
        const ids = cl.level_ids || [];
        const rangeTxt = cl.price_low === cl.price_high
          ? `${Number(cl.price_mid).toFixed(3)}`
          : `${Number(cl.price_low).toFixed(3)}-${Number(cl.price_high).toFixed(3)}`;
        const interList = (cl.interactions || []).join(' / ') || '共振区';
        row.innerHTML = `
          <div class="level-row-top">
            <span class="level-label">共振区 ${rangeTxt}</span>
            <span class="cluster-weight">权重 ${cl.total_weight} · ${ids.length}位</span>
          </div>
          <div class="level-row-bot">
            <span>${interList}</span>
            <span>均价 ${Number(cl.price_mid).toFixed(3)}</span>
          </div>
        `;
        row.addEventListener('mouseenter', () => {
          state.hoverFocusIds = new Set(ids);
          refreshPrimitivesOnly();
        });
        row.addEventListener('mouseleave', () => {
          state.hoverFocusIds = null;
          refreshPrimitivesOnly();
        });
        row.addEventListener('click', () => {
          const same = state.lockedFocusIds && ids.every((id) => state.lockedFocusIds.has(id));
          setLockedFocus(same ? null : ids);
        });
        frag.appendChild(row);
      }
      els.clustersList.innerHTML = '';
      els.clustersList.appendChild(frag);
    }

    // Near levels list
    const nearLevels = detail.near_levels || [];
    els.nearLevelsCount.textContent = `${nearLevels.length} 项`;
    if (nearLevels.length === 0) {
      els.nearLevelsList.innerHTML = '<div class="empty-hint">暂无近价命中关键位</div>';
    } else {
      const frag = document.createDocumentFragment();
      for (const lv of nearLevels) {
        const row = document.createElement('div');
        row.className = 'level-row';
        const priceTxt = lv.kind === 'band'
          ? `${Number(lv.price_low).toFixed(3)}-${Number(lv.price_high).toFixed(3)}`
          : `${Number(lv.price_ref).toFixed(3)}`;
        const cleanLbl = window.PALabelRegistry ? window.PALabelRegistry.normalizePatternLabel(lv.label) : lv.label;
        row.innerHTML = `
          <div class="level-row-top">
            <div class="level-title-wrap">
              <span class="tf-pill tf-${lv.timeframe}">${lv.timeframe}</span>
              <span class="level-label" title="${cleanLbl}">${cleanLbl}</span>
            </div>
            <span class="inter-badge ${lv.interaction || 'none'}">${lv.interaction_label || ''}</span>
          </div>
          <div class="level-row-bot">
            <span>价位: ${priceTxt}</span>
            <span>距 ${(Number(lv.distance_pct || 0) * 100).toFixed(2)}% / ${Number(lv.distance_atr || 0).toFixed(2)}ATR</span>
          </div>
        `;
        row.addEventListener('mouseenter', () => {
          state.hoverFocusIds = new Set([lv.id]);
          refreshPrimitivesOnly();
        });
        row.addEventListener('mouseleave', () => {
          state.hoverFocusIds = null;
          refreshPrimitivesOnly();
        });
        row.addEventListener('click', () => {
          const same = state.lockedFocusIds && state.lockedFocusIds.has(lv.id) && state.lockedFocusIds.size === 1;
          setLockedFocus(same ? null : [lv.id]);
        });
        frag.appendChild(row);
      }
      els.nearLevelsList.innerHTML = '';
      els.nearLevelsList.appendChild(frag);
    }

    // AI note
    if (detail.ai_note) {
      els.aiStatusTag.textContent = '已复核';
      els.aiNoteBody.textContent = detail.ai_note;
      els.aiNoteBody.classList.add('has-note');
    } else {
      els.aiStatusTag.textContent = state.report && state.report.ai_review_enabled ? '未命中Top25' : '未开启';
      els.aiNoteBody.textContent = '未开启 AI 复核或当前标的未触发复核。';
      els.aiNoteBody.classList.remove('has-note');
    }
  }

  /**
   * Build multi-timeframe overlay payload:
   * - 1w view: 1w structures (bold 3.0px)
   * - 1d view: 1d structures (1.5px) + 1w structures (bold 3.0px)
   * - 1h view: 1h structures (1.2px) + 1d structures (2.0px) + 1w structures (bold 3.0px)
   */
  function buildOverlayPayload(detail, currentTf) {
    const tfs = detail && detail.timeframes ? detail.timeframes : {};
    const curData = tfs[currentTf];
    if (!curData) return null;

    const allowedTfs = [];
    if (currentTf === '1w') {
      if (state.overlays['1w']) allowedTfs.push({ tf: '1w', width: 3.0 });
    } else if (currentTf === '1d') {
      if (state.overlays['1d']) allowedTfs.push({ tf: '1d', width: 1.5 });
      if (state.overlays['1w']) allowedTfs.push({ tf: '1w', width: 3.0 });
    } else {
      if (state.overlays['1h']) allowedTfs.push({ tf: '1h', width: 1.2 });
      if (state.overlays['1d']) allowedTfs.push({ tf: '1d', width: 2.0 });
      if (state.overlays['1w']) allowedTfs.push({ tf: '1w', width: 3.0 });
    }

    const combinedLevels = [];
    const combinedPatterns = [];
    const combinedFibLegs = [];

    for (const item of allowedTfs) {
      const td = tfs[item.tf];
      if (!td) continue;
      for (const lv of td.key_levels || []) {
        // In clean skeleton mode, keep only 1w bold levels and 1d climax days
        if (state.viewMode === 'clean' && item.tf !== '1w' && lv.type !== 'climax_day') {
          continue;
        }
        combinedLevels.push(Object.assign({}, lv, { _strokeWidth: item.width }));
      }
      if (state.viewMode !== 'clean') {
        for (const p of td.patterns || []) {
          combinedPatterns.push(Object.assign({}, p, { timeframe: item.tf }));
        }
        if (td.fib_leg) {
          combinedFibLegs.push(Object.assign({}, td.fib_leg, { timeframe: item.tf }));
        }
      }
    }

    const climaxData = (tfs['1d'] && tfs['1d'].climax_bars) || [];

    return {
      currentTf,
      bars: curData.bars || [],
      zigzag: curData.zigzag || [],
      calc_window_start_time: curData.calc_window_start_time || null,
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
  }

  function renderChartForTimeframe(detail, tf) {
    initChart();
    syncOverlayButtonsState();
    if (!state.chart || !detail || !detail.timeframes) return;
    const tfData = detail.timeframes[tf];
    if (!tfData || !Array.isArray(tfData.bars) || tfData.bars.length === 0) {
      state.candleSeries.setData([]);
      if (state.indicatorManager) state.indicatorManager.setBars([]);
      if (state.drawingManager) state.drawingManager.setContext(detail.symbol, tf, []);
      state.currentBars = [];
      updatePrimitives(null);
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
    if (state.drawingManager) state.drawingManager.setContext(detail.symbol, tf, bars);

    applyViewportRange(bars);
    refreshPrimitivesOnly();
    updateCrosshairLatest();
  }

  function refreshPrimitivesOnly() {
    if (state.hoverRafPending) return;
    state.hoverRafPending = true;
    window.requestAnimationFrame(() => {
      state.hoverRafPending = false;
      const detail = state.symbolDetailCache.get(state.selectedSymbol);
      if (!detail) return;
      const payload = buildOverlayPayload(detail, state.timeframe);
      updatePrimitives(payload);
    });
  }

  function updatePrimitives(payload) {
    const isClean = state.viewMode === 'clean';
    const opts = {
      showZigzag: state.layers.zigzag,
      showZones: !isClean && state.layers.zones,
      showGaps: !isClean && state.layers.gaps,
      showClimax: state.layers.climax,
      showVp: !isClean && state.layers.vp,
      showHsr: state.layers.hsr,
      showTrendlines: !isClean && state.layers.trendlines,
      showPatterns: !isClean && state.layers.patterns,
      showFib: !isClean && state.layers.fib,
      onlyNear: state.onlyNear,
      viewMode: state.viewMode,
      focusedIds: getActiveFocusedIds(),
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
    for (const btn of els.tfSwitcher.querySelectorAll('.tf-btn')) {
      btn.classList.toggle('active', btn.dataset.tf === tf);
    }
    const detail = state.symbolDetailCache.get(state.selectedSymbol);
    if (detail) renderChartForTimeframe(detail, tf);
  }

  function bindEvents() {
    els.tfSwitcher.addEventListener('click', (e) => {
      const btn = e.target.closest('.tf-btn');
      if (!btn) return;
      setTimeframe(btn.dataset.tf);
    });

    els.viewportSwitcher.addEventListener('click', (e) => {
      const btn = e.target.closest('.tf-btn');
      if (!btn) return;
      state.viewportBars = btn.dataset.bars;
      for (const b of els.viewportSwitcher.querySelectorAll('.tf-btn')) {
        b.classList.toggle('active', b === btn);
      }
      applyViewportRange(state.currentBars);
    });

    els.tfOverlayBar.addEventListener('click', (e) => {
      const chip = e.target.closest('.layer-chip');
      if (!chip || chip.classList.contains('disabled')) return;
      const ov = chip.dataset.overlay;
      state.overlays[ov] = !state.overlays[ov];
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

    els.viewModeSwitcher.addEventListener('click', (e) => {
      const btn = e.target.closest('.tf-btn');
      if (!btn) return;
      state.viewMode = btn.dataset.mode;
      for (const b of els.viewModeSwitcher.querySelectorAll('.tf-btn')) {
        b.classList.toggle('active', b === btn);
      }
      refreshPrimitivesOnly();
    });

    els.scopeToggleBtn.addEventListener('click', () => {
      state.onlyNear = !state.onlyNear;
      els.scopeToggleBtn.classList.toggle('only-near', state.onlyNear);
      els.scopeToggleBtn.textContent = state.onlyNear ? '仅看近价关键位' : '显示全部结构';
      refreshPrimitivesOnly();
    });

    els.clearFocusBtn.addEventListener('click', () => {
      setLockedFocus(null);
    });

    // Indicator (fx) dropdown menu
    els.indicatorBtn.addEventListener('click', (e) => {
      e.stopPropagation();
      els.indicatorMenu.classList.toggle('hidden');
    });
    document.addEventListener('click', (e) => {
      if (!els.indicatorMenu.classList.contains('hidden') && !e.target.closest('#indicatorDropdownWrap')) {
        els.indicatorMenu.classList.add('hidden');
      }
    });
    els.indicatorMenu.addEventListener('change', (e) => {
      const cb = e.target.closest('input[data-ind]');
      if (!cb || !state.indicatorManager) return;
      state.indicatorManager.toggle(cb.dataset.ind);
    });

    // Drawing toolbar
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

    els.interactionFilters.addEventListener('click', (e) => {
      const pill = e.target.closest('.pill');
      if (!pill) return;
      state.interactionFilter = pill.dataset.inter;
      for (const p of els.interactionFilters.querySelectorAll('.pill')) {
        p.classList.toggle('active', p === pill);
      }
      applyFilters();
    });

    els.refreshBtn.addEventListener('click', async () => {
      if (els.refreshBtn.disabled) return;
      els.refreshBtn.disabled = true;
      els.refreshBtn.classList.add('loading');
      els.refreshBtnText.textContent = '刷新中...';

      const isStaticHost = window.location.hostname.endsWith('github.io') || window.location.protocol === 'file:';
      const staticHint = '云端静态版每日 15:30 自动更新；如需立即重跑请在 GitHub Actions 点击 Run workflow';

      try {
        if (isStaticHost) {
          state.symbolDetailCache.clear();
          await loadReport(true);
          els.reportMeta.textContent = staticHint;
          showToast(staticHint, 4500);
          return;
        }

        showToast('已触发全量行情抓取与三周期关键位重算，请稍候...');
        const resp = await fetch('./api/refresh', { method: 'POST' });
        if (resp.status === 404 || resp.status === 405) {
          state.symbolDetailCache.clear();
          await loadReport(true);
          els.reportMeta.textContent = staticHint;
          showToast(staticHint, 4500);
          return;
        }
        const result = await resp.json().catch(() => ({}));
        if (!resp.ok) throw new Error(result.detail || result.message || `HTTP ${resp.status}`);
        state.symbolDetailCache.clear();
        await loadReport(true);
        showToast('最新行情与 120 只 ETF 关键位已更新！', 4000);
      } catch (err) {
        // Network error or static server without /api/refresh: gracefully reload latest static JSON
        try {
          state.symbolDetailCache.clear();
          await loadReport(true);
          els.reportMeta.textContent = staticHint;
          showToast(staticHint, 4500);
        } catch (_) {
          els.reportMeta.textContent = staticHint;
          showToast(staticHint, 4500);
        }
      } finally {
        els.refreshBtn.disabled = false;
        els.refreshBtn.classList.remove('loading');
        els.refreshBtnText.textContent = '立即刷新';
      }
    });
  }

  bindEvents();
  initChart();
  loadReport(false);
})();
