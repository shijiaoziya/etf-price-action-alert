/**
 * climax_highlighter.js
 * Lightweight Charts v5 Canvas Primitive (pure geometry, zero permanent text):
 * - Strictly 1d climax bars (>=3x MA20): highlight only the candlestick itself within [yHigh, yLow]
 * - Registers climax candlestick rects into PAHitRegistry for hover highlight & click popup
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

        const hitEntries = [];
        ctx.save();

        // Highlight only the climax candlestick itself within [yHigh, yLow] (only on 1d native bars)
        const barWLog = Math.max(5, data.barWidth);
        const barW = barWLog * hRatio;
        for (const cb of data.bars) {
          const cx = cb.x * hRatio;
          if (cx < -barW || cx > width + barW) continue;

          if (cb.level) {
            hitEntries.push({
              kind: 'filled_rect',
              x1: cb.x - barWLog * 0.52,
              y1: Math.min(cb.yHigh, cb.yLow),
              x2: cb.x + barWLog * 0.52,
              y2: Math.max(cb.yHigh, cb.yLow),
              level: cb.level,
            });
          }

          ctx.save();
          ctx.globalAlpha = cb.alpha;

          const yHigh = cb.yHigh * vRatio;
          const yLow = cb.yLow * vRatio;
          const yBodyTop = Math.min(cb.yOpen, cb.yClose) * vRatio;
          const yBodyBot = Math.max(cb.yOpen, cb.yClose) * vRatio;
          const bodyH = Math.max(2 * vRatio, yBodyBot - yBodyTop);

          ctx.fillStyle = cb.isFocused ? 'rgba(255, 213, 79, 0.45)' : 'rgba(255, 202, 40, 0.28)';
          ctx.fillRect(cx - barW * 0.52, yBodyTop, barW * 1.04, bodyH);

          ctx.strokeStyle = cb.isFocused ? '#ffe082' : '#ffca28';
          ctx.lineWidth = (cb.isFocused ? 2.4 : 1.8) * hRatio;
          ctx.beginPath();
          ctx.moveTo(cx, yHigh);
          ctx.lineTo(cx, yBodyTop);
          ctx.moveTo(cx, yBodyBot);
          ctx.lineTo(cx, yLow);
          ctx.stroke();

          ctx.strokeRect(cx - barW * 0.52, yBodyTop, barW * 1.04, bodyH);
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
        for (const cb of this._climaxBars) {
          const x = timeScale.timeToCoordinate(cb.time);
          if (x === null) continue;
          const yOpen = this._series.priceToCoordinate(cb.open);
          const yHigh = this._series.priceToCoordinate(cb.high);
          const yLow = this._series.priceToCoordinate(cb.low);
          const yClose = this._series.priceToCoordinate(cb.close);
          if (yOpen === null || yHigh === null || yLow === null || yClose === null) continue;
          const levelId = `climax_bar_${cb.time}`;
          const isFocused = Boolean(focusedIds && focusedIds.has(levelId));
          const alpha = focusedIds && focusedIds.size > 0 ? (isFocused ? 1.0 : 0.25) : 1.0;
          barsOut.push({
            x,
            yOpen,
            yHigh,
            yLow,
            yClose,
            isFocused,
            alpha,
            level: {
              id: levelId,
              timeframe: '1d',
              type: 'climax_day',
              kind: 'climax',
              label: '爆量日',
              price_ref: cb.close,
            },
          });
        }
      }

      this._renderData = {
        barWidth,
        bars: barsOut,
      };
    }

    paneViews() {
      return [this._paneView];
    }
  }

  global.ClimaxHighlighterPrimitive = ClimaxHighlighterPrimitive;
})(window);
