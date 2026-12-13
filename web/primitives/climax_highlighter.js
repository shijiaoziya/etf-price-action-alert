/**
 * climax_highlighter.js
 * Lightweight Charts v5 Canvas Primitive (pure geometry, zero permanent text):
 * - Strictly 1d climax bars (>=2x/3x MA20): amber-gold (#facc15) candlestick highlight
 * - Extreme candle patterns (bull/bear/neutral): cyan/magenta/silver highlight + diamond marker
 * - Registers into PAHitRegistry for hover highlight & click popup
 */
(function (global) {
  'use strict';

  const PATTERN_STYLE = {
    bull: {
      stroke: '#22d3ee',
      fill: 'rgba(34, 211, 238, 0.16)',
      fillFocused: 'rgba(34, 211, 238, 0.28)',
      diamondTop: false,
    },
    bear: {
      stroke: '#e879f9',
      fill: 'rgba(232, 121, 249, 0.16)',
      fillFocused: 'rgba(232, 121, 249, 0.28)',
      diamondTop: true,
    },
    neutral: {
      stroke: '#f1f5f9',
      fill: 'rgba(241, 245, 249, 0.14)',
      fillFocused: 'rgba(241, 245, 249, 0.26)',
      diamondTop: true,
    },
  };

  function drawDiamond(ctx, cx, cy, r) {
    ctx.beginPath();
    ctx.moveTo(cx, cy - r);
    ctx.lineTo(cx + r, cy);
    ctx.lineTo(cx, cy + r);
    ctx.lineTo(cx - r, cy);
    ctx.closePath();
    ctx.fill();
  }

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

          ctx.fillStyle = cb.isFocused ? 'rgba(253, 224, 71, 0.38)' : 'rgba(250, 204, 21, 0.22)';
          ctx.fillRect(cx - barW * 0.52, yBodyTop, barW * 1.04, bodyH);

          ctx.strokeStyle = cb.isFocused ? '#fde047' : '#facc15';
          ctx.lineWidth = (cb.isFocused ? 1.7 : 1.1) * hRatio;
          ctx.beginPath();
          ctx.moveTo(cx, yHigh);
          ctx.lineTo(cx, yBodyTop);
          ctx.moveTo(cx, yBodyBot);
          ctx.lineTo(cx, yLow);
          ctx.stroke();

          ctx.strokeRect(cx - barW * 0.52, yBodyTop, barW * 1.04, bodyH);
          ctx.restore();
        }

        // Render extreme candle patterns (no permanent text labels on chart)
        for (const cp of data.patterns || []) {
          const cx = cp.x * hRatio;
          if (cx < -barW * 2 || cx > width + barW * 2) continue;

          const padLog = cp.hasClimaxOverlap ? 2 : 0;
          const topLog = Math.min(cp.yHigh, cp.yLow) - padLog;
          const botLog = Math.max(cp.yHigh, cp.yLow) + padLog;
          const halfWLog = barWLog * 0.54 + padLog;

          if (cp.level) {
            hitEntries.push({
              kind: 'filled_rect',
              x1: cp.x - halfWLog,
              y1: topLog,
              x2: cp.x + halfWLog,
              y2: botLog,
              level: cp.level,
            });
          }

          const style = PATTERN_STYLE[cp.direction] || PATTERN_STYLE.neutral;
          const rectX = (cp.x - halfWLog) * hRatio;
          const rectW = halfWLog * 2 * hRatio;
          const rectY = topLog * vRatio;
          const rectH = Math.max(4 * vRatio, (botLog - topLog) * vRatio);

          ctx.save();
          ctx.globalAlpha = cp.isFocused ? 1.0 : cp.alpha;

          ctx.fillStyle = cp.isFocused ? style.fillFocused : style.fill;
          ctx.fillRect(rectX, rectY, rectW, rectH);

          ctx.strokeStyle = style.stroke;
          ctx.lineWidth = (cp.isFocused ? 2.0 : 1.2) * hRatio;
          ctx.strokeRect(rectX, rectY, rectW, rectH);

          // Small diamond marker ◆ at top (bear/neutral) or bottom (bull)
          const rDiamond = Math.max(2.6, Math.min(4.0, barWLog * 0.28)) * hRatio;
          const diamondY = style.diamondTop
            ? rectY - rDiamond - 3 * vRatio
            : rectY + rectH + rDiamond + 3 * vRatio;
          ctx.fillStyle = style.stroke;
          drawDiamond(ctx, cx, diamondY, rDiamond);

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
      this._candlePatterns = [];
      this._climaxLevels = [];
      this._allBars = [];
      this._currentTf = '1d';
      this._opts = {
        showClimax: true,
        showCandlePatterns: true,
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
      this._candlePatterns = (payload && payload.candle_patterns) || [];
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
      const showClimax = Boolean(this._opts.showClimax);
      const showPatterns = this._opts.showCandlePatterns !== false;
      if (!this._chart || !this._series || (!showClimax && !showPatterns)) {
        this._renderData = null;
        if (global.PAHitRegistry) global.PAHitRegistry.setEntries('climax', []);
        return;
      }

      const timeScale = this._chart.timeScale();
      const focusedIds = this._opts.focusedIds;

      let barWidth = 6;
      if (this._allBars.length >= 2) {
        const xA = timeScale.timeToCoordinate(this._allBars[this._allBars.length - 2].time);
        const xB = timeScale.timeToCoordinate(this._allBars[this._allBars.length - 1].time);
        if (xA !== null && xB !== null && xB > xA) {
          barWidth = Math.max(4, Math.min(20, (xB - xA) * 0.68));
        }
      }

      const barsOut = [];
      const climaxTimeSet = new Set();
      if (showClimax && this._currentTf === '1d') {
        for (const cb of this._climaxBars) {
          const x = timeScale.timeToCoordinate(cb.time);
          if (x === null) continue;
          const yOpen = this._series.priceToCoordinate(cb.open);
          const yHigh = this._series.priceToCoordinate(cb.high);
          const yLow = this._series.priceToCoordinate(cb.low);
          const yClose = this._series.priceToCoordinate(cb.close);
          if (yOpen === null || yHigh === null || yLow === null || yClose === null) continue;
          climaxTimeSet.add(String(cb.time));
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

      const patternsOut = [];
      if (showPatterns) {
        for (const cp of this._candlePatterns) {
          const x = timeScale.timeToCoordinate(cp.time);
          if (x === null) continue;
          const yHigh = this._series.priceToCoordinate(cp.high);
          const yLow = this._series.priceToCoordinate(cp.low);
          if (yHigh === null || yLow === null) continue;
          const direction = cp.direction === 'bull' || cp.direction === 'bear' ? cp.direction : 'neutral';
          const levelId = `candle_pattern_${cp.time}_${cp.pattern || direction}`;
          const isFocused = Boolean(focusedIds && focusedIds.has(levelId));
          const alpha = focusedIds && focusedIds.size > 0 ? (isFocused ? 1.0 : 0.25) : 1.0;
          patternsOut.push({
            x,
            yHigh,
            yLow,
            direction,
            hasClimaxOverlap: climaxTimeSet.has(String(cp.time)),
            isFocused,
            alpha,
            level: {
              id: levelId,
              timeframe: this._currentTf,
              type: 'candle_pattern',
              kind: 'candle_pattern',
              pattern: cp.pattern || '',
              label: cp.label || cp.pattern || '极端K线形态',
              direction,
              strength: cp.strength,
              wick_ratio: cp.wick_ratio,
              desc: cp.desc || '',
              price_ref: cp.close !== undefined ? cp.close : cp.high,
              high: cp.high,
              low: cp.low,
            },
          });
        }
      }

      this._renderData = {
        barWidth,
        bars: barsOut,
        patterns: patternsOut,
      };
    }

    paneViews() {
      return [this._paneView];
    }
  }

  global.ClimaxHighlighterPrimitive = ClimaxHighlighterPrimitive;
})(window);
