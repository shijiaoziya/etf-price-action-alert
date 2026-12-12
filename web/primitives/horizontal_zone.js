/**
 * horizontal_zone.js
 * Lightweight Charts v5 Canvas Primitive + Shared Cross-Primitive Registry:
 * 1) Consolidation Zones (中枢结构: 低透明度蓝紫宽带 + 边框 + 左上角防碰撞标签)
 * 2) Significant Gaps (显著跳空缺口: 低透明度琥珀/青色宽带 + 边框 + 左上角防碰撞标签)
 * 3) Shared PALabelRegistry: 20px+ anti-collision, cross-timeframe ts projection, slope interpolation, tag clustering
 */
(function (global) {
  'use strict';

  const PATTERN_TITLE_MAP = {
    double_top: 'M顶',
    m_top: 'M顶',
    double_bottom: 'W底',
    w_bottom: 'W底',
    head_and_shoulders_top: '头肩顶',
    head_shoulders_top: '头肩顶',
    head_and_shoulders_bottom: '头肩底',
    head_shoulders_bottom: '头肩底',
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
        // Align YYYY-MM-DD with Asia/Shanghai 15:00 close (UTC 07:00)
        return Math.floor(Date.UTC(Number(m[1]), Number(m[2]) - 1, Number(m[3]), 7, 0, 0) / 1000);
      }
    }
    if (timeVal && typeof timeVal === 'object' && 'year' in timeVal) {
      return Math.floor(Date.UTC(timeVal.year, timeVal.month - 1, timeVal.day, 7, 0, 0) / 1000);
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

  const PALabelRegistry = {
    _placedYs: [],
    _tagCount: 0,
    _rafScheduled: false,
    PATTERN_TITLE_MAP,
    normalizePatternLabel,
    parseTimeToTs,
    getBarTs,
    findNearestBarIndex,

    /**
     * Precompute sorted Unix-second array and time->index map once per bars load
     * so canvas draw/update loops run in O(log N) with zero string parsing.
     */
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

    resetFrame() {
      this._placedYs = [];
      this._tagCount = 0;
      this._rafScheduled = false;
    },

    _ensureFrameReset() {
      if (!this._rafScheduled) {
        this._rafScheduled = true;
        global.requestAnimationFrame(() => {
          this.resetFrame();
        });
      }
    },

    /**
     * Allocate a collision-free Y coordinate with >= 22px spacing and <= 7 non-focused tags per frame.
     */
    allocateY(rawY, minY, maxY, minGap, isFocused) {
      this._ensureFrameReset();
      if (!isFocused && this._tagCount >= 7) {
        return null;
      }
      const gap = Math.max(22, minGap || 22);
      let y = Math.max(minY, Math.min(maxY, rawY));
      const sorted = this._placedYs.slice().sort((a, b) => a - b);

      let found = false;
      for (let offset = 0; offset <= 360; offset += gap) {
        const candDown = y + offset;
        if (candDown <= maxY && !sorted.some((py) => Math.abs(py - candDown) < gap)) {
          y = candDown;
          found = true;
          break;
        }
        if (offset > 0) {
          const candUp = y - offset;
          if (candUp >= minY && !sorted.some((py) => Math.abs(py - candUp) < gap)) {
            y = candUp;
            found = true;
            break;
          }
        }
      }
      if (!found) {
        return null;
      }
      this._placedYs.push(y);
      if (!isFocused) this._tagCount++;
      return y;
    },

    /**
     * Unified cross-timeframe coordinate projector.
     * Maps either a bar time string/number or Unix ts onto current chart X coordinate.
     */
    resolveTimeToX(timeScale, tsOrTime, bars, chartWidth) {
      if (tsOrTime === undefined || tsOrTime === null) return null;
      const direct = timeScale.timeToCoordinate(tsOrTime);
      if (direct !== null && Number.isFinite(direct)) return direct;

      if (!bars || bars.length === 0) return null;
      const targetTs = typeof tsOrTime === 'number' ? tsOrTime : parseTimeToTs(tsOrTime);
      if (targetTs === null) return null;

      const firstTs = getBarTs(bars[0]);
      const lastTs = getBarTs(bars[bars.length - 1]);

      if (firstTs !== null && targetTs <= firstTs) {
        const x0 = timeScale.timeToCoordinate(bars[0].time);
        return x0 !== null && Number.isFinite(x0) ? x0 : -16;
      }
      if (lastTs !== null && targetTs >= lastTs) {
        const xLast = timeScale.timeToCoordinate(bars[bars.length - 1].time);
        return xLast !== null && Number.isFinite(xLast) ? xLast : chartWidth - 10;
      }

      const idx = findNearestBarIndex(bars, targetTs);
      if (idx < 0) return null;
      const x = timeScale.timeToCoordinate(bars[idx].time);
      if (x !== null && Number.isFinite(x)) return x;

      // Estimate if nearest bar is outside current zoomed visible range
      const visRange = timeScale.getVisibleLogicalRange ? timeScale.getVisibleLogicalRange() : null;
      if (visRange) {
        if (idx < visRange.from) return -16;
        if (idx > visRange.to) return chartWidth + 16;
      }
      return null;
    },

    /**
     * Cluster nearby horizontal tags (< 26px or < 0.35% price diff) into one combined badge,
     * and cap non-focused tags by priority.
     */
    clusterHorizontalItems(items) {
      if (!items || items.length <= 1) return items || [];
      const sorted = items.slice().sort((a, b) => a.y - b.y);
      const clusters = [];
      let curr = [sorted[0]];

      for (let i = 1; i < sorted.length; i++) {
        const prev = curr[curr.length - 1];
        const item = sorted[i];
        const closeInPx = Math.abs(item.y - prev.y) < 26;
        const closeInPrice = prev.priceRef > 0 && Math.abs(item.priceRef - prev.priceRef) / prev.priceRef < 0.0035;
        if (closeInPx || closeInPrice) {
          curr.push(item);
        } else {
          clusters.push(curr);
          curr = [item];
        }
      }
      clusters.push(curr);

      const merged = [];
      for (const grp of clusters) {
        if (grp.length === 1) {
          merged.push(grp[0]);
          continue;
        }
        grp.sort((a, b) => (b.priority || 0) - (a.priority || 0));
        const anchor = grp[0];
        const tfSet = [];
        if (grp.some((g) => g.tf === '1w')) tfSet.push('周');
        if (grp.some((g) => g.tf === '1d')) tfSet.push('日');
        if (grp.some((g) => g.tf === '1h')) tfSet.push('1h');
        const prefix = tfSet.length > 0 ? `[${tfSet.join('+')} 共${grp.length}项] ` : `[共${grp.length}项] `;
        const pStr = Number(anchor.priceRef).toFixed(3);
        merged.push(
          Object.assign({}, anchor, {
            tagText: `${prefix}${pStr}`,
          })
        );
      }
      // Sort by priority descending so highest weight items get placed first within 7-tag cap
      merged.sort((a, b) => (b.priority || 0) - (a.priority || 0));
      return merged;
    },

    /**
     * Compute alpha based on viewMode ('focus' | 'all' | 'clean') and hover/click focus set.
     */
    computeAlpha(itemId, isNear, focusedSet, viewMode) {
      if (focusedSet && focusedSet.size > 0) {
        return focusedSet.has(itemId) ? 1.0 : 0.10;
      }
      if (viewMode === 'focus') {
        return isNear ? 1.0 : 0.22;
      }
      return 1.0;
    },
  };

  global.PALabelRegistry = PALabelRegistry;

  class HorizontalZoneRenderer {
    constructor(source) {
      this._source = source;
    }

    draw(target) {
      const data = this._source._renderData;
      if (!data || !data.items || data.items.length === 0) return;

      target.useBitmapCoordinateSpace((scope) => {
        if (global.PALabelRegistry) global.PALabelRegistry.resetFrame();
        const ctx = scope.context;
        const hRatio = scope.horizontalPixelRatio;
        const vRatio = scope.verticalPixelRatio;
        const width = scope.bitmapSize.width;
        const height = scope.bitmapSize.height;

        ctx.save();
        const placedZoneLabels = [];

        for (const item of data.items) {
          const yTop = Math.min(item.yHigh, item.yLow) * vRatio;
          const yBot = Math.max(item.yHigh, item.yLow) * vRatio;
          const boxH = Math.max(2 * vRatio, yBot - yTop);

          const x1 = Math.max(0, Math.min(width, item.x1 * hRatio));
          const x2 = Math.max(x1 + 4 * hRatio, Math.min(width, item.x2 * hRatio));
          const boxW = x2 - x1;
          if (boxW <= 1) continue;

          ctx.save();
          ctx.globalAlpha = item.alpha;

          const isGap = item.type === 'gap';
          let fillStyle, strokeStyle, badgeBg, textColor;

          if (isGap) {
            if (item.direction === 'down') {
              fillStyle = 'rgba(0, 188, 212, 0.08)';
              strokeStyle = 'rgba(0, 212, 235, 0.85)';
              badgeBg = 'rgba(0, 131, 143, 0.88)';
            } else {
              fillStyle = 'rgba(255, 179, 0, 0.09)';
              strokeStyle = 'rgba(255, 193, 7, 0.88)';
              badgeBg = 'rgba(217, 130, 0, 0.90)';
            }
            textColor = '#fff8e1';
          } else {
            fillStyle = 'rgba(124, 77, 255, 0.07)';
            strokeStyle = item.tf === '1w' ? 'rgba(195, 155, 255, 0.95)' : 'rgba(149, 117, 255, 0.72)';
            badgeBg = item.tf === '1w' ? 'rgba(106, 27, 154, 0.90)' : 'rgba(81, 45, 168, 0.86)';
            textColor = '#ede7f6';
          }

          ctx.fillStyle = fillStyle;
          ctx.fillRect(x1, yTop, boxW, boxH);

          // Border width scales with timeframe (1w = 2.2px, 1d = 1.4px, 1h = 1.0px)
          const borderW = item.isFocused ? Math.max(2.5, item.lineWidth) : item.lineWidth;
          ctx.strokeStyle = strokeStyle;
          ctx.lineWidth = borderW * vRatio;
          ctx.setLineDash(isGap ? [4 * hRatio, 3 * hRatio] : [6 * hRatio, 3 * hRatio]);
          ctx.beginPath();
          ctx.moveTo(x1, yTop);
          ctx.lineTo(x2, yTop);
          ctx.moveTo(x1, yBot);
          ctx.lineTo(x2, yBot);
          ctx.stroke();
          ctx.setLineDash([]);

          // Left accent bar
          ctx.fillStyle = strokeStyle;
          ctx.fillRect(x1, yTop, (item.tf === '1w' ? 3.5 : 2.0) * hRatio, boxH);

          // Place label at top-left of box (never on right price axis)
          if (item.showLabel) {
            const fontSize = Math.round(10.5 * vRatio);
            ctx.font = `600 ${fontSize}px "Segoe UI", "PingFang SC", "Microsoft YaHei", sans-serif`;
            const text = item.labelText;
            const padX = 5 * hRatio;
            const tagW = ctx.measureText(text).width + padX * 2;
            const tagH = 15 * vRatio;

            // Keep away from rightmost 170px price-tag column
            const maxRightX = Math.max(20 * hRatio, width - 180 * hRatio - tagW);
            const labelX = Math.max(4 * hRatio, Math.min(maxRightX, x1 + 6 * hRatio));
            let labelY = yTop + 3 * vRatio;
            if (labelY + tagH > height - 4 * vRatio) {
              labelY = yTop - tagH - 2 * vRatio;
            }
            for (const prev of placedZoneLabels) {
              if (Math.abs(prev.x - labelX) < Math.max(tagW, prev.w) + 8 * hRatio && Math.abs(prev.y - labelY) < tagH + 6 * vRatio) {
                labelY = prev.y + tagH + 6 * vRatio;
              }
            }
            labelY = Math.max(4 * vRatio, Math.min(height - tagH - 4 * vRatio, labelY));
            placedZoneLabels.push({ x: labelX, y: labelY, w: tagW });

            ctx.fillStyle = badgeBg;
            ctx.beginPath();
            ctx.roundRect ? ctx.roundRect(labelX, labelY, tagW, tagH, 3 * vRatio) : ctx.rect(labelX, labelY, tagW, tagH);
            ctx.fill();

            ctx.fillStyle = textColor;
            ctx.textBaseline = 'middle';
            ctx.fillText(text, labelX + padX, labelY + tagH / 2);
          }

          ctx.restore();
        }

        ctx.restore();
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
        onlyNear: false,
        viewMode: 'focus',
        focusedIds: null,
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

    updateAllViews() {
      if (!this._chart || !this._series) {
        this._renderData = { items: [] };
        return;
      }
      const timeScale = this._chart.timeScale();
      const chartWidth = timeScale.width ? timeScale.width() : 900;
      const reg = global.PALabelRegistry;
      const items = [];

      for (const z of this._zones) {
        if (z.type === 'consolidation_zone' && !this._opts.showZones) continue;
        if (z.type === 'gap' && !this._opts.showGaps) continue;
        if (this._opts.onlyNear && !z.is_near_latest) continue;

        const yLow = this._series.priceToCoordinate(z.price_low);
        const yHigh = this._series.priceToCoordinate(z.price_high);
        if (yLow === null || yHigh === null) continue;

        let x1 = reg.resolveTimeToX(timeScale, z.start_ts || z.start_time, this._bars, chartWidth);
        let x2 = reg.resolveTimeToX(timeScale, z.end_ts || z.end_time, this._bars, chartWidth);
        if (x1 === null) x1 = 0;
        if (x2 === null) x2 = chartWidth;
        if (x2 < 0 || x1 > chartWidth) continue;

        const tf = z.timeframe || '1d';
        const tfTag = tf === '1w' ? '[周]' : tf === '1d' ? '[日]' : '[1H]';
        const lineWidth = z._strokeWidth || (tf === '1w' ? 2.2 : tf === '1d' ? 1.4 : 1.0);
        const isFocused = Boolean(this._opts.focusedIds && this._opts.focusedIds.has(z.id));
        const alpha = reg.computeAlpha(z.id, Boolean(z.is_near_latest), this._opts.focusedIds, this._opts.viewMode);
        const showLabel = isFocused || this._opts.viewMode !== 'focus' || Boolean(z.is_near_latest);
        const interTag = z.is_near_latest && z.interaction_label ? ` · ${z.interaction_label}` : '';

        items.push({
          type: z.type,
          tf,
          direction: z.direction || 'up',
          isNear: Boolean(z.is_near_latest),
          isFocused,
          alpha,
          lineWidth,
          showLabel,
          yLow,
          yHigh,
          x1,
          x2,
          labelText: `${tfTag} ${z.label} [${Number(z.price_low).toFixed(3)}-${Number(z.price_high).toFixed(3)}]${interTag}`,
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
