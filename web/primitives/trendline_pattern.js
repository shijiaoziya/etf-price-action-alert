/**
 * trendline_pattern.js
 * Lightweight Charts v5 Canvas Primitive (pure geometry, zero permanent text):
 * - horizontal_sr / pattern_neckline / pattern_measured_move / pattern_top_bottom / fib_*
 * - ma_level (only near-price MA5/10/20/60/100/250; native tf uses local full-history SMA curve, higher tf uses bold line)
 * - trendline, patterns polyline, fib_leg, zigzag polyline
 * - Registers all lines/polylines/segments into PAHitRegistry for hover highlight & click popup
 */
(function (global) {
  'use strict';

  const MA_COLORS = {
    5: '#facc15',
    10: '#38bdf8',
    20: '#f97316',
    60: '#a855f7',
    100: '#2dd4bf',
    250: '#f43f5e',
  };

  function extractMaPeriod(lv) {
    if (!lv) return null;
    if (Number.isFinite(Number(lv.period))) return Number(lv.period);
    if (Number.isFinite(Number(lv.ma_period))) return Number(lv.ma_period);
    const tMatch = String(lv.type || '').match(/(\d+)/);
    if (tMatch) return Number(tMatch[1]);
    const lMatch = String(lv.label || '').match(/MA\s*(\d+)/i);
    if (lMatch) return Number(lMatch[1]);
    return null;
  }

  function computeSMAValues(bars, period) {
    const out = new Array(bars.length).fill(null);
    if (!bars || bars.length < period || period <= 0) return out;
    let sum = 0;
    for (let i = 0; i < bars.length; i++) {
      sum += Number(bars[i].close);
      if (i >= period) sum -= Number(bars[i - period].close);
      if (i >= period - 1) out[i] = sum / period;
    }
    return out;
  }

  function resolveVertexX(reg, timeScale, pt, bars, chartWidth, currentTf) {
    if (!pt) return null;
    if (currentTf !== '1w') {
      if (pt.exact_1d_time !== undefined && pt.exact_1d_time !== null) {
        const x = reg.resolveTimeToX(timeScale, pt.exact_1d_time, bars, chartWidth);
        if (x !== null) return x;
      }
      if (pt.exact_1d_ts !== undefined && pt.exact_1d_ts !== null) {
        const x = reg.resolveTimeToX(timeScale, pt.exact_1d_ts, bars, chartWidth);
        if (x !== null) return x;
      }
    }
    return reg.resolveTimeToX(timeScale, pt.ts || pt.time, bars, chartWidth);
  }

  function resolveVertexTs(reg, pt, currentTf) {
    if (!pt) return null;
    if (currentTf !== '1w') {
      if (pt.exact_1d_ts !== undefined && pt.exact_1d_ts !== null) return pt.exact_1d_ts;
      if (pt.exact_1d_time !== undefined && pt.exact_1d_time !== null) {
        const parsed = reg.parseTimeToTs(pt.exact_1d_time);
        if (parsed !== null) return parsed;
      }
    }
    return pt.ts || reg.parseTimeToTs(pt.time);
  }

  class TrendlinePatternRenderer {
    constructor(source) {
      this._source = source;
    }

    draw(target) {
      const data = this._source._renderData;
      const hitReg = global.PAHitRegistry;
      if (!data) {
        if (hitReg) hitReg.setEntries('tp', []);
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

        // 0. 250-bar calculation window start vertical marker (solid line, no text)
        if (data.calcStartX !== null && data.calcStartX >= 0 && data.calcStartX <= logicalW) {
          const sx = data.calcStartX * hRatio;
          ctx.save();
          ctx.strokeStyle = 'rgba(144, 164, 174, 0.18)';
          ctx.lineWidth = 1.0 * hRatio;
          ctx.setLineDash([]);
          ctx.beginPath();
          ctx.moveTo(sx, 0);
          ctx.lineTo(sx, height);
          ctx.stroke();
          ctx.restore();
        }

        // 1. ZigZag solid swing polylines (1w bold + 1d/1h finer, no H/L text)
        for (const zz of data.zigzags || []) {
          if (!zz.pts || zz.pts.length < 2) continue;
          ctx.save();
          ctx.globalAlpha = zz.alpha;
          ctx.strokeStyle = zz.strokeColor;
          ctx.lineWidth = zz.lineWidth * vRatio;
          ctx.setLineDash([]);
          ctx.beginPath();
          zz.pts.forEach((pt, idx) => {
            if (idx === 0) ctx.moveTo(pt.x * hRatio, pt.y * vRatio);
            else ctx.lineTo(pt.x * hRatio, pt.y * vRatio);
          });
          ctx.stroke();

          for (const pt of zz.pts) {
            ctx.fillStyle = pt.type === 'high' ? '#ef5350' : '#26a69a';
            ctx.beginPath();
            ctx.arc(pt.x * hRatio, pt.y * vRatio, zz.dotRadius * vRatio, 0, Math.PI * 2);
            ctx.fill();
          }
          ctx.restore();
        }

        // 2. Fib Leg diagonal dashed line
        for (const fl of data.fibLegs) {
          ctx.save();
          ctx.globalAlpha = fl.alpha;
          ctx.strokeStyle = 'rgba(255, 213, 79, 0.65)';
          ctx.lineWidth = (fl.tf === '1w' ? 2.0 : 1.2) * vRatio;
          ctx.setLineDash([5 * hRatio, 4 * hRatio]);
          ctx.beginPath();
          ctx.moveTo(fl.x1 * hRatio, fl.y1 * vRatio);
          ctx.lineTo(fl.x2 * hRatio, fl.y2 * vRatio);
          ctx.stroke();
          ctx.setLineDash([]);

          ctx.fillStyle = '#ffd54f';
          for (const pt of [{ x: fl.x1, y: fl.y1 }, { x: fl.x2, y: fl.y2 }]) {
            ctx.beginPath();
            ctx.arc(pt.x * hRatio, pt.y * vRatio, 3.0 * vRatio, 0, Math.PI * 2);
            ctx.fill();
          }
          ctx.restore();
        }

        // 3. Classic Patterns polyline (pure geometry, zero text)
        for (const pat of data.patterns) {
          if (pat.pts.length < 2) continue;
          ctx.save();
          ctx.globalAlpha = pat.alpha;
          const isBear = pat.bias === 'bearish';
          ctx.strokeStyle = isBear ? 'rgba(255, 112, 67, 0.85)' : 'rgba(38, 198, 218, 0.85)';
          ctx.lineWidth = (pat.tf === '1w' ? 2.4 : 1.5) * vRatio;
          ctx.beginPath();
          pat.pts.forEach((p, idx) => {
            if (idx === 0) ctx.moveTo(p.x * hRatio, p.y * vRatio);
            else ctx.lineTo(p.x * hRatio, p.y * vRatio);
          });
          ctx.stroke();

          ctx.fillStyle = isBear ? '#ff8a65' : '#4dd0e1';
          for (const p of pat.pts) {
            ctx.beginPath();
            ctx.arc(p.x * hRatio, p.y * vRatio, 2.8 * vRatio, 0, Math.PI * 2);
            ctx.fill();
          }
          ctx.restore();
        }

        // 4. Horizontal levels lines (pure geometry, zero text)
        for (const lv of data.hLines) {
          const yPx = lv.y * vRatio;
          if (yPx < 0 || yPx > height) continue;

          if (lv.level) {
            if (lv.pts && lv.pts.length >= 2) {
              hitEntries.push({ kind: 'polyline', pts: lv.pts, level: lv.level });
            } else {
              hitEntries.push({ kind: 'hline', y: lv.y, x1: 0, x2: logicalW, level: lv.level });
            }
          }

          ctx.save();
          ctx.globalAlpha = lv.alpha;
          ctx.strokeStyle = lv.strokeColor;
          ctx.lineWidth = (lv.isFocused ? Math.max(2.8, lv.lineWidth + 1.2) : lv.lineWidth) * vRatio;
          if (!lv.isFocused && lv.dash && lv.dash.length) {
            ctx.setLineDash(lv.dash.map((d) => d * hRatio));
          }
          ctx.beginPath();
          if (lv.pts && lv.pts.length >= 2) {
            lv.pts.forEach((p, idx) => {
              if (idx === 0) ctx.moveTo(p.x * hRatio, p.y * vRatio);
              else ctx.lineTo(p.x * hRatio, p.y * vRatio);
            });
          } else {
            ctx.moveTo(0, yPx);
            ctx.lineTo(width, yPx);
          }
          ctx.stroke();
          ctx.setLineDash([]);
          ctx.restore();
        }

        // 5. Multi-touch Trendlines (pure geometry, zero text)
        for (const tl of data.trendlines) {
          if (tl.pts.length < 2) continue;
          const pFirst = tl.pts[0];
          const pLast = tl.pts[tl.pts.length - 1];

          if (tl.level) {
            hitEntries.push({
              kind: 'segment',
              x1: pFirst.x,
              y1: pFirst.y,
              x2: pLast.x,
              y2: pLast.y,
              level: tl.level,
            });
          }

          ctx.save();
          ctx.globalAlpha = tl.alpha;
          const isUp = tl.direction === 'up';
          const lineColor = isUp ? '#26c6da' : '#ff7043';

          ctx.strokeStyle = lineColor;
          ctx.lineWidth = (tl.isFocused ? Math.max(3.0, tl.lineWidth + 1.2) : tl.lineWidth) * vRatio;
          ctx.beginPath();
          ctx.moveTo(pFirst.x * hRatio, pFirst.y * vRatio);
          ctx.lineTo(pLast.x * hRatio, pLast.y * vRatio);
          ctx.stroke();

          for (let i = 0; i < tl.pts.length - 1; i++) {
            const p = tl.pts[i];
            ctx.fillStyle = '#131722';
            ctx.beginPath();
            ctx.arc(p.x * hRatio, p.y * vRatio, 3.6 * vRatio, 0, Math.PI * 2);
            ctx.fill();

            ctx.strokeStyle = lineColor;
            ctx.lineWidth = 1.5 * vRatio;
            ctx.beginPath();
            ctx.arc(p.x * hRatio, p.y * vRatio, 3.6 * vRatio, 0, Math.PI * 2);
            ctx.stroke();
          }
          ctx.restore();
        }

        // 6. Near-price MA5/10/20/60/100/250 (smooth local SMA for native tf, bold line for higher tf)
        for (const ma of data.maLines) {
          ctx.save();
          ctx.globalAlpha = ma.alpha;
          ctx.strokeStyle = ma.color;
          ctx.lineWidth = (ma.isFocused ? Math.max(2.8, ma.lineWidth + 1.2) : ma.lineWidth) * vRatio;
          ctx.setLineDash([]);

          if (ma.pts && ma.pts.length >= 2) {
            if (ma.level) {
              hitEntries.push({ kind: 'polyline', pts: ma.pts, level: ma.level });
            }
            ctx.beginPath();
            ma.pts.forEach((p, idx) => {
              if (idx === 0) ctx.moveTo(p.x * hRatio, p.y * vRatio);
              else ctx.lineTo(p.x * hRatio, p.y * vRatio);
            });
            ctx.stroke();
          } else if (ma.y !== null && ma.y !== undefined) {
            const yPx = ma.y * vRatio;
            if (yPx >= 0 && yPx <= height) {
              if (ma.level) {
                hitEntries.push({ kind: 'hline', y: ma.y, x1: 0, x2: logicalW, level: ma.level });
              }
              ctx.beginPath();
              ctx.moveTo(0, yPx);
              ctx.lineTo(width, yPx);
              ctx.stroke();
            }
          }
          ctx.restore();
        }

        ctx.restore();
        if (hitReg) hitReg.setEntries('tp', hitEntries);
      });
    }
  }

  class TrendlinePatternPaneView {
    constructor(source) {
      this._source = source;
      this._renderer = new TrendlinePatternRenderer(source);
    }

    zOrder() {
      return 'normal';
    }

    renderer() {
      return this._renderer;
    }
  }

  class TrendlinePatternPrimitive {
    constructor() {
      this._chart = null;
      this._series = null;
      this._requestUpdate = null;
      this._paneView = new TrendlinePatternPaneView(this);
      this._keyLevels = [];
      this._patterns = [];
      this._fibLegs = [];
      this._zigzag = [];
      this._zigzags = [];
      this._calcWindowStart = null;
      this._bars = [];
      this._currentTf = '1d';
      this._opts = {
        showHsr: true,
        showTrendlines: true,
        showPatterns: true,
        showFib: true,
        showZigzag: true,
        showMaLevel: false,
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
      this._keyLevels = (payload && payload.key_levels) || [];
      this._patterns = (payload && payload.patterns) || [];
      this._fibLegs = (payload && payload.fib_legs) || (payload && payload.fib_leg ? [payload.fib_leg] : []);
      this._zigzag = (payload && payload.zigzag) || [];
      this._currentTf = (payload && payload.currentTf) || '1d';
      if (payload && Array.isArray(payload.zigzags)) {
        this._zigzags = payload.zigzags;
      } else if (this._zigzag.length > 0) {
        this._zigzags = [{ tf: this._currentTf, points: this._zigzag }];
      } else {
        this._zigzags = [];
      }
      this._calcWindowStart = (payload && (payload.calc_window_start_ts || payload.calc_window_start_time)) || null;
      this._bars = (payload && payload.bars) || [];
      if (options) {
        this._opts = Object.assign({}, this._opts, options);
      }
      if (this._requestUpdate) this._requestUpdate();
    }

    updateAllViews() {
      if (!this._chart || !this._series) {
        this._renderData = null;
        if (global.PAHitRegistry) global.PAHitRegistry.setEntries('tp', []);
        return;
      }
      const timeScale = this._chart.timeScale();
      const chartWidth = timeScale.width ? timeScale.width() : 900;
      const reg = global.PALabelRegistry;
      const hideFar = this._opts.farMode === 'hide';
      const focusedIds = this._opts.focusedIds;

      const calcStartX = this._calcWindowStart
        ? reg.resolveTimeToX(timeScale, this._calcWindowStart, this._bars, chartWidth)
        : null;

      // 1. ZigZag solid swing polylines (multi-timeframe: 1h -> 1d -> 1w)
      const zigzagsOut = [];
      if (this._opts.showZigzag && Array.isArray(this._zigzags)) {
        const orderRank = { '1h': 0, '1d': 1, '1w': 2 };
        const sortedSeries = this._zigzags.slice().sort(
          (a, b) => (orderRank[a.tf] || 0) - (orderRank[b.tf] || 0)
        );
        for (const series of sortedSeries) {
          if (!series || !Array.isArray(series.points)) continue;
          const pts = [];
          for (const z of series.points) {
            const x = resolveVertexX(reg, timeScale, z, this._bars, chartWidth, this._currentTf);
            const y = this._series.priceToCoordinate(z.price);
            if (x !== null && y !== null) {
              pts.push({ x, y, type: z.type });
            }
          }
          if (pts.length >= 2) {
            const tf = series.tf || this._currentTf;
            const isWeekly = tf === '1w';
            const isDaily = tf === '1d';
            zigzagsOut.push({
              tf,
              pts,
              lineWidth: isWeekly ? 2.2 : isDaily ? 1.2 : 1.0,
              alpha: isWeekly ? 0.60 : isDaily ? 0.42 : 0.34,
              strokeColor: isWeekly ? '#cbd5e1' : isDaily ? '#78909c' : '#64748b',
              dotRadius: isWeekly ? 3.0 : isDaily ? 2.2 : 1.8,
            });
          }
        }
      }

      const hLines = [];
      const trendlines = [];
      const patternsOut = [];
      const fibLegsOut = [];
      const maLines = [];

      const firstBar = this._bars.length > 0 ? this._bars[0] : null;
      const firstBarTs = firstBar ? reg.getBarTs(firstBar) : null;

      for (const lv of this._keyLevels) {
        const tf = lv.timeframe || '1d';
        const baseWidth = reg.tfLineWidth(tf);
        const isFocused = Boolean(focusedIds && focusedIds.has(lv.id));
        const alpha = reg.computeAlpha(lv.id, Boolean(lv.is_near_latest), focusedIds);

        // MA5/10/20/60/100/250: ONLY draw near-price MAs when showMaLevel is enabled
        if (lv.category === 'ma_level') {
          if (!this._opts.showMaLevel || !lv.is_near_latest) continue;
          const period = extractMaPeriod(lv);
          const maColor = MA_COLORS[period] || '#facc15';
          if (tf === this._currentTf && period && this._bars.length >= period) {
            const smaVals = computeSMAValues(this._bars, period);
            const pts = [];
            for (let i = 0; i < this._bars.length; i++) {
              if (smaVals[i] === null) continue;
              const x = timeScale.timeToCoordinate(this._bars[i].time);
              if (x === null || x < -20 || x > chartWidth + 20) continue;
              const y = this._series.priceToCoordinate(smaVals[i]);
              if (y !== null) pts.push({ x, y });
            }
            if (pts.length >= 2) {
              maLines.push({
                level: lv,
                pts,
                y: null,
                color: maColor,
                lineWidth: baseWidth,
                isFocused,
                alpha: 1.0,
              });
            }
          } else {
            const y = this._series.priceToCoordinate(lv.price_ref);
            if (y !== null) {
              maLines.push({
                level: lv,
                pts: null,
                y,
                color: maColor,
                lineWidth: isFocused ? baseWidth : 1.0,
                isFocused,
                alpha: isFocused ? 1.0 : 0.20,
              });
            }
          }
          continue;
        }

        if (hideFar && !lv.is_near_latest) continue;

        if (lv.type === 'horizontal_sr' && this._opts.showHsr) {
          const y = this._series.priceToCoordinate(lv.price_ref);
          if (y === null) continue;
          const isRes = lv.role === 'resistance';
          const isSup = lv.role === 'support';
          const color = isRes ? 'rgba(239, 83, 80, 0.90)' : isSup ? 'rgba(38, 166, 154, 0.90)' : 'rgba(66, 165, 245, 0.90)';
          hLines.push({
            level: lv,
            y,
            isFocused,
            alpha,
            strokeColor: color,
            lineWidth: baseWidth,
            dash: [],
          });
        } else if (lv.type === 'trendline' && this._opts.showTrendlines && Array.isArray(lv.points) && lv.points.length >= 2) {
          const rawPts = lv.points.map((pt) => ({
            raw: pt,
            ts: resolveVertexTs(reg, pt, this._currentTf),
            time: pt.time,
            price: Number(pt.price),
          }));
          const pts = [];
          if (firstBarTs !== null && rawPts[0].ts !== null && rawPts[0].ts < firstBarTs) {
            const lastRaw = rawPts[rawPts.length - 1];
            if (lastRaw.ts !== null && lastRaw.ts > firstBarTs) {
              const frac = (firstBarTs - rawPts[0].ts) / (lastRaw.ts - rawPts[0].ts);
              const interpPrice = rawPts[0].price + (lastRaw.price - rawPts[0].price) * frac;
              const x0 = reg.resolveTimeToX(timeScale, firstBar.time, this._bars, chartWidth);
              const y0 = this._series.priceToCoordinate(interpPrice);
              if (x0 !== null && y0 !== null) pts.push({ x: x0, y: y0 });
            }
          }
          for (const pt of rawPts) {
            if (firstBarTs !== null && pt.ts !== null && pt.ts < firstBarTs) continue;
            const x = resolveVertexX(reg, timeScale, pt.raw, this._bars, chartWidth, this._currentTf);
            const y = this._series.priceToCoordinate(pt.price);
            if (x !== null && y !== null) pts.push({ x, y });
          }
          if (pts.length >= 2) {
            trendlines.push({
              level: lv,
              direction: lv.direction || 'up',
              isNear: Boolean(lv.is_near_latest),
              isFocused,
              alpha,
              lineWidth: baseWidth,
              pts,
            });
          }
        } else if (
          this._opts.showPatterns &&
          (lv.type === 'pattern_neckline' || lv.type === 'pattern_measured_move' || lv.type === 'pattern_top_bottom')
        ) {
          const y = this._series.priceToCoordinate(lv.price_ref);
          if (y === null) continue;
          let pts = null;
          if (lv.type === 'pattern_neckline' && Array.isArray(lv.points)) {
            pts = [];
            for (const pt of lv.points) {
              const x = resolveVertexX(reg, timeScale, pt, this._bars, chartWidth, this._currentTf);
              const py = this._series.priceToCoordinate(pt.price);
              if (x !== null && py !== null) pts.push({ x, y: py });
            }
          }
          const isNeck = lv.type === 'pattern_neckline';
          const isMM = lv.type === 'pattern_measured_move';
          hLines.push({
            level: lv,
            y,
            isFocused,
            alpha,
            pts: pts && pts.length >= 2 ? pts : null,
            strokeColor: isNeck ? 'rgba(255, 167, 38, 0.95)' : isMM ? 'rgba(171, 71, 188, 0.90)' : 'rgba(144, 164, 174, 0.72)',
            lineWidth: isNeck ? Math.max(1.8, baseWidth) : baseWidth,
            dash: [],
          });
        } else if (
          this._opts.showFib &&
          (lv.type === 'fib_382' || lv.type === 'fib_500' || lv.type === 'fib_618')
        ) {
          const y = this._series.priceToCoordinate(lv.price_ref);
          if (y === null) continue;
          const colorMap = {
            fib_382: 'rgba(255, 213, 79, 0.80)',
            fib_500: 'rgba(255, 183, 77, 0.85)',
            fib_618: 'rgba(255, 138, 101, 0.90)',
          };
          hLines.push({
            level: lv,
            y,
            isFocused,
            alpha,
            strokeColor: colorMap[lv.type] || 'rgba(255, 213, 79, 0.8)',
            lineWidth: baseWidth,
            dash: [5, 4],
          });
        }
      }

      // 2. Classic pattern polylines
      if (this._opts.showPatterns && !hideFar) {
        for (const pat of this._patterns) {
          if (!Array.isArray(pat.points)) continue;
          const pts = [];
          for (const pt of pat.points) {
            const x = resolveVertexX(reg, timeScale, pt, this._bars, chartWidth, this._currentTf);
            const y = this._series.priceToCoordinate(pt.price);
            if (x !== null && y !== null) pts.push({ x, y });
          }
          if (pts.length >= 2) {
            patternsOut.push({
              tf: pat.timeframe || '1d',
              alpha: focusedIds && focusedIds.size > 0 ? 0.18 : 0.55,
              bias: pat.bias || 'bearish',
              pts,
            });
          }
        }
      }

      // 3. Fib Legs
      if (this._opts.showFib && !hideFar) {
        for (const fl of this._fibLegs) {
          if (!fl) continue;
          const startTarget = (this._currentTf !== '1w' && (fl.start_exact_1d_time || fl.start_exact_1d_ts)) || fl.start_ts || fl.start_time;
          const endTarget = (this._currentTf !== '1w' && (fl.end_exact_1d_time || fl.end_exact_1d_ts)) || fl.end_ts || fl.end_time;
          const x1 = reg.resolveTimeToX(timeScale, startTarget, this._bars, chartWidth);
          const x2 = reg.resolveTimeToX(timeScale, endTarget, this._bars, chartWidth);
          const y1 = this._series.priceToCoordinate(fl.start_price);
          const y2 = this._series.priceToCoordinate(fl.end_price);
          if (x1 !== null && x2 !== null && y1 !== null && y2 !== null) {
            fibLegsOut.push({
              tf: fl.timeframe || '1d',
              alpha: focusedIds && focusedIds.size > 0 ? 0.18 : 0.45,
              x1,
              y1,
              x2,
              y2,
            });
          }
        }
      }

      this._renderData = {
        calcStartX,
        zigzags: zigzagsOut,
        hLines,
        trendlines,
        patterns: patternsOut,
        fibLegs: fibLegsOut,
        maLines,
      };
    }

    paneViews() {
      return [this._paneView];
    }
  }

  global.TrendlinePatternPrimitive = TrendlinePatternPrimitive;
})(window);
