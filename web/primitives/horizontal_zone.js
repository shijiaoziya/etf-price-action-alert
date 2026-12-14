/**
 * horizontal_zone.js
 * Lightweight Charts v5 Canvas Primitive + Shared Cross-Primitive Registries:
 * 1) Consolidation Zones & Significant Gaps (pure geometry, zero permanent text)
 * 2) PALabelRegistry: cross-timeframe ts projection, label normalization, alpha control
 * 3) PAHitRegistry: per-frame screen-space geometry hit-testing for hover & click
 */
(function (global) {
  'use strict';

  const PATTERN_TITLE_MAP = {
    double_top: 'M顶',
    m_top: 'M顶',
    triple_top: '三重顶',
    double_bottom: 'W底',
    w_bottom: 'W底',
    triple_bottom: '三重底',
    head_and_shoulders_top: '头肩顶',
    head_shoulders_top: '头肩顶',
    head_and_shoulders_bottom: '头肩底',
    head_shoulders_bottom: '头肩底',
    ascending_channel: '上升通道（看涨延续）',
    descending_channel: '下降通道（看跌延续）',
    rising_wedge: '上升楔形（看跌）',
    falling_wedge: '下降楔形（看涨）',
    ascending_triangle: '上升三角（看涨）',
    descending_triangle: '下降三角（看跌）',
    symmetrical_triangle: '对称三角',
    rounding_top: '圆弧顶（看跌）',
    rounding_bottom: '圆弧底（看涨）',
  };

  function normalizePatternLabel(text) {
    if (!text) return '';
    let out = String(text);
    for (const [k, v] of Object.entries(PATTERN_TITLE_MAP)) {
      if (out.includes(k)) {
        out = out.split(k).join(v);
      }
    }
    return out;
  }

  function parseTimeToTs(timeVal) {
    if (typeof timeVal === 'number' && Number.isFinite(timeVal)) {
      return timeVal;
    }
    if (typeof timeVal === 'string') {
      const m = /^(\d{4})-(\d{2})-(\d{2})/.exec(timeVal);
      if (m) {
        return Math.floor(Date.UTC(Number(m[1]), Number(m[2]) - 1, Number(m[3]), 0, 0, 0) / 1000) - 8 * 3600;
      }
    }
    if (timeVal && typeof timeVal === 'object' && 'year' in timeVal) {
      return Math.floor(Date.UTC(timeVal.year, timeVal.month - 1, timeVal.day, 0, 0, 0) / 1000) - 8 * 3600;
    }
    return null;
  }

  function getBarTs(bar) {
    if (!bar) return null;
    if (typeof bar.ts === 'number' && Number.isFinite(bar.ts)) return bar.ts;
    return parseTimeToTs(bar.time);
  }

  function findNearestBarIndex(bars, targetTs) {
    if (!bars || bars.length === 0 || targetTs === null) return -1;
    const cachedTs = bars._tsIndex;
    let lo = 0;
    let hi = bars.length - 1;
    while (lo < hi) {
      const mid = (lo + hi) >> 1;
      const mts = cachedTs ? cachedTs[mid] : getBarTs(bars[mid]);
      if (mts < targetTs) lo = mid + 1;
      else hi = mid;
    }
    if (lo > 0) {
      const prevTs = cachedTs ? cachedTs[lo - 1] : getBarTs(bars[lo - 1]);
      const currTs = cachedTs ? cachedTs[lo] : getBarTs(bars[lo]);
      if (Math.abs(prevTs - targetTs) <= Math.abs(currTs - targetTs)) return lo - 1;
    }
    return lo;
  }

  function distToSegment(px, py, x1, y1, x2, y2) {
    const dx = x2 - x1;
    const dy = y2 - y1;
    const lenSq = dx * dx + dy * dy;
    if (lenSq === 0) return Math.hypot(px - x1, py - y1);
    let t = ((px - x1) * dx + (py - y1) * dy) / lenSq;
    t = Math.max(0, Math.min(1, t));
    return Math.hypot(px - (x1 + t * dx), py - (y1 + t * dy));
  }

  function distToRectBoundary(px, py, x1, y1, x2, y2) {
    const left = Math.min(x1, x2);
    const right = Math.max(x1, x2);
    const top = Math.min(y1, y2);
    const bottom = Math.max(y1, y2);
    return Math.min(
      distToSegment(px, py, left, top, right, top),
      distToSegment(px, py, left, bottom, right, bottom),
      distToSegment(px, py, left, top, left, bottom),
      distToSegment(px, py, right, top, right, bottom)
    );
  }

  const PAHitRegistry = {
    _sources: new Map(),

    setEntries(sourceKey, entries) {
      this._sources.set(sourceKey, entries || []);
    },

    clearAll() {
      this._sources.clear();
    },

    _entryDistance(entry, px, py) {
      if (entry.kind === 'hline') {
        const x1 = entry.x1 !== undefined ? entry.x1 : -1e6;
        const x2 = entry.x2 !== undefined ? entry.x2 : 1e6;
        return distToSegment(px, py, x1, entry.y, x2, entry.y);
      }
      if (entry.kind === 'segment') {
        return distToSegment(px, py, entry.x1, entry.y1, entry.x2, entry.y2);
      }
      if (entry.kind === 'polyline' && Array.isArray(entry.pts) && entry.pts.length >= 2) {
        let minD = Infinity;
        for (let i = 1; i < entry.pts.length; i++) {
          const d = distToSegment(px, py, entry.pts[i - 1].x, entry.pts[i - 1].y, entry.pts[i].x, entry.pts[i].y);
          if (d < minD) minD = d;
        }
        return minD;
      }
      if (entry.kind === 'rect') {
        return distToRectBoundary(px, py, entry.x1, entry.y1, entry.x2, entry.y2);
      }
      if (entry.kind === 'filled_rect') {
        const left = Math.min(entry.x1, entry.x2);
        const right = Math.max(entry.x1, entry.x2);
        const top = Math.min(entry.y1, entry.y2);
        const bottom = Math.max(entry.y1, entry.y2);
        if (px >= left && px <= right && py >= top && py <= bottom) return 0;
        return distToRectBoundary(px, py, left, top, right, bottom);
      }
      return Infinity;
    },

    /**
     * Hit-test all registered primitives at logical CSS coordinates (px, py).
     * Returns deduplicated hits within `tolerance` (default 8px), sorted by distance asc.
     */
    hitTest(px, py, tolerance) {
      const tol = tolerance !== undefined ? tolerance : 8;
      const byId = new Map();

      for (const entries of this._sources.values()) {
        for (const entry of entries) {
          if (!entry || !entry.level || !entry.level.id) continue;
          const dist = this._entryDistance(entry, px, py);
          if (dist <= tol) {
            const id = entry.level.id;
            const prev = byId.get(id);
            if (!prev || dist < prev.dist) {
              byId.set(id, { dist, level: entry.level });
            }
          }
        }
      }

      const hits = Array.from(byId.values());
      hits.sort((a, b) => a.dist - b.dist);
      return hits;
    },

    /**
     * Hit-test for click popup: returns closest hit plus any overlapping lines within `overlapGap` (7px).
     */
    hitTestCluster(px, py, tolerance, overlapGap) {
      const tol = tolerance !== undefined ? tolerance : 8;
      const gap = overlapGap !== undefined ? overlapGap : 7;
      const all = this.hitTest(px, py, tol + gap);
      if (all.length === 0 || all[0].dist > tol) return [];
      const minD = all[0].dist;
      return all.filter((h) => h.dist <= Math.max(tol, minD + gap));
    },
  };

  global.PAHitRegistry = PAHitRegistry;

  const PALabelRegistry = {
    PATTERN_TITLE_MAP,
    normalizePatternLabel,
    parseTimeToTs,
    getBarTs,
    findNearestBarIndex,

    prepareBarsIndex(bars) {
      if (!bars || bars.length === 0) return;
      if (bars._tsIndex && bars._tsIndex.length === bars.length) return;
      const tsIndex = new Float64Array(bars.length);
      const timeMap = new Map();
      for (let i = 0; i < bars.length; i++) {
        const b = bars[i];
        const ts = getBarTs(b);
        tsIndex[i] = ts !== null ? ts : 0;
        timeMap.set(b.time, i);
      }
      bars._tsIndex = tsIndex;
      bars._timeMap = timeMap;
    },

    resolveDailyPointToIntradayBar(bars, tsOrTime, kind, price) {
      if (!bars || bars.length === 0 || typeof bars[0].time !== 'number') return null;
      if (tsOrTime === undefined || tsOrTime === null) return null;

      let dayTs = null;
      if (typeof tsOrTime === 'string') {
        dayTs = parseTimeToTs(tsOrTime);
      } else if (typeof tsOrTime === 'number' && Number.isFinite(tsOrTime)) {
        dayTs = Math.floor((tsOrTime + 8 * 3600) / 86400) * 86400 - 8 * 3600;
      } else {
        dayTs = parseTimeToTs(tsOrTime);
      }
      if (dayTs === null || !Number.isFinite(dayTs)) return null;

      this.prepareBarsIndex(bars);
      const tsArr = bars._tsIndex;
      const dayEnd = dayTs + 86400;

      let lo = 0;
      let hi = tsArr.length;
      while (lo < hi) {
        const mid = (lo + hi) >> 1;
        if (tsArr[mid] < dayTs) lo = mid + 1;
        else hi = mid;
      }
      const startIdx = lo;

      hi = tsArr.length;
      while (lo < hi) {
        const mid = (lo + hi) >> 1;
        if (tsArr[mid] < dayEnd) lo = mid + 1;
        else hi = mid;
      }
      const endIdx = lo;
      if (startIdx >= endIdx) return null;

      const kStr = typeof kind === 'string' ? kind.trim() : '';
      const normKind =
        kStr === 'high' || kStr === 'H' ? 'high' : kStr === 'low' || kStr === 'L' ? 'low' : null;
      const hasPrice = Number.isFinite(price);

      let bestIdx = startIdx;
      if (normKind === 'high') {
        if (hasPrice) {
          let bestDiff = Infinity;
          let bestHigh = -Infinity;
          for (let i = startIdx; i < endIdx; i++) {
            const h = Number(bars[i].high);
            const diff = Math.abs(h - price);
            if (diff < bestDiff || (diff === bestDiff && h > bestHigh)) {
              bestDiff = diff;
              bestHigh = h;
              bestIdx = i;
            }
          }
        } else {
          let bestHigh = -Infinity;
          for (let i = startIdx; i < endIdx; i++) {
            const h = Number(bars[i].high);
            if (h > bestHigh) {
              bestHigh = h;
              bestIdx = i;
            }
          }
        }
      } else if (normKind === 'low') {
        if (hasPrice) {
          let bestDiff = Infinity;
          let bestLow = Infinity;
          for (let i = startIdx; i < endIdx; i++) {
            const l = Number(bars[i].low);
            const diff = Math.abs(l - price);
            if (diff < bestDiff || (diff === bestDiff && l < bestLow)) {
              bestDiff = diff;
              bestLow = l;
              bestIdx = i;
            }
          }
        } else {
          let bestLow = Infinity;
          for (let i = startIdx; i < endIdx; i++) {
            const l = Number(bars[i].low);
            if (l < bestLow) {
              bestLow = l;
              bestIdx = i;
            }
          }
        }
      } else if (hasPrice) {
        let bestDist = Infinity;
        for (let i = startIdx; i < endIdx; i++) {
          const l = Number(bars[i].low);
          const h = Number(bars[i].high);
          const dist = price < l ? l - price : price > h ? price - h : 0;
          if (dist < bestDist) {
            bestDist = dist;
            bestIdx = i;
          }
        }
      } else {
        bestIdx = (startIdx + endIdx - 1) >> 1;
      }

      return { index: bestIdx, bar: bars[bestIdx], ts: getBarTs(bars[bestIdx]) };
    },

    indexToX(timeScale, idx, bars) {
      if (!timeScale || !bars || idx < 0 || idx >= bars.length) return null;
      const x = timeScale.timeToCoordinate(bars[idx].time);
      if (x !== null && Number.isFinite(x)) return x;
      const lx = timeScale.logicalToCoordinate ? timeScale.logicalToCoordinate(idx) : null;
      if (lx !== null && Number.isFinite(lx)) return lx;
      return null;
    },

    resolveTimeToX(timeScale, tsOrTime, bars, chartWidth) {
      if (tsOrTime === undefined || tsOrTime === null) return null;
      const isIntraday = Boolean(bars && bars.length > 0 && typeof bars[0].time === 'number');
      if (typeof tsOrTime === 'string') {
        if (bars && bars._timeMap && bars._timeMap.has(tsOrTime)) {
          const idxExact = bars._timeMap.get(tsOrTime);
          const xExact = this.indexToX(timeScale, idxExact, bars);
          if (xExact !== null) return xExact;
        }
        if (!isIntraday) {
          const directStr = timeScale.timeToCoordinate(tsOrTime);
          if (directStr !== null && Number.isFinite(directStr)) return directStr;
        }
      } else if (typeof tsOrTime === 'number') {
        const direct = timeScale.timeToCoordinate(tsOrTime);
        if (direct !== null && Number.isFinite(direct)) return direct;
      } else {
        const direct = timeScale.timeToCoordinate(tsOrTime);
        if (direct !== null && Number.isFinite(direct)) return direct;
      }

      if (!bars || bars.length === 0) return null;
      const targetTs = typeof tsOrTime === 'number' ? tsOrTime : parseTimeToTs(tsOrTime);
      if (targetTs === null) return null;

      const firstTs = getBarTs(bars[0]);
      const lastTs = getBarTs(bars[bars.length - 1]);

      if (firstTs !== null && targetTs < firstTs) {
        if (timeScale.logicalToCoordinate) {
          const spanSec = Math.max(3600, (lastTs !== null ? lastTs : firstTs) - firstTs);
          const avgSecPerBar = spanSec / Math.max(1, bars.length - 1);
          const extIdx = Math.max((targetTs - firstTs) / avgSecPerBar, -bars.length * 10);
          const extX = timeScale.logicalToCoordinate(extIdx);
          if (extX !== null && Number.isFinite(extX)) return extX;
        }
        return this.indexToX(timeScale, 0, bars);
      }
      if (firstTs !== null && targetTs === firstTs) {
        return this.indexToX(timeScale, 0, bars);
      }
      if (lastTs !== null && targetTs >= lastTs) {
        return this.indexToX(timeScale, bars.length - 1, bars);
      }

      const idx = findNearestBarIndex(bars, targetTs);
      if (idx < 0) return null;
      return this.indexToX(timeScale, idx, bars);
    },

    tfLineWidth(tf) {
      if (tf === '1M') return 1.75;
      if (tf === '1w') return 1.45;
      if (tf === '1d') return 0.95;
      return 0.75;
    },

    computeAlpha(itemId, isNear, focusedSet, catalogDimAll) {
      if (focusedSet && focusedSet.has(itemId)) {
        return 1.0;
      }
      if (catalogDimAll) {
        return 0.08;
      }
      return isNear ? 1.0 : 0.20;
    },
  };

  global.PALabelRegistry = PALabelRegistry;

  class HorizontalZoneRenderer {
    constructor(source) {
      this._source = source;
    }

    draw(target) {
      const data = this._source._renderData;
      if (!data || !data.items || data.items.length === 0) {
        PAHitRegistry.setEntries('zones', []);
        return;
      }

      target.useBitmapCoordinateSpace((scope) => {
        const ctx = scope.context;
        const hRatio = scope.horizontalPixelRatio;
        const vRatio = scope.verticalPixelRatio;
        const width = scope.bitmapSize.width;
        const logicalW = width / hRatio;

        const hitEntries = [];
        ctx.save();

        for (const item of data.items) {
          const yTopLog = Math.min(item.yHigh, item.yLow);
          const yBotLog = Math.max(item.yHigh, item.yLow);
          const x1Log = Math.max(0, Math.min(logicalW, item.x1));
          const x2Log = Math.max(x1Log + 4, Math.min(logicalW, item.x2));

          const yTop = yTopLog * vRatio;
          const yBot = yBotLog * vRatio;
          const boxH = Math.max(2 * vRatio, yBot - yTop);
          const x1 = x1Log * hRatio;
          const x2 = x2Log * hRatio;
          const boxW = x2 - x1;
          if (boxW <= 1) continue;

          if (item.level) {
            hitEntries.push({
              kind: 'rect',
              x1: x1Log,
              y1: yTopLog,
              x2: x2Log,
              y2: yBotLog,
              level: item.level,
            });
          }

          ctx.save();
          const isGap = item.type === 'gap';
          let fillRgb, strokeStyle;

          if (isGap) {
            if (item.direction === 'down') {
              fillRgb = '251, 191, 36';
              strokeStyle = 'rgba(251, 191, 36, 0.85)';
            } else {
              fillRgb = '56, 189, 248';
              strokeStyle = 'rgba(56, 189, 248, 0.82)';
            }
          } else {
            fillRgb = item.tf === '1M' ? '216, 180, 254' : item.tf === '1w' ? '196, 181, 253' : '167, 139, 250';
            strokeStyle =
              item.tf === '1M'
                ? 'rgba(216, 180, 254, 0.88)'
                : item.tf === '1w'
                  ? 'rgba(196, 181, 253, 0.85)'
                  : 'rgba(167, 139, 250, 0.72)';
          }

          const fillAlpha = item.isFocused ? 0.16 : item.catalogDimAll ? 0.01 : (item.isNear ? 0.06 : 0.02);
          ctx.fillStyle = `rgba(${fillRgb}, ${fillAlpha})`;
          ctx.fillRect(x1, yTop, boxW, boxH);

          ctx.globalAlpha = item.alpha;
          const borderW = item.isFocused ? Math.max(1.8, item.lineWidth + 0.7) : item.lineWidth;
          ctx.strokeStyle = strokeStyle;
          ctx.lineWidth = borderW * vRatio;
          ctx.setLineDash([]);
          ctx.beginPath();
          ctx.moveTo(x1, yTop);
          ctx.lineTo(x2, yTop);
          ctx.moveTo(x1, yBot);
          ctx.lineTo(x2, yBot);
          ctx.stroke();
          ctx.setLineDash([]);

          ctx.fillStyle = strokeStyle;
          ctx.fillRect(x1, yTop, (item.tf === '1M' ? 2.6 : item.tf === '1w' ? 2.2 : 1.4) * hRatio, boxH);

          ctx.restore();
        }

        ctx.restore();
        PAHitRegistry.setEntries('zones', hitEntries);
      });
    }
  }

  class HorizontalZonePaneView {
    constructor(source) {
      this._source = source;
      this._renderer = new HorizontalZoneRenderer(source);
    }

    zOrder() {
      return 'bottom';
    }

    renderer() {
      return this._renderer;
    }
  }

  class HorizontalZonePrimitive {
    constructor() {
      this._chart = null;
      this._series = null;
      this._requestUpdate = null;
      this._paneView = new HorizontalZonePaneView(this);
      this._zones = [];
      this._bars = [];
      this._opts = {
        showZones: true,
        showGaps: true,
        farMode: 'dim',
        focusedIds: null,
        catalogDimAll: false,
      };
      this._renderData = { items: [] };
    }

    attached(param) {
      this._chart = param.chart;
      this._series = param.series;
      this._requestUpdate = param.requestUpdate;
    }

    detached() {
      this._chart = null;
      this._series = null;
      this._requestUpdate = null;
    }

    setData(keyLevels, bars, options) {
      this._zones = (keyLevels || []).filter(
        (lv) => lv.kind === 'band' && (lv.type === 'consolidation_zone' || lv.type === 'gap')
      );
      this._bars = bars || [];
      if (options) {
        this._opts = Object.assign({}, this._opts, options);
      }
      if (this._requestUpdate) this._requestUpdate();
    }

    setOptions(options) {
      if (options) {
        this._opts = Object.assign({}, this._opts, options);
      }
      if (this._requestUpdate) this._requestUpdate();
    }

    updateAllViews() {
      if (!this._chart || !this._series) {
        this._renderData = { items: [] };
        PAHitRegistry.setEntries('zones', []);
        return;
      }
      const timeScale = this._chart.timeScale();
      const chartWidth = timeScale.width ? timeScale.width() : 900;
      const reg = global.PALabelRegistry;
      const items = [];
      const hideFar = this._opts.farMode === 'hide';
      const catalogDimAll = Boolean(this._opts.catalogDimAll);

      for (const z of this._zones) {
        if (z.type === 'consolidation_zone' && !this._opts.showZones) continue;
        if (z.type === 'gap' && !this._opts.showGaps) continue;
        const isFocused = Boolean(this._opts.focusedIds && this._opts.focusedIds.has(z.id));
        if (hideFar && !z.is_near_latest && !isFocused) continue;

        const yLow = this._series.priceToCoordinate(z.price_low);
        const yHigh = this._series.priceToCoordinate(z.price_high);
        if (yLow === null || yHigh === null) continue;

        let x1 = reg.resolveTimeToX(timeScale, z.start_ts || z.start_time, this._bars, chartWidth);
        let x2 = reg.resolveTimeToX(timeScale, z.end_ts || z.end_time, this._bars, chartWidth);
        if (x1 === null) x1 = 0;
        if (x2 === null) x2 = chartWidth;
        if (x2 < 0 || x1 > chartWidth) continue;

        const tf = z.timeframe || '1d';
        const lineWidth = reg.tfLineWidth(tf);
        const alpha = catalogDimAll
          ? (isFocused ? 1.0 : 0.07)
          : (isFocused ? 1.0 : (z.is_near_latest ? 1.0 : 0.15));

        items.push({
          level: z,
          type: z.type,
          tf,
          direction: z.direction || 'up',
          isNear: Boolean(z.is_near_latest),
          isFocused,
          catalogDimAll,
          alpha,
          lineWidth,
          yLow,
          yHigh,
          x1,
          x2,
        });
      }

      this._renderData = { items };
    }

    paneViews() {
      return [this._paneView];
    }
  }

  global.HorizontalZonePrimitive = HorizontalZonePrimitive;
})(window);
