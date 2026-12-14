/**
 * volume_profile.js
 * Lightweight Charts v5 Canvas Primitive (pure geometry, zero permanent text):
 * - Semi-transparent right-aligned 144-bin Weekly Trend Volume Profile histogram
 * - Direct POC bar highlight (no horizontal POC line across candles)
 * - Registers the highlighted POC bar rectangle into PAHitRegistry for hover & click popup
 */
(function (global) {
  'use strict';

  function computeBinsFromBars(bars, numBins, noSlice) {
    if (!bars || bars.length === 0) return null;
    const calcBars = !noSlice && bars.length > 250 ? bars.slice(-250) : bars;
    let pMin = Infinity;
    let pMax = -Infinity;
    for (const b of calcBars) {
      if (b.low < pMin) pMin = b.low;
      if (b.high > pMax) pMax = b.high;
    }
    if (!Number.isFinite(pMin) || !Number.isFinite(pMax) || pMax <= pMin) return null;

    const step = (pMax - pMin) / numBins;
    const vols = new Float64Array(numBins);

    for (const b of calcBars) {
      const v = Number(b.volume || 0);
      if (v <= 0) continue;
      if (b.high <= b.low) {
        const idx = Math.max(0, Math.min(numBins - 1, Math.floor((b.close - pMin) / step)));
        vols[idx] += v;
      } else {
        const sIdx = Math.max(0, Math.min(numBins - 1, Math.floor((b.low - pMin) / step)));
        const eIdx = Math.max(0, Math.min(numBins - 1, Math.floor((b.high - pMin) / step)));
        const span = b.high - b.low;
        for (let i = sIdx; i <= eIdx; i++) {
          const bLo = pMin + i * step;
          const bHi = bLo + step;
          const ov = Math.max(0, Math.min(b.high, bHi) - Math.max(b.low, bLo));
          vols[i] += v * (ov / span);
        }
      }
    }

    let maxVol = 0;
    let totalVol = 0;
    let pocIdx = 0;
    for (let i = 0; i < numBins; i++) {
      totalVol += vols[i];
      if (vols[i] > maxVol) {
        maxVol = vols[i];
        pocIdx = i;
      }
    }
    if (maxVol <= 0 || totalVol <= 0) return null;

    let vaVol = vols[pocIdx];
    let left = pocIdx;
    let right = pocIdx;
    const target = 0.7 * totalVol;
    while (vaVol < target && (left > 0 || right < numBins - 1)) {
      const lv = left > 0 ? vols[left - 1] : -1;
      const rv = right < numBins - 1 ? vols[right + 1] : -1;
      if (rv >= lv) {
        right++;
        vaVol += vols[right];
      } else {
        left--;
        vaVol += vols[left];
      }
    }

    const bins = [];
    for (let i = 0; i < numBins; i++) {
      bins.push({
        pLow: pMin + i * step,
        pHigh: pMin + (i + 1) * step,
        ratio: vols[i] / maxVol,
        isPoc: i === pocIdx,
        inVA: i >= left && i <= right,
      });
    }
    return bins;
  }

  function filterBarsByRange(srcBars, startTs, endTs) {
    if (!Array.isArray(srcBars) || srcBars.length === 0) return [];
    const reg = global.PALabelRegistry;
    const parseTs = reg ? reg.parseTimeToTs : null;
    const rangeEnd = endTs + 86399;
    const out = [];
    for (const b of srcBars) {
      const ts = parseTs ? parseTs(b.time) : Number(b.time);
      if (Number.isFinite(ts) && ts >= startTs && ts <= rangeEnd) {
        out.push(b);
      }
    }
    return out;
  }

  function buildLegRangeBars(bars1d, bars1h, startTs, endTs) {
    const reg = global.PALabelRegistry;
    const parseTs = reg ? reg.parseTimeToTs : null;
    const out = [];
    const rangeEnd = endTs + 86399;

    let first1hDayTs = null;
    if (Array.isArray(bars1h) && bars1h.length > 0) {
      const t0 = Number(bars1h[0].time);
      if (Number.isFinite(t0)) {
        first1hDayTs = Math.floor((t0 + 8 * 3600) / 86400) * 86400 - 8 * 3600;
      }
    }

    if (Array.isArray(bars1d)) {
      for (const b of bars1d) {
        const ts = typeof b.ts === 'number' ? b.ts : (parseTs ? parseTs(b.time) : null);
        if (ts === null) continue;
        if (ts < startTs || ts > endTs) continue;
        if (first1hDayTs !== null && ts >= first1hDayTs) continue;
        out.push(b);
      }
    }

    if (Array.isArray(bars1h)) {
      for (const b of bars1h) {
        const ts = Number(b.time);
        if (!Number.isFinite(ts)) continue;
        if (ts >= startTs && ts <= rangeEnd) {
          out.push(b);
        }
      }
    }

    return out;
  }

  function normalizeBackendBins(vpObj) {
    if (!vpObj || !Array.isArray(vpObj.bins) || vpObj.bins.length === 0) return null;
    let maxVol = 0;
    for (const b of vpObj.bins) {
      const v = Number(b.volume ?? b.vol ?? 0);
      if (v > maxVol) maxVol = v;
    }
    const hasPocFlag = vpObj.bins.some((b) => b.is_poc === true || b.isPoc === true);
    let maxIdx = 0;
    if (!hasPocFlag) {
      let best = -1;
      for (let i = 0; i < vpObj.bins.length; i++) {
        const val = Number(vpObj.bins[i].ratio ?? vpObj.bins[i].vol_ratio ?? vpObj.bins[i].volume ?? 0);
        if (val > best) {
          best = val;
          maxIdx = i;
        }
      }
    }
    return vpObj.bins.map((b, idx) => {
      const pLow = Number(b.price_low ?? b.pLow ?? b.low ?? 0);
      const pHigh = Number(b.price_high ?? b.pHigh ?? b.high ?? pLow);
      let ratio = Number(b.ratio ?? b.vol_ratio ?? 0);
      if ((!Number.isFinite(ratio) || ratio <= 0) && maxVol > 0) {
        ratio = Number(b.volume ?? b.vol ?? 0) / maxVol;
      }
      const isPoc = hasPocFlag ? Boolean(b.is_poc === true || b.isPoc === true) : idx === maxIdx;
      const inVA = Boolean(b.in_va ?? b.inVA ?? false);
      return { pLow, pHigh, ratio: Math.max(0, Math.min(1, ratio || 0)), isPoc, inVA };
    });
  }

  class VolumeProfileRenderer {
    constructor(source) {
      this._source = source;
    }

    draw(target) {
      const data = this._source._renderData;
      const hitReg = global.PAHitRegistry;
      if (!data) {
        if (hitReg) hitReg.setEntries('vp', []);
        return;
      }

      target.useBitmapCoordinateSpace((scope) => {
        const ctx = scope.context;
        const hRatio = scope.horizontalPixelRatio;
        const vRatio = scope.verticalPixelRatio;
        const width = scope.bitmapSize.width;
        const height = scope.bitmapSize.height;
        const logicalW = width / hRatio;

        const hitEntries = [];
        ctx.save();

        // 1. 144-bin Volume Profile histogram on the right side (up to 14% of chart width)
        const maxBarW = width * 0.14;
        let pocBarDraw = null;

        if (data.catalogDimAll) {
          ctx.globalAlpha = 0.12;
        }
        for (const b of data.bins) {
          const y1 = Math.min(b.yLow, b.yHigh) * vRatio;
          const y2 = Math.max(b.yLow, b.yHigh) * vRatio;
          const barH = Math.max(1.5 * vRatio, y2 - y1 - 0.5 * vRatio);
          const barW = Math.max(2 * hRatio, b.ratio * maxBarW);
          const x = width - barW;

          if (b.isPoc) {
            pocBarDraw = { x, y1, barW, barH: Math.max(3.0 * vRatio, barH), level: data.pocLevel, isFocused: data.pocFocused };
            continue;
          }

          ctx.fillStyle = b.inVA ? 'rgba(100, 149, 237, 0.22)' : 'rgba(100, 149, 237, 0.09)';
          ctx.fillRect(x, y1, barW, barH);
        }

        // 2. Highlighted POC bar directly inside the VP histogram (no horizontal line)
        if (pocBarDraw) {
          const { x, y1, barW, barH, level, isFocused } = pocBarDraw;
          ctx.save();
          ctx.globalAlpha = data.catalogDimAll ? (isFocused ? 1.0 : 0.12) : 1.0;
          ctx.fillStyle = isFocused ? 'rgba(251, 191, 36, 1.0)' : 'rgba(245, 158, 11, 0.95)';
          ctx.fillRect(x, y1, barW, barH);
          if (isFocused) {
            ctx.strokeStyle = '#fef08a';
            ctx.lineWidth = 1.5 * vRatio;
            ctx.strokeRect(x, y1, barW, barH);
          }
          ctx.restore();

          if (level) {
            hitEntries.push({
              kind: 'filled_rect',
              x1: x / hRatio,
              y1: y1 / vRatio,
              x2: width / hRatio,
              y2: (y1 + barH) / vRatio,
              level,
            });
          }
        }

        ctx.restore();
        if (hitReg) hitReg.setEntries('vp', hitEntries);
      });
    }
  }

  class VolumeProfilePaneView {
    constructor(source) {
      this._source = source;
      this._renderer = new VolumeProfileRenderer(source);
    }

    zOrder() {
      return 'bottom';
    }

    renderer() {
      return this._renderer;
    }
  }

  class VolumeProfilePrimitive {
    constructor() {
      this._chart = null;
      this._series = null;
      this._requestUpdate = null;
      this._paneView = new VolumeProfilePaneView(this);
      this._binsRaw = [];
      this._pocLevel = null;
      this._cachedLegId = null;
      this._cachedLegBins = null;
      this._cachedLegPocLevel = null;
      this._cachedVpRef = null;
      this._cachedVpBins = null;
      this._cachedVpPocLevel = null;
      this._opts = {
        showVp: true,
        farMode: 'dim',
        focusedIds: null,
        catalogDimAll: false,
      };
      this._renderData = null;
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

    setData(payload, options) {
      if (options) {
        this._opts = Object.assign({}, this._opts, options);
      }
      const bars = (payload && payload.bars) || [];
      const weeklyBars = (payload && payload.weeklyBars) || [];
      const selectedLeg = this._opts.selectedLeg || null;

      if (selectedLeg && Number.isFinite(selectedLeg.startTs) && Number.isFinite(selectedLeg.endTs)) {
        const legScopeKey = `${(payload && payload.symbolKey) || ''}|${selectedLeg.id}`;
        if (this._cachedLegId === legScopeKey && this._cachedLegBins) {
          this._binsRaw = this._cachedLegBins;
          this._pocLevel = this._cachedLegPocLevel;
        } else {
          let legBars = buildLegRangeBars(
            (payload && payload.dailyBars) || [],
            (payload && payload.hourlyBars) || [],
            selectedLeg.startTs,
            selectedLeg.endTs
          );
          if (legBars.length === 0) {
            legBars = filterBarsByRange(weeklyBars, selectedLeg.startTs, selectedLeg.endTs);
          }
          if (legBars.length === 0) {
            legBars = filterBarsByRange((payload && payload.monthlyBars) || [], selectedLeg.startTs, selectedLeg.endTs);
          }
          if (legBars.length === 0) {
            legBars = filterBarsByRange(bars, selectedLeg.startTs, selectedLeg.endTs);
          }
          this._binsRaw = computeBinsFromBars(legBars, 144, true) || [];
          const pocBin = this._binsRaw.find((b) => b.isPoc);
          if (pocBin) {
            const pocPrice = Number(((pocBin.pLow + pocBin.pHigh) / 2).toFixed(4));
            this._pocLevel = {
              id: `leg_vp_poc_${selectedLeg.id}`,
              timeframe: selectedLeg.timeframe || '1d',
              label: '波段VP · POC',
              kind: 'line',
              price_ref: pocPrice,
              interaction: 'none',
              interaction_label: '',
            };
          } else {
            this._pocLevel = null;
          }
          this._cachedLegId = legScopeKey;
          this._cachedLegBins = this._binsRaw;
          this._cachedLegPocLevel = this._pocLevel;
        }
      } else {
        const vpRef = payload && payload.vp ? payload.vp : null;
        if (vpRef && vpRef === this._cachedVpRef && this._cachedVpBins) {
          this._binsRaw = this._cachedVpBins;
          this._pocLevel = this._cachedVpPocLevel;
        } else {
          const backendBins = normalizeBackendBins(vpRef);
          this._binsRaw = backendBins || computeBinsFromBars(weeklyBars.length > 0 ? weeklyBars : bars, 144, false) || [];

          const pocBin = this._binsRaw.find((b) => b.isPoc);
          const keyLevels = (payload && payload.key_levels) || [];
          const matchedPoc = keyLevels.find((lv) => lv.type === 'vp_poc' && lv.timeframe === '1w')
            || keyLevels.find((lv) => lv.type === 'vp_poc')
            || null;

          if (pocBin) {
            const pocPrice = Number(((pocBin.pLow + pocBin.pHigh) / 2).toFixed(4));
            this._pocLevel = {
              id: (matchedPoc && matchedPoc.id) || '1w_vp_poc_bar',
              timeframe: '1w',
              label: '周线趋势VP · POC',
              kind: 'line',
              price_ref: pocPrice,
              interaction: matchedPoc ? matchedPoc.interaction : 'none',
              interaction_label: matchedPoc ? matchedPoc.interaction_label : '',
            };
          } else {
            this._pocLevel = null;
          }

          if (vpRef) {
            this._cachedVpRef = vpRef;
            this._cachedVpBins = this._binsRaw;
            this._cachedVpPocLevel = this._pocLevel;
          }
        }
      }

      if (this._requestUpdate) this._requestUpdate();
    }

    setOptions(options) {
      if (options) {
        const prevLegId = this._opts.selectedLeg ? this._opts.selectedLeg.id : null;
        const nextLegId = options.selectedLeg ? options.selectedLeg.id : null;
        if (Object.prototype.hasOwnProperty.call(options, 'selectedLeg') && prevLegId !== nextLegId) {
          this._cachedLegId = null;
          this._cachedLegBins = null;
          this._cachedLegPocLevel = null;
        }
        this._opts = Object.assign({}, this._opts, options);
      }
      if (this._requestUpdate) this._requestUpdate();
    }

    updateAllViews() {
      if (!this._chart || !this._series || !this._opts.showVp) {
        this._renderData = null;
        if (global.PAHitRegistry) global.PAHitRegistry.setEntries('vp', []);
        return;
      }

      const focusedIds = this._opts.focusedIds;
      const catalogDimAll = Boolean(this._opts.catalogDimAll);
      const pocFocused = Boolean(
        focusedIds && (
          (this._pocLevel && focusedIds.has(this._pocLevel.id)) ||
          Array.from(focusedIds).some((id) => String(id).includes('vp_poc'))
        )
      );

      const bins = [];
      for (const b of this._binsRaw) {
        const yLow = this._series.priceToCoordinate(b.pLow);
        const yHigh = this._series.priceToCoordinate(b.pHigh);
        if (yLow === null || yHigh === null) continue;
        bins.push({
          yLow,
          yHigh,
          ratio: b.ratio,
          isPoc: b.isPoc,
          inVA: b.inVA,
        });
      }

      this._renderData = {
        bins,
        pocLevel: this._pocLevel,
        pocFocused,
        catalogDimAll,
      };
    }

    paneViews() {
      return [this._paneView];
    }
  }

  global.VolumeProfilePrimitive = VolumeProfilePrimitive;
})(window);
