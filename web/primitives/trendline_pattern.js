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

  function resolveVertexInfo(reg, timeScale, pt, bars, chartWidth, currentTf, sourceTf, fallbackKind) {
    if (!pt) return null;
    if (
      currentTf === '1h' &&
      (sourceTf === '1d' || sourceTf === '1w' || typeof pt.exact_1d_time === 'string' || typeof pt.time === 'string')
    ) {
      const dateTarget =
        pt.exact_1d_time !== undefined && pt.exact_1d_time !== null
          ? pt.exact_1d_time
          : pt.time !== undefined && pt.time !== null
            ? pt.time
            : (pt.exact_1d_ts || pt.ts);
      const kind = pt.type || pt.touch_kind || pt.kind || fallbackKind || null;
      const hit = reg.resolveDailyPointToIntradayBar(bars, dateTarget, kind, Number(pt.price));
      if (hit) {
        return {
          x: reg.indexToX(timeScale, hit.index, bars),
          ts: hit.ts,
          time: hit.bar.time,
          barIndex: hit.index,
        };
      }
    }
    if (currentTf !== '1w') {
      if (pt.exact_1d_time !== undefined && pt.exact_1d_time !== null) {
        const x = reg.resolveTimeToX(timeScale, pt.exact_1d_time, bars, chartWidth);
        if (x !== null) {
          const ts =
            pt.exact_1d_ts !== undefined && pt.exact_1d_ts !== null
              ? pt.exact_1d_ts
              : reg.parseTimeToTs(pt.exact_1d_time);
          return { x, ts, time: pt.exact_1d_time, barIndex: null };
        }
      }
      if (pt.exact_1d_ts !== undefined && pt.exact_1d_ts !== null) {
        const x = reg.resolveTimeToX(timeScale, pt.exact_1d_ts, bars, chartWidth);
        if (x !== null) {
          return {
            x,
            ts: pt.exact_1d_ts,
            time: pt.exact_1d_time !== undefined && pt.exact_1d_time !== null ? pt.exact_1d_time : pt.time,
            barIndex: null,
          };
        }
      }
    }
    const target = pt.time !== undefined && pt.time !== null ? pt.time : pt.ts;
    const x = reg.resolveTimeToX(timeScale, target, bars, chartWidth);
    if (x === null) return null;
    return {
      x,
      ts: pt.ts || reg.parseTimeToTs(pt.time),
      time: pt.time,
      barIndex: null,
    };
  }

  function resolveVertexX(reg, timeScale, pt, bars, chartWidth, currentTf, sourceTf, fallbackKind) {
    const info = resolveVertexInfo(reg, timeScale, pt, bars, chartWidth, currentTf, sourceTf, fallbackKind);
    return info ? info.x : null;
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

          if (Array.isArray(zz.segments)) {
            for (const seg of zz.segments) {
              if (seg.level) {
                hitEntries.push({
                  kind: 'segment',
                  x1: seg.p1.x,
                  y1: seg.p1.y,
                  x2: seg.p2.x,
                  y2: seg.p2.y,
                  level: seg.level,
                });
              }
              if (seg.isFocused) {
                ctx.save();
                ctx.globalAlpha = 1.0;
                ctx.strokeStyle = seg.isSelected ? '#ffd54f' : '#f8fafc';
                ctx.lineWidth = (zz.lineWidth + 1.4) * vRatio;
                ctx.setLineDash([]);
                ctx.beginPath();
                ctx.moveTo(seg.p1.x * hRatio, seg.p1.y * vRatio);
                ctx.lineTo(seg.p2.x * hRatio, seg.p2.y * vRatio);
                ctx.stroke();
                ctx.restore();
              }
            }
          }

          for (const pt of zz.pts) {
            ctx.fillStyle = pt.type === 'high' ? '#ef5350' : '#26a69a';
            ctx.beginPath();
            ctx.arc(pt.x * hRatio, pt.y * vRatio, zz.dotRadius * vRatio, 0, Math.PI * 2);
            ctx.fill();
          }
          ctx.restore();
        }

        // 1b. Selected ZigZag leg temporary Fibonacci retracements (0.382 / 0.500 / 0.618)
        for (const lf of data.legFibs || []) {
          const yPx = lf.y * vRatio;
          if (yPx < 0 || yPx > height) continue;
          const startXLog = Math.max(0, lf.startX);
          if (lf.level) {
            hitEntries.push({
              kind: 'hline',
              y: lf.y,
              x1: startXLog,
              x2: logicalW,
              level: lf.level,
            });
          }
          ctx.save();
          ctx.globalAlpha = lf.isFocused ? 1.0 : 0.88;
          ctx.strokeStyle = lf.color;
          ctx.lineWidth = (lf.isFocused ? 2.6 : 1.5) * vRatio;
          ctx.setLineDash([6 * hRatio, 4 * hRatio]);
          ctx.beginPath();
          ctx.moveTo(startXLog * hRatio, yPx);
          ctx.lineTo(width, yPx);
          ctx.stroke();
          ctx.setLineDash([]);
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

        // 3. Classic Patterns polyline (active latest pattern highlighted directly on top of ZigZag, zero text)
        for (const pat of data.patterns) {
          if (pat.pts.length < 2) continue;
          ctx.save();
          ctx.globalAlpha = pat.alpha;
          const isBear = pat.bias === 'bearish';
          const patColor = isBear ? '#ff5252' : '#00e5ff';
          const isWeeklyOverlay = pat.tf === '1w' && pat.currentTf !== '1w';
          ctx.strokeStyle = patColor;
          ctx.lineWidth = (isWeeklyOverlay ? 3.4 : 2.8) * vRatio;
          ctx.setLineDash([]);
          ctx.beginPath();
          pat.pts.forEach((p, idx) => {
            if (idx === 0) ctx.moveTo(p.x * hRatio, p.y * vRatio);
            else ctx.lineTo(p.x * hRatio, p.y * vRatio);
          });
          ctx.stroke();

          ctx.fillStyle = patColor;
          const dotR = (isWeeklyOverlay ? 4.8 : 4.0) * vRatio;
          for (const p of pat.pts) {
            ctx.beginPath();
            ctx.arc(p.x * hRatio, p.y * vRatio, dotR, 0, Math.PI * 2);
            ctx.fill();
          }
          ctx.restore();
        }

        // 4. Horizontal levels lines (pure geometry, zero text)
        for (const lv of data.hLines) {
          const yPx = lv.y * vRatio;
          if (yPx < 0 || yPx > height) continue;

          const startXLog = lv.xStart !== undefined && lv.xStart !== null ? Math.max(0, lv.xStart) : 0;

          if (lv.level) {
            if (lv.pts && lv.pts.length >= 2) {
              hitEntries.push({ kind: 'polyline', pts: lv.pts, level: lv.level });
            } else if (startXLog < logicalW) {
              hitEntries.push({ kind: 'hline', y: lv.y, x1: startXLog, x2: logicalW, level: lv.level });
            }
          }

          if (!(lv.pts && lv.pts.length >= 2) && startXLog >= logicalW) continue;

          if (lv.bandYHigh !== null && lv.bandYHigh !== undefined && lv.bandYLow !== null && lv.bandYLow !== undefined) {
            const bandTop = Math.min(lv.bandYHigh, lv.bandYLow) * vRatio;
            const bandH = Math.max(1, Math.abs(lv.bandYLow - lv.bandYHigh) * vRatio);
            const bandX = startXLog * hRatio;
            const bandW = Math.max(0, width - bandX);
            if (bandW > 0) {
              ctx.save();
              ctx.globalAlpha = (lv.isFocused ? 0.16 : 0.08) * lv.alpha;
              ctx.fillStyle = lv.bandColor || lv.strokeColor;
              ctx.fillRect(bandX, bandTop, bandW, bandH);
              ctx.restore();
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
            ctx.moveTo(startXLog * hRatio, yPx);
            ctx.lineTo(width, yPx);
          }
          ctx.stroke();
          ctx.setLineDash([]);

          if (lv.touchPts && lv.touchPts.length > 0) {
            const dotR = (lv.isFocused ? 4.2 : 3.3) * vRatio;
            for (const p of lv.touchPts) {
              if (p.x < -8 || p.x > logicalW + 8) continue;
              ctx.fillStyle = '#131722';
              ctx.beginPath();
              ctx.arc(p.x * hRatio, p.y * vRatio, dotR, 0, Math.PI * 2);
              ctx.fill();

              ctx.strokeStyle = lv.strokeColor;
              ctx.lineWidth = (lv.isFocused ? 1.8 : 1.5) * vRatio;
              ctx.beginPath();
              ctx.arc(p.x * hRatio, p.y * vRatio, dotR, 0, Math.PI * 2);
              ctx.stroke();
            }
          }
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
        selectedLeg: null,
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

      const firstBar = this._bars.length > 0 ? this._bars[0] : null;
      const firstBarTs = firstBar ? reg.getBarTs(firstBar) : null;

      // 1. ZigZag solid swing polylines (multi-timeframe: 1h -> 1d -> 1w)
      const zigzagsOut = [];
      const selectedLeg = this._opts.selectedLeg || null;
      if (this._opts.showZigzag && Array.isArray(this._zigzags)) {
        const orderRank = { '1h': 0, '1d': 1, '1w': 2 };
        const sortedSeries = this._zigzags.slice().sort(
          (a, b) => (orderRank[a.tf] || 0) - (orderRank[b.tf] || 0)
        );
        for (const series of sortedSeries) {
          if (!series || !Array.isArray(series.points)) continue;
          const tf = series.tf || this._currentTf;
          let rawPoints = series.points;
          if (this._currentTf === '1h' && (tf === '1d' || tf === '1w') && firstBarTs !== null) {
            let firstInRangeIdx = -1;
            for (let i = 0; i < rawPoints.length; i++) {
              const pTs = resolveVertexTs(reg, rawPoints[i], this._currentTf);
              if (pTs !== null && pTs >= firstBarTs) {
                firstInRangeIdx = i;
                break;
              }
            }
            if (firstInRangeIdx < 0) {
              rawPoints = [];
            } else if (firstInRangeIdx > 0) {
              rawPoints = rawPoints.slice(firstInRangeIdx - 1);
            }
          }
          if (rawPoints.length < 2) continue;

          const pts = [];
          for (const z of rawPoints) {
            const vInfo = resolveVertexInfo(reg, timeScale, z, this._bars, chartWidth, this._currentTf, tf, z.type);
            const y = this._series.priceToCoordinate(z.price);
            if (vInfo && vInfo.x !== null && y !== null) {
              const ts = vInfo.ts !== null && vInfo.ts !== undefined ? vInfo.ts : resolveVertexTs(reg, z, this._currentTf);
              const time =
                vInfo.time !== undefined && vInfo.time !== null
                  ? vInfo.time
                  : this._currentTf !== '1w' && z.exact_1d_time
                    ? z.exact_1d_time
                    : z.time;
              pts.push({ x: vInfo.x, y, type: z.type, ts, time, price: Number(z.price) });
            }
          }
          if (pts.length >= 2) {
            const isWeekly = tf === '1w';
            const isDaily = tf === '1d';
            const segments = [];
            for (let i = 0; i < pts.length - 1; i++) {
              const p1 = pts[i];
              const p2 = pts[i + 1];
              const segId = `zz_${tf}_${i}_${p1.ts || p1.time}_${p2.ts || p2.time}`;
              const isSelected = Boolean(selectedLeg && selectedLeg.id === segId);
              const isHovered = Boolean(focusedIds && focusedIds.has(segId));
              const startTs = Math.min(p1.ts || 0, p2.ts || 0);
              const endTs = Math.max(p1.ts || 0, p2.ts || 0);
              segments.push({
                id: segId,
                p1,
                p2,
                isSelected,
                isFocused: isSelected || isHovered,
                level: {
                  id: segId,
                  kind: 'zigzag_leg',
                  timeframe: tf,
                  startTime: p1.time,
                  endTime: p2.time,
                  startTs,
                  endTs,
                  startPrice: p1.price,
                  endPrice: p2.price,
                },
              });
            }
            zigzagsOut.push({
              tf,
              pts,
              segments,
              lineWidth: isWeekly ? 2.0 : isDaily ? 1.2 : 1.0,
              alpha: isWeekly ? 0.28 : isDaily ? 0.22 : 0.18,
              strokeColor: isWeekly ? '#cbd5e1' : isDaily ? '#94a3b8' : '#64748b',
              dotRadius: isWeekly ? 2.6 : isDaily ? 2.0 : 1.6,
            });
          }
        }
      }

      // 1b. Selected ZigZag leg Fibonacci retracements (0.382 / 0.500 / 0.618)
      const legFibsOut = [];
      if (selectedLeg && Number.isFinite(selectedLeg.startPrice) && Number.isFinite(selectedLeg.endPrice)) {
        const lo = Math.min(selectedLeg.startPrice, selectedLeg.endPrice);
        const hi = Math.max(selectedLeg.startPrice, selectedLeg.endPrice);
        const diff = hi - lo;
        if (diff > 0) {
          const isUp = selectedLeg.endPrice >= selectedLeg.startPrice;
          const xStart1 = reg.resolveTimeToX(timeScale, selectedLeg.startTime || selectedLeg.startTs, this._bars, chartWidth);
          const xStart2 = reg.resolveTimeToX(timeScale, selectedLeg.endTime || selectedLeg.endTs, this._bars, chartWidth);
          let startX = 0;
          if (xStart1 !== null && xStart2 !== null) startX = Math.min(xStart1, xStart2);
          else if (xStart1 !== null) startX = xStart1;
          else if (xStart2 !== null) startX = xStart2;

          const ratios = [
            { key: '382', ratio: 0.382, label: '0.382', color: 'rgba(255, 213, 79, 0.88)' },
            { key: '500', ratio: 0.500, label: '0.500', color: 'rgba(255, 183, 77, 0.92)' },
            { key: '618', ratio: 0.618, label: '0.618', color: 'rgba(255, 138, 101, 0.95)' },
          ];
          for (const r of ratios) {
            const price = isUp ? (hi - r.ratio * diff) : (lo + r.ratio * diff);
            const y = this._series.priceToCoordinate(price);
            if (y === null) continue;
            const fid = `leg_fib_${selectedLeg.id}_${r.key}`;
            legFibsOut.push({
              y,
              startX,
              color: r.color,
              isFocused: Boolean(focusedIds && focusedIds.has(fid)),
              level: {
                id: fid,
                timeframe: selectedLeg.timeframe,
                type: `fib_${r.key}`,
                kind: 'line',
                label: `波段 Fib ${r.label}`,
                price_ref: Number(price.toFixed(4)),
              },
            });
          }
        }
      }

      const hLines = [];
      const trendlines = [];
      const patternsOut = [];
      const fibLegsOut = [];
      const maLines = [];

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
          const bandColor = isRes ? 'rgb(239, 83, 80)' : isSup ? 'rgb(38, 166, 154)' : 'rgb(66, 165, 245)';

          const touchPts = [];
          if (Array.isArray(lv.points)) {
            for (const pt of lv.points) {
              const px = resolveVertexX(reg, timeScale, pt, this._bars, chartWidth, this._currentTf, lv.timeframe, pt.touch_kind);
              const ptPrice = pt && pt.price !== undefined && pt.price !== null ? Number(pt.price) : NaN;
              const py = Number.isFinite(ptPrice) ? this._series.priceToCoordinate(ptPrice) : y;
              if (px !== null && py !== null) {
                touchPts.push({ x: px, y: py });
              }
            }
          }

          let xStart = 0;
          if (touchPts.length > 0) {
            xStart = touchPts[0].x;
          } else {
            const startTarget =
              lv.start_ts !== undefined && lv.start_ts !== null
                ? lv.start_ts
                : lv.start_time !== undefined && lv.start_time !== null
                  ? lv.start_time
                  : null;
            if (startTarget !== null) {
              const sx = reg.resolveTimeToX(timeScale, startTarget, this._bars, chartWidth);
              if (sx !== null) xStart = sx;
            }
          }

          let bandYHigh = null;
          let bandYLow = null;
          if (
            lv.subtype === 'multi_touch_sr' &&
            Number.isFinite(Number(lv.price_high)) &&
            Number.isFinite(Number(lv.price_low)) &&
            Number(lv.price_high) > Number(lv.price_low)
          ) {
            const yh = this._series.priceToCoordinate(Number(lv.price_high));
            const yl = this._series.priceToCoordinate(Number(lv.price_low));
            if (yh !== null && yl !== null) {
              bandYHigh = yh;
              bandYLow = yl;
            }
          }

          hLines.push({
            level: lv,
            y,
            xStart,
            touchPts,
            bandYHigh,
            bandYLow,
            bandColor,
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
            const x = resolveVertexX(
              reg,
              timeScale,
              pt.raw,
              this._bars,
              chartWidth,
              this._currentTf,
              lv.timeframe,
              lv.direction === 'down' ? 'high' : 'low'
            );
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
              const x = resolveVertexX(
                reg,
                timeScale,
                pt,
                this._bars,
                chartWidth,
                this._currentTf,
                lv.timeframe,
                lv.bias === 'bearish' ? 'low' : 'high'
              );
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

      // 2. Classic pattern polylines (latest 1 active pattern per timeframe)
      if (this._opts.showPatterns && !hideFar) {
        const latestByTf = new Map();
        for (const pat of this._patterns) {
          if (!pat || !Array.isArray(pat.points) || pat.points.length < 2) continue;
          latestByTf.set(pat.timeframe || '1d', pat);
        }
        for (const pat of latestByTf.values()) {
          const pts = [];
          for (const pt of pat.points) {
            const x = resolveVertexX(
              reg,
              timeScale,
              pt,
              this._bars,
              chartWidth,
              this._currentTf,
              pat.timeframe,
              pt.type || pt.kind || (pat.bias === 'bearish' ? 'high' : 'low')
            );
            const y = this._series.priceToCoordinate(pt.price);
            if (x !== null && y !== null) pts.push({ x, y });
          }
          if (pts.length >= 2) {
            patternsOut.push({
              tf: pat.timeframe || '1d',
              currentTf: this._currentTf,
              alpha: focusedIds && focusedIds.size > 0 ? 0.35 : 1.0,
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
          const startTarget = (this._currentTf !== '1w' && (fl.start_exact_1d_time || fl.start_exact_1d_ts)) || fl.start_time || fl.start_ts;
          const endTarget = (this._currentTf !== '1w' && (fl.end_exact_1d_time || fl.end_exact_1d_ts)) || fl.end_time || fl.end_ts;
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
        legFibs: legFibsOut,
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
