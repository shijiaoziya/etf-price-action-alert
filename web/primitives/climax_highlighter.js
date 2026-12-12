/**
 * climax_highlighter.js
 * Lightweight Charts v5 Canvas Primitive (pure geometry, zero permanent text):
 * - Strictly 1d climax bars (>=3x MA20): gold highlight column + candle border
 * - Climax day closing price horizontal dashed line
 * - Registers climax lines into PAHitRegistry for hover highlight & click popup
 */
(function (global) {
  'use strict';

  class ClimaxHighlighterRenderer {
    constructor(source) {
      this._source = source;
    }

    draw(target) {
      const data = this._source._renderData;
      const hitReg = global.PAHitRegistry;
      if (!data) {
        if (hitReg) hitReg.setEntries('climax', []);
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

        // 1. Climax bar vertical highlight columns & candle borders (only on 1d native bars)
        const barW = Math.max(5 * hRatio, data.barWidth * hRatio);
        for (const cb of data.bars) {
          const cx = cb.x * hRatio;
          if (cx < -barW || cx > width + barW) continue;

          ctx.save();
          ctx.globalAlpha = cb.alpha;

          const grad = ctx.createLinearGradient(0, 0, 0, height);
          grad.addColorStop(0, 'rgba(255, 193, 7, 0.04)');
          grad.addColorStop(0.5, 'rgba(255, 179, 0, 0.14)');
          grad.addColorStop(1, 'rgba(255, 143, 0, 0.05)');
          ctx.fillStyle = grad;
          ctx.fillRect(cx - barW * 0.85, 0, barW * 1.7, height);

          const yHigh = cb.yHigh * vRatio;
          const yLow = cb.yLow * vRatio;
          const yBodyTop = Math.min(cb.yOpen, cb.yClose) * vRatio;
          const yBodyBot = Math.max(cb.yOpen, cb.yClose) * vRatio;
          const bodyH = Math.max(2 * vRatio, yBodyBot - yBodyTop);

          ctx.strokeStyle = '#ffca28';
          ctx.lineWidth = 1.8 * hRatio;
          ctx.beginPath();
          ctx.moveTo(cx, yHigh);
          ctx.lineTo(cx, yBodyTop);
          ctx.moveTo(cx, yBodyBot);
          ctx.lineTo(cx, yLow);
          ctx.stroke();

          ctx.strokeRect(cx - barW * 0.52, yBodyTop, barW * 1.04, bodyH);
          ctx.restore();
        }

        // 2. Climax closing price horizontal key lines (pure geometry, zero text)
        for (const lv of data.lines) {
          const yPx = lv.y * vRatio;
          if (yPx < 0 || yPx > height) continue;

          const startXLog = Math.max(0, lv.startX);
          if (lv.level) {
            hitEntries.push({
              kind: 'hline',
              y: lv.y,
              x1: startXLog,
              x2: logicalW,
              level: lv.level,
            });
          }

          ctx.save();
          ctx.globalAlpha = lv.alpha;
          ctx.strokeStyle = lv.isNear || lv.isFocused ? 'rgba(255, 202, 40, 0.96)' : 'rgba(255, 179, 0, 0.78)';
          ctx.lineWidth = (lv.isFocused ? Math.max(2.8, lv.lineWidth + 1.2) : lv.lineWidth) * vRatio;
          ctx.setLineDash([8 * hRatio, 3 * hRatio, 2 * hRatio, 3 * hRatio]);
          ctx.beginPath();
          ctx.moveTo(startXLog * hRatio, yPx);
          ctx.lineTo(width, yPx);
          ctx.stroke();
          ctx.setLineDash([]);
          ctx.restore();
        }

        ctx.restore();
        if (hitReg) hitReg.setEntries('climax', hitEntries);
      });
    }
  }

  class ClimaxHighlighterPaneView {
    constructor(source) {
      this._source = source;
      this._renderer = new ClimaxHighlighterRenderer(source);
    }

    zOrder() {
      return 'top';
    }

    renderer() {
      return this._renderer;
    }
  }

  class ClimaxHighlighterPrimitive {
    constructor() {
      this._chart = null;
      this._series = null;
      this._requestUpdate = null;
      this._paneView = new ClimaxHighlighterPaneView(this);
      this._climaxBars = [];
      this._climaxLevels = [];
      this._allBars = [];
      this._currentTf = '1d';
      this._opts = {
        showClimax: true,
        farMode: 'dim',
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
      this._climaxBars = (payload && payload.climax_bars) || [];
      this._climaxLevels = ((payload && payload.key_levels) || []).filter(
        (lv) => lv.type === 'climax_day'
      );
      this._allBars = (payload && payload.bars) || [];
      this._currentTf = (payload && payload.currentTf) || '1d';
      if (options) {
        this._opts = Object.assign({}, this._opts, options);
      }
      if (this._requestUpdate) this._requestUpdate();
    }

    updateAllViews() {
      if (!this._chart || !this._series || !this._opts.showClimax) {
        this._renderData = null;
        if (global.PAHitRegistry) global.PAHitRegistry.setEntries('climax', []);
        return;
      }

      const timeScale = this._chart.timeScale();
      const chartWidth = timeScale.width ? timeScale.width() : 900;
      const reg = global.PALabelRegistry;
      const focusedIds = this._opts.focusedIds;
      const hideFar = this._opts.farMode === 'hide';

      let barWidth = 6;
      if (this._allBars.length >= 2) {
        const xA = timeScale.timeToCoordinate(this._allBars[this._allBars.length - 2].time);
        const xB = timeScale.timeToCoordinate(this._allBars[this._allBars.length - 1].time);
        if (xA !== null && xB !== null && xB > xA) {
          barWidth = Math.max(4, Math.min(20, (xB - xA) * 0.68));
        }
      }

      const barsOut = [];
      if (this._currentTf === '1d') {
        const colAlpha = focusedIds && focusedIds.size > 0 ? 0.25 : 1.0;
        for (const cb of this._climaxBars) {
          const x = timeScale.timeToCoordinate(cb.time);
          if (x === null) continue;
          const yOpen = this._series.priceToCoordinate(cb.open);
          const yHigh = this._series.priceToCoordinate(cb.high);
          const yLow = this._series.priceToCoordinate(cb.low);
          const yClose = this._series.priceToCoordinate(cb.close);
          if (yOpen === null || yHigh === null || yLow === null || yClose === null) continue;
          barsOut.push({
            x,
            yOpen,
            yHigh,
            yLow,
            yClose,
            alpha: colAlpha,
          });
        }
      }

      const linesOut = [];
      for (const lv of this._climaxLevels) {
        if (hideFar && !lv.is_near_latest) continue;
        const y = this._series.priceToCoordinate(lv.price_ref);
        if (y === null) continue;
        const startX = reg ? reg.resolveTimeToX(timeScale, lv.start_ts || lv.bar_time, this._allBars, chartWidth) : 0;
        const isFocused = Boolean(focusedIds && focusedIds.has(lv.id));
        const alpha = reg ? reg.computeAlpha(lv.id, Boolean(lv.is_near_latest), focusedIds) : 1.0;
        const lineWidth = reg ? reg.tfLineWidth(lv.timeframe || '1d') : 1.5;
        linesOut.push({
          level: lv,
          y,
          startX: startX !== null ? startX : 0,
          isNear: Boolean(lv.is_near_latest),
          isFocused,
          alpha,
          lineWidth,
        });
      }

      this._renderData = {
        barWidth,
        bars: barsOut,
        lines: linesOut,
      };
    }

    paneViews() {
      return [this._paneView];
    }
  }

  global.ClimaxHighlighterPrimitive = ClimaxHighlighterPrimitive;
})(window);
