/**
 * climax_highlighter.js
 * Lightweight Charts v5 Canvas Primitive:
 * - Strictly 1d climax bars (>=3x MA20): gold highlight column + candle border + ratio badge
 * - Climax day closing price horizontal line + collision-free tag (>=20px spacing)
 * - Supports overlay onto 1h chart and focus/dim alpha control
 */
(function (global) {
  'use strict';

  class ClimaxHighlighterRenderer {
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

          const badgeTxt = `${Number(cb.ratio).toFixed(1)}x`;
          const fontSize = Math.round(9.5 * vRatio);
          ctx.font = `700 ${fontSize}px "Segoe UI", sans-serif`;
          const tw = ctx.measureText(badgeTxt).width + 6 * hRatio;
          const th = 13 * vRatio;
          const bx = Math.max(2 * hRatio, Math.min(width - tw - 2 * hRatio, cx - tw / 2));
          const by = Math.max(3 * vRatio, yHigh - th - 4 * vRatio);

          ctx.fillStyle = 'rgba(255, 160, 0, 0.94)';
          ctx.beginPath();
          ctx.roundRect ? ctx.roundRect(bx, by, tw, th, 2.5 * vRatio) : ctx.rect(bx, by, tw, th);
          ctx.fill();

          ctx.fillStyle = '#131722';
          ctx.textBaseline = 'middle';
          ctx.fillText(badgeTxt, bx + 3 * hRatio, by + th / 2);
          ctx.restore();
        }

        // 2. Climax closing price horizontal key lines
        for (const lv of data.lines) {
          const yPx = lv.y * vRatio;
          if (yPx < 0 || yPx > height) continue;

          ctx.save();
          ctx.globalAlpha = lv.alpha;
          ctx.strokeStyle = lv.isNear ? 'rgba(255, 202, 40, 0.96)' : 'rgba(255, 179, 0, 0.72)';
          ctx.lineWidth = (lv.isFocused ? 2.8 : lv.isNear ? 1.8 : 1.3) * vRatio;
          ctx.setLineDash([8 * hRatio, 3 * hRatio, 2 * hRatio, 3 * hRatio]);
          ctx.beginPath();
          ctx.moveTo(Math.max(0, lv.startX * hRatio), yPx);
          ctx.lineTo(width, yPx);
          ctx.stroke();
          ctx.setLineDash([]);

          if (lv.showTag) {
            const labelY = reg ? reg.allocateY(lv.y, 14, logicalH - 14, 22, lv.isFocused) : lv.y;
            if (labelY !== null) {
              const fontSize = Math.round(10.5 * vRatio);
              ctx.font = `700 ${fontSize}px "Segoe UI", "PingFang SC", sans-serif`;
              const padX = 6 * hRatio;
              const tagW = ctx.measureText(lv.tagText).width + padX * 2;
              const tagH = 16 * vRatio;
              const tagX = width - tagW - 18 * hRatio;
              const cy = labelY * vRatio;

              if (Math.abs(cy - yPx) > 2 * vRatio) {
                ctx.strokeStyle = 'rgba(255, 193, 7, 0.85)';
                ctx.lineWidth = 1 * vRatio;
                ctx.setLineDash([2 * hRatio, 2 * hRatio]);
                ctx.beginPath();
                ctx.moveTo(tagX - 12 * hRatio, yPx);
                ctx.lineTo(tagX, cy);
                ctx.stroke();
                ctx.setLineDash([]);
              }

              ctx.fillStyle = 'rgba(230, 145, 0, 0.94)';
              ctx.beginPath();
              ctx.roundRect ? ctx.roundRect(tagX, cy - tagH / 2, tagW, tagH, 3 * vRatio) : ctx.rect(tagX, cy - tagH / 2, tagW, tagH);
              ctx.fill();

              ctx.fillStyle = '#131722';
              ctx.textBaseline = 'middle';
              ctx.fillText(lv.tagText, tagX + padX, cy);
            }
          }
          ctx.restore();
        }

        ctx.restore();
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
        return;
      }

      const timeScale = this._chart.timeScale();
      const chartWidth = timeScale.width ? timeScale.width() : 900;
      const reg = global.PALabelRegistry;
      const viewMode = this._opts.viewMode || 'focus';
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
      if (!this._opts.onlyNear && this._currentTf === '1d') {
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
            ratio: cb.volume_ratio || 3.0,
          });
        }
      }

      const linesOut = [];
      for (const lv of this._climaxLevels) {
        if (this._opts.onlyNear && !lv.is_near_latest) continue;
        const y = this._series.priceToCoordinate(lv.price_ref);
        if (y === null) continue;
        const startX = reg ? reg.resolveTimeToX(timeScale, lv.start_ts || lv.bar_time, this._allBars, chartWidth) : 0;
        const isFocused = Boolean(focusedIds && focusedIds.has(lv.id));
        const alpha = reg ? reg.computeAlpha(lv.id, Boolean(lv.is_near_latest), focusedIds, viewMode) : 1.0;
        const showTag = isFocused || (viewMode === 'focus' ? Boolean(lv.is_near_latest) : viewMode === 'all');
        const interSuffix = lv.is_near_latest && lv.interaction_label ? ` · ${lv.interaction_label}` : '';
        linesOut.push({
          y,
          startX: startX !== null ? startX : 0,
          isNear: Boolean(lv.is_near_latest),
          isFocused,
          alpha,
          showTag,
          tagText: `[日] ${lv.label} ${Number(lv.price_ref).toFixed(3)}${interSuffix}`,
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
