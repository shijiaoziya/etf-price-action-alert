/**
 * volume_profile.js
 * Lightweight Charts v5 Canvas Primitive:
 * - Semi-transparent right-aligned Volume Profile histogram (computed over recent 250-bar window)
 * - Magenta dashed lines & collision-free tags (>=20px spacing) for vp_poc & leg_vp_poc
 * - Supports multi-timeframe overlay (1w bold 3.0px) and focus/dim alpha control
 */
(function (global) {
  'use strict';

  function computeBinsFromBars(bars, numBins) {
    if (!bars || bars.length === 0) return null;
    // Match backend 250-bar calculation window
    const calcBars = bars.length > 250 ? bars.slice(-250) : bars;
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

  class VolumeProfileRenderer {
    constructor(source) {
      this._source = source;
    }

    draw(target) {
      const data = this._source._renderData;
      if (!data) return;

      target.useBitmapCoordinateSpace((scope) => {
        const ctx = scope.context;
        const hRatio = scope.horizontalPixelRatio;
        const vRatio = scope.verticalPixelRatio;
        const width = scope.bitmapSize.width;
        const height = scope.bitmapSize.height;
        const logicalH = height / vRatio;
        const reg = global.PALabelRegistry;

        ctx.save();

        // 1. Histogram bars on the right side (up to 14% of chart width)
        const maxBarW = width * 0.14;
        for (const b of data.bins) {
          const y1 = Math.min(b.yLow, b.yHigh) * vRatio;
          const y2 = Math.max(b.yLow, b.yHigh) * vRatio;
          const barH = Math.max(1.5 * vRatio, y2 - y1 - 1 * vRatio);
          const barW = Math.max(2 * hRatio, b.ratio * maxBarW);
          const x = width - barW;

          if (b.isPoc) {
            ctx.fillStyle = 'rgba(224, 64, 251, 0.36)';
          } else if (b.inVA) {
            ctx.fillStyle = 'rgba(100, 149, 237, 0.22)';
          } else {
            ctx.fillStyle = 'rgba(100, 149, 237, 0.10)';
          }
          ctx.fillRect(x, y1, barW, barH);
        }

        // 2. POC horizontal dashed lines + collision-free tags
        for (const poc of data.pocs) {
          const yPx = poc.y * vRatio;
          if (yPx < 0 || yPx > height) continue;

          ctx.save();
          ctx.globalAlpha = poc.alpha;
          const lineCol = poc.isLeg ? 'rgba(255, 128, 171, 0.92)' : 'rgba(224, 64, 251, 0.95)';
          ctx.strokeStyle = lineCol;
          ctx.lineWidth = (poc.isFocused ? Math.max(3.2, poc.lineWidth + 1.0) : poc.lineWidth) * vRatio;
          ctx.setLineDash([7 * hRatio, 4 * hRatio]);
          ctx.beginPath();
          ctx.moveTo(0, yPx);
          ctx.lineTo(width, yPx);
          ctx.stroke();
          ctx.setLineDash([]);

          if (poc.showTag) {
            const labelY = reg ? reg.allocateY(poc.y, 14, logicalH - 14, 22, poc.isFocused) : poc.y;
            if (labelY !== null) {
              const fontSize = Math.round(10.5 * vRatio);
              ctx.font = `700 ${fontSize}px "Segoe UI", "PingFang SC", sans-serif`;
              const padX = 6 * hRatio;
              const tagW = ctx.measureText(poc.tagText).width + padX * 2;
              const tagH = 16 * vRatio;
              const tagX = width - tagW - 18 * hRatio;
              const cy = labelY * vRatio;

              if (Math.abs(cy - yPx) > 2 * vRatio) {
                ctx.strokeStyle = lineCol;
                ctx.lineWidth = 1 * vRatio;
                ctx.setLineDash([2 * hRatio, 2 * hRatio]);
                ctx.beginPath();
                ctx.moveTo(tagX - 12 * hRatio, yPx);
                ctx.lineTo(tagX, cy);
                ctx.stroke();
                ctx.setLineDash([]);
              }

              ctx.fillStyle = poc.isLeg ? 'rgba(194, 24, 91, 0.94)' : 'rgba(156, 39, 176, 0.95)';
              ctx.beginPath();
              ctx.roundRect ? ctx.roundRect(tagX, cy - tagH / 2, tagW, tagH, 3 * vRatio) : ctx.rect(tagX, cy - tagH / 2, tagW, tagH);
              ctx.fill();

              ctx.fillStyle = '#ffffff';
              ctx.textBaseline = 'middle';
              ctx.fillText(poc.tagText, tagX + padX, cy);
            }
          }
          ctx.restore();
        }

        ctx.restore();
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
      this._pocLevels = [];
      this._opts = {
        showVp: true,
        onlyNear: false,
        viewMode: 'focus',
        focusedIds: null,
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
      const bars = (payload && payload.bars) || [];
      this._binsRaw = computeBinsFromBars(bars, 45) || [];
      this._pocLevels = ((payload && payload.key_levels) || []).filter(
        (lv) => lv.type === 'vp_poc' || lv.type === 'leg_vp_poc'
      );
      if (options) {
        this._opts = Object.assign({}, this._opts, options);
      }
      if (this._requestUpdate) this._requestUpdate();
    }

    updateAllViews() {
      if (!this._chart || !this._series || !this._opts.showVp) {
        this._renderData = null;
        return;
      }

      const reg = global.PALabelRegistry;
      const viewMode = this._opts.viewMode || 'focus';
      const focusedIds = this._opts.focusedIds;

      const bins = [];
      if (!this._opts.onlyNear && viewMode !== 'clean') {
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
      }

      const pocs = [];
      for (const lv of this._pocLevels) {
        if (this._opts.onlyNear && !lv.is_near_latest) continue;
        const y = this._series.priceToCoordinate(lv.price_ref);
        if (y === null) continue;
        const tf = lv.timeframe || '1d';
        const tfTag = tf === '1w' ? '[周]' : tf === '1d' ? '[日]' : '[1H]';
        const isFocused = Boolean(focusedIds && focusedIds.has(lv.id));
        const alpha = reg ? reg.computeAlpha(lv.id, Boolean(lv.is_near_latest), focusedIds, viewMode) : 1.0;
        const showTag = isFocused || (viewMode === 'focus' ? Boolean(lv.is_near_latest) : viewMode === 'all');
        const lineWidth = lv._strokeWidth || (tf === '1w' ? 3.0 : tf === '1d' ? 1.6 : 1.2);
        const interSuffix = lv.is_near_latest && lv.interaction_label ? ` · ${lv.interaction_label}` : '';
        pocs.push({
          y,
          tf,
          isLeg: lv.type === 'leg_vp_poc',
          isNear: Boolean(lv.is_near_latest),
          isFocused,
          alpha,
          lineWidth,
          showTag,
          tagText: `${tfTag} ${lv.label} ${Number(lv.price_ref).toFixed(3)}${interSuffix}`,
        });
      }

      this._renderData = { bins, pocs };
    }

    paneViews() {
      return [this._paneView];
    }
  }

  global.VolumeProfilePrimitive = VolumeProfilePrimitive;
})(window);
