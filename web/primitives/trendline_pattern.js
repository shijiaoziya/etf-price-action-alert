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

  const INVALIDATED_COLOR = '#94a3b8';
  const INVALIDATED_DASH = [4, 4];
  const INVALIDATED_ALPHA_DEFAULT = 0.16;
  const INVALIDATED_ALPHA_FOCUSED = 0.68;

  function isItemInvalidated(item, patKey, invalidatedPatternIds) {
    if (!item) return false;
    if (item.invalidated === true) return true;
    if (item.id && invalidatedPatternIds.has(item.id)) return true;
    if (item.pattern_id && invalidatedPatternIds.has(item.pattern_id)) return true;
    if (patKey && invalidatedPatternIds.has(patKey)) return true;
    return false;
  }

  function computeInvalidatedAlpha(isPatFocused, catalogDimAll) {
    if (catalogDimAll) {
      return isPatFocused ? INVALIDATED_ALPHA_FOCUSED : 0.07;
    }
    return isPatFocused ? INVALIDATED_ALPHA_FOCUSED : INVALIDATED_ALPHA_DEFAULT;
  }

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
      (sourceTf === '1d' || sourceTf === '1w' || sourceTf === '1M' || typeof pt.exact_1d_time === 'string' || typeof pt.time === 'string')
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
    if (currentTf !== '1M' && (currentTf !== '1w' || sourceTf === '1M')) {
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
    if (currentTf !== '1w' && currentTf !== '1M') {
      if (pt.exact_1d_ts !== undefined && pt.exact_1d_ts !== null) return pt.exact_1d_ts;
      if (pt.exact_1d_time !== undefined && pt.exact_1d_time !== null) {
        const parsed = reg.parseTimeToTs(pt.exact_1d_time);
        if (parsed !== null) return parsed;
      }
    }
    return pt.ts || reg.parseTimeToTs(pt.time);
  }

  function extractPatternKey(id, explicitPatternId) {
    if (explicitPatternId) return explicitPatternId;
    const m = /^(.+)_pat_(?:tb|neck|mm|origin|upper|lower)_(\d+)$/.exec(String(id || ''));
    return m ? `${m[1]}_pattern_${m[2]}` : null;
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
                ctx.lineWidth = (zz.lineWidth + 0.8) * vRatio;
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
            ctx.fillStyle = pt.type === 'high' ? '#fde047' : '#7dd3fc';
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
          ctx.lineWidth = (lf.isFocused ? 1.7 : 1.0) * vRatio;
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
          ctx.strokeStyle = 'rgba(251, 191, 36, 0.65)';
          ctx.lineWidth = (fl.tf === '1w' ? 1.45 : 1.0) * vRatio;
          ctx.setLineDash([5 * hRatio, 4 * hRatio]);
          ctx.beginPath();
          ctx.moveTo(fl.x1 * hRatio, fl.y1 * vRatio);
          ctx.lineTo(fl.x2 * hRatio, fl.y2 * vRatio);
          ctx.stroke();
          ctx.setLineDash([]);

          ctx.fillStyle = '#fbbf24';
          for (const pt of [{ x: fl.x1, y: fl.y1 }, { x: fl.x2, y: fl.y2 }]) {
            ctx.beginPath();
            ctx.arc(pt.x * hRatio, pt.y * vRatio, 2.2 * vRatio, 0, Math.PI * 2);
            ctx.fill();
          }
          ctx.restore();
        }

        // 3. Classic Patterns polyline (active latest pattern highlighted directly on top of ZigZag, zero text)
        for (const pat of data.patterns) {
          if (pat.pts.length < 2) continue;
          if (pat.id) {
            hitEntries.push({
              kind: 'polyline',
              pts: pat.pts,
              level: {
                id: pat.id,
                pattern_id: pat.id,
                timeframe: pat.tf,
                type: 'pattern_structure',
                label: pat.label,
                price_ref: pat.top_bottom_price,
                invalidated: Boolean(pat.invalidated),
              },
            });
          }
          ctx.save();
          ctx.globalAlpha = pat.alpha;
          const isBear = pat.bias === 'bearish';
          const isInv = Boolean(pat.invalidated);
          const patColor = isInv ? INVALIDATED_COLOR : (isBear ? '#e879f9' : '#7dd3fc');
          const isWeeklyOverlay = pat.tf === '1w' && pat.currentTf !== '1w';
          ctx.strokeStyle = patColor;
          ctx.lineWidth = (isInv ? (pat.isFocused ? 1.2 : 0.95) : (pat.isFocused ? (isWeeklyOverlay ? 2.4 : 2.0) : (isWeeklyOverlay ? 1.8 : 1.35))) * vRatio;
          ctx.setLineDash(isInv ? INVALIDATED_DASH.map((d) => d * hRatio) : []);
          ctx.beginPath();
          pat.pts.forEach((p, idx) => {
            if (idx === 0) ctx.moveTo(p.x * hRatio, p.y * vRatio);
            else ctx.lineTo(p.x * hRatio, p.y * vRatio);
          });
          ctx.stroke();

          ctx.fillStyle = patColor;
          const dotR = (isInv ? (pat.isFocused ? 2.4 : 1.8) : (pat.isFocused ? 3.2 : 2.2)) * vRatio;
          for (const p of pat.pts) {
            ctx.beginPath();
            ctx.arc(p.x * hRatio, p.y * vRatio, dotR, 0, Math.PI * 2);
            ctx.fill();
          }
          ctx.restore();
        }

        // 3b. Triangles / Wedges / Channels dual-boundary structures (hairline + faint fill + touch circles)
        for (const gp of data.geoPatterns || []) {
          const hasUpper = gp.upperPts && gp.upperPts.length >= 2;
          const hasLower = gp.lowerPts && gp.lowerPts.length >= 2;
          if (!hasUpper && !hasLower) continue;

          const levelMeta = {
            id: gp.id,
            pattern_id: gp.id,
            timeframe: gp.tf,
            type: gp.pattern_type || gp.geometry_kind,
            label: gp.displayLabel,
            status: gp.status,
            bias: gp.bias,
            price_ref: gp.price_ref,
            invalidated: Boolean(gp.invalidated),
          };
          if (gp.id) {
            if (hasUpper) hitEntries.push({ kind: 'polyline', pts: gp.upperPts, level: levelMeta });
            if (hasLower) hitEntries.push({ kind: 'polyline', pts: gp.lowerPts, level: levelMeta });
          }

          const isBear = gp.bias === 'bearish';
          const isChannel = gp.geometry_kind === 'channel';
          const isInv = Boolean(gp.invalidated);
          const strokeColor = isInv ? INVALIDATED_COLOR : (isBear ? '#e879f9' : (isChannel ? '#93c5fd' : '#7dd3fc'));
          const fillRgb = isInv ? '148, 163, 184' : (isBear ? '232, 121, 249' : (isChannel ? '147, 197, 253' : '125, 211, 252'));

          ctx.save();
          if (hasUpper && hasLower) {
            const poly = gp.upperPts.concat(gp.lowerPts.slice().reverse());
            const fillAlpha = isInv ? (gp.isFocused ? 0.06 : 0.02 * gp.alpha) : (gp.isFocused ? 0.12 : 0.04 * gp.alpha);
            ctx.fillStyle = `rgba(${fillRgb}, ${fillAlpha})`;
            ctx.beginPath();
            poly.forEach((p, idx) => {
              if (idx === 0) ctx.moveTo(p.x * hRatio, p.y * vRatio);
              else ctx.lineTo(p.x * hRatio, p.y * vRatio);
            });
            ctx.closePath();
            ctx.fill();
          }

          ctx.globalAlpha = gp.alpha;
          const gpLineWidth = isInv ? (gp.isFocused ? 1.2 : 0.95) : (gp.isFocused ? gp.lineWidth + 0.8 : gp.lineWidth);
          const gpDash = isInv ? INVALIDATED_DASH.map((d) => d * hRatio) : [];

          for (const boundary of [gp.upperPts, gp.lowerPts]) {
            if (!boundary || boundary.length < 2) continue;
            ctx.strokeStyle = strokeColor;
            ctx.lineWidth = gpLineWidth * vRatio;
            ctx.setLineDash(gpDash);
            ctx.beginPath();
            boundary.forEach((p, idx) => {
              if (idx === 0) ctx.moveTo(p.x * hRatio, p.y * vRatio);
              else ctx.lineTo(p.x * hRatio, p.y * vRatio);
            });
            ctx.stroke();

            ctx.setLineDash([]);
            for (const p of boundary) {
              if (p.isProjected || p.x < -8 || p.x > logicalW + 8) continue;
              ctx.fillStyle = '#131722';
              ctx.beginPath();
              ctx.arc(p.x * hRatio, p.y * vRatio, 2.6 * vRatio, 0, Math.PI * 2);
              ctx.fill();

              ctx.strokeStyle = strokeColor;
              ctx.lineWidth = (isInv ? (gp.isFocused ? 1.2 : 0.95) : (gp.isFocused ? 1.4 : 1.0)) * vRatio;
              ctx.beginPath();
              ctx.arc(p.x * hRatio, p.y * vRatio, 2.6 * vRatio, 0, Math.PI * 2);
              ctx.stroke();
            }
          }
          ctx.restore();
        }

        // 3c. Rounding Top / Bottom parabolic curve structures (hairline + faint fill to neckline)
        for (const rp of data.roundingPatterns || []) {
          if (!rp.curvePts || rp.curvePts.length < 2) continue;
          if (rp.id) {
            hitEntries.push({
              kind: 'polyline',
              pts: rp.curvePts,
              level: {
                id: rp.id,
                pattern_id: rp.id,
                timeframe: rp.tf,
                type: rp.pattern_type,
                label: rp.displayLabel,
                status: rp.status,
                bias: rp.bias,
                price_ref: rp.price_ref,
                invalidated: Boolean(rp.invalidated),
              },
            });
          }

          const isBear = rp.bias === 'bearish';
          const isInv = Boolean(rp.invalidated);
          const strokeColor = isInv ? INVALIDATED_COLOR : (isBear ? '#e879f9' : '#7dd3fc');
          const fillRgb = isInv ? '148, 163, 184' : (isBear ? '232, 121, 249' : '125, 211, 252');
          const neckYLog = rp.neckY !== null && rp.neckY !== undefined ? rp.neckY : rp.curvePts[0].y;

          ctx.save();
          const fillAlpha = isInv ? (rp.isFocused ? 0.06 : 0.02 * rp.alpha) : (rp.isFocused ? 0.12 : 0.04 * rp.alpha);
          ctx.fillStyle = `rgba(${fillRgb}, ${fillAlpha})`;
          ctx.beginPath();
          rp.curvePts.forEach((p, idx) => {
            if (idx === 0) ctx.moveTo(p.x * hRatio, p.y * vRatio);
            else ctx.lineTo(p.x * hRatio, p.y * vRatio);
          });
          ctx.lineTo(rp.curvePts[rp.curvePts.length - 1].x * hRatio, neckYLog * vRatio);
          ctx.lineTo(rp.curvePts[0].x * hRatio, neckYLog * vRatio);
          ctx.closePath();
          ctx.fill();

          ctx.globalAlpha = rp.alpha;
          ctx.strokeStyle = strokeColor;
          ctx.lineWidth = (isInv ? (rp.isFocused ? 1.2 : 0.95) : (rp.isFocused ? rp.lineWidth + 0.8 : rp.lineWidth)) * vRatio;
          ctx.lineJoin = 'round';
          ctx.lineCap = 'round';
          ctx.setLineDash(isInv ? INVALIDATED_DASH.map((d) => d * hRatio) : []);
          ctx.beginPath();
          ctx.moveTo(rp.curvePts[0].x * hRatio, rp.curvePts[0].y * vRatio);
          for (let i = 1; i < rp.curvePts.length - 1; i++) {
            const xc = ((rp.curvePts[i].x + rp.curvePts[i + 1].x) * 0.5) * hRatio;
            const yc = ((rp.curvePts[i].y + rp.curvePts[i + 1].y) * 0.5) * vRatio;
            ctx.quadraticCurveTo(rp.curvePts[i].x * hRatio, rp.curvePts[i].y * vRatio, xc, yc);
          }
          const lastP = rp.curvePts[rp.curvePts.length - 1];
          ctx.lineTo(lastP.x * hRatio, lastP.y * vRatio);
          ctx.stroke();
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
              ctx.globalAlpha = (lv.isFocused ? 0.13 : 0.05) * lv.alpha;
              ctx.fillStyle = lv.bandColor || lv.strokeColor;
              ctx.fillRect(bandX, bandTop, bandW, bandH);
              ctx.restore();
            }
          }

          ctx.save();
          ctx.globalAlpha = lv.alpha;
          ctx.strokeStyle = lv.strokeColor;
          ctx.lineWidth = (lv.isFocused ? (lv.focusedLineWidth || (lv.lineWidth + 0.7)) : lv.lineWidth) * vRatio;
          if ((lv.isInvalidated || !lv.isFocused) && lv.dash && lv.dash.length) {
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
            const dotR = (lv.touchDotR !== undefined ? lv.touchDotR : 2.8) * vRatio;
            for (const p of lv.touchPts) {
              if (p.x < -8 || p.x > logicalW + 8) continue;
              ctx.fillStyle = '#131722';
              ctx.beginPath();
              ctx.arc(p.x * hRatio, p.y * vRatio, dotR, 0, Math.PI * 2);
              ctx.fill();

              ctx.strokeStyle = lv.strokeColor;
              ctx.lineWidth = (lv.isInvalidated ? (lv.isFocused ? 1.2 : 0.95) : (lv.isFocused ? 1.4 : 1.0)) * vRatio;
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
          const lineColor = isUp ? '#60a5fa' : '#f59e0b';

          ctx.strokeStyle = lineColor;
          ctx.lineWidth = (tl.isFocused ? tl.lineWidth + 0.75 : tl.lineWidth) * vRatio;
          ctx.beginPath();
          ctx.moveTo(pFirst.x * hRatio, pFirst.y * vRatio);
          ctx.lineTo(pLast.x * hRatio, pLast.y * vRatio);
          ctx.stroke();

          for (let i = 0; i < tl.pts.length - 1; i++) {
            const p = tl.pts[i];
            ctx.fillStyle = '#131722';
            ctx.beginPath();
            ctx.arc(p.x * hRatio, p.y * vRatio, 2.8 * vRatio, 0, Math.PI * 2);
            ctx.fill();

            ctx.strokeStyle = lineColor;
            ctx.lineWidth = (tl.isFocused ? 1.4 : 1.0) * vRatio;
            ctx.beginPath();
            ctx.arc(p.x * hRatio, p.y * vRatio, 2.8 * vRatio, 0, Math.PI * 2);
            ctx.stroke();
          }
          ctx.restore();
        }

        // 6. Near-price MA5/10/20/60/100/250 (smooth local SMA for native tf, bold line for higher tf)
        for (const ma of data.maLines) {
          ctx.save();
          ctx.globalAlpha = ma.alpha;
          ctx.strokeStyle = ma.color;
          ctx.lineWidth = (ma.isFocused ? Math.max(1.8, ma.lineWidth + 0.75) : ma.lineWidth) * vRatio;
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
      this._barsByTf = {};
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
      this._barsByTf = {
        '1M': (payload && payload.monthlyBars) || [],
        '1w': (payload && payload.weeklyBars) || [],
        '1d': (payload && payload.dailyBars) || [],
        '1h': (payload && payload.hourlyBars) || [],
      };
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
        this._renderData = null;
        if (global.PAHitRegistry) global.PAHitRegistry.setEntries('tp', []);
        return;
      }
      const timeScale = this._chart.timeScale();
      const chartWidth = timeScale.width ? timeScale.width() : 900;
      const reg = global.PALabelRegistry;
      const hideFar = this._opts.farMode === 'hide';
      const focusedIds = this._opts.focusedIds;
      const catalogDimAll = Boolean(this._opts.catalogDimAll);

      const calcStartX = this._calcWindowStart
        ? reg.resolveTimeToX(timeScale, this._calcWindowStart, this._bars, chartWidth)
        : null;

      const firstBar = this._bars.length > 0 ? this._bars[0] : null;
      const firstBarTs = firstBar ? reg.getBarTs(firstBar) : null;

      // 1. ZigZag solid swing polylines (multi-timeframe: 1h -> 1d -> 1w)
      const zigzagsOut = [];
      const selectedLeg = this._opts.selectedLeg || null;
      if (this._opts.showZigzag && Array.isArray(this._zigzags)) {
        const orderRank = { '1h': 0, '1d': 1, '1w': 2, '1M': 3 };
        const sortedSeries = this._zigzags.slice().sort(
          (a, b) => (orderRank[a.tf] || 0) - (orderRank[b.tf] || 0)
        );
        for (const series of sortedSeries) {
          if (!series || !Array.isArray(series.points)) continue;
          const tf = series.tf || this._currentTf;
          let rawPoints = series.points;
          if (this._currentTf === '1h' && (tf === '1d' || tf === '1w' || tf === '1M') && firstBarTs !== null) {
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
            const isMonthly = tf === '1M';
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
              lineWidth: isMonthly ? 1.55 : isWeekly ? 1.25 : isDaily ? 0.85 : 0.70,
              alpha: catalogDimAll ? 0.06 : (isMonthly ? 0.30 : isWeekly ? 0.28 : isDaily ? 0.22 : 0.18),
              strokeColor: isMonthly ? '#e2e8f0' : isWeekly ? '#cbd5e1' : isDaily ? '#94a3b8' : '#64748b',
              dotRadius: isMonthly ? 2.3 : isWeekly ? 2.0 : isDaily ? 1.5 : 1.2,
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
            { key: '382', ratio: 0.382, label: '0.382', color: 'rgba(253, 224, 71, 0.85)' },
            { key: '500', ratio: 0.500, label: '0.500', color: 'rgba(251, 191, 36, 0.88)' },
            { key: '618', ratio: 0.618, label: '0.618', color: 'rgba(245, 158, 11, 0.92)' },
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
      const geoPatternsOut = [];
      const roundingPatternsOut = [];
      const fibLegsOut = [];
      const maLines = [];

      const focusedPatternIds = new Set();
      if (focusedIds && focusedIds.size > 0) {
        const patIdSet = new Set(this._patterns.map((p) => p && p.id).filter(Boolean));
        const lvById = new Map();
        for (const lv of this._keyLevels) {
          if (lv && lv.id) lvById.set(lv.id, lv);
        }
        for (const fid of focusedIds) {
          if (patIdSet.has(fid)) {
            focusedPatternIds.add(fid);
          }
          const matchedLv = lvById.get(fid);
          const patKey = extractPatternKey(fid, matchedLv && matchedLv.pattern_id);
          if (patKey) focusedPatternIds.add(patKey);
        }
      }

      const nearPatternIds = new Set();
      for (const lv of this._keyLevels) {
        if (!lv || !lv.is_near_latest) continue;
        if (
          lv.type === 'pattern_top_bottom' ||
          lv.type === 'pattern_neckline' ||
          lv.type === 'pattern_measured_move' ||
          lv.type === 'pattern_origin' ||
          lv.type === 'pattern_upper' ||
          lv.type === 'pattern_lower'
        ) {
          const patKey = extractPatternKey(lv.id, lv.pattern_id);
          if (patKey) nearPatternIds.add(patKey);
        }
      }

      const invalidatedPatternIds = new Set();
      for (const pat of this._patterns) {
        if (pat && pat.invalidated === true) {
          if (pat.id) invalidatedPatternIds.add(pat.id);
          if (pat.pattern_id) invalidatedPatternIds.add(pat.pattern_id);
          const patKey = extractPatternKey(pat.id, pat.pattern_id);
          if (patKey) invalidatedPatternIds.add(patKey);
        }
      }
      for (const lv of this._keyLevels) {
        if (lv && lv.invalidated === true) {
          if (lv.id) invalidatedPatternIds.add(lv.id);
          if (lv.pattern_id) invalidatedPatternIds.add(lv.pattern_id);
          const patKey = extractPatternKey(lv.id, lv.pattern_id);
          if (patKey) invalidatedPatternIds.add(patKey);
        }
      }

      for (const lv of this._keyLevels) {
        const tf = lv.timeframe || '1d';
        const baseWidth = reg.tfLineWidth(tf);
        const isFocused = Boolean(focusedIds && focusedIds.has(lv.id));
        const alpha = reg.computeAlpha(lv.id, Boolean(lv.is_near_latest), focusedIds, catalogDimAll);

        // MA5/10/20/60/100/250: ONLY draw near-price MAs when showMaLevel is enabled (or focused)
        if (lv.category === 'ma_level') {
          if (!this._opts.showMaLevel || (!lv.is_near_latest && !isFocused)) continue;
          const period = extractMaPeriod(lv);
          const maColor = MA_COLORS[period] || '#facc15';
          let drewCurve = false;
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
                alpha: catalogDimAll ? (isFocused ? 1.0 : 0.08) : 1.0,
              });
              drewCurve = true;
            }
          } else if (tf !== this._currentTf && period) {
            const srcBars = this._barsByTf[tf] || [];
            if (srcBars.length >= period) {
              const smaVals = computeSMAValues(srcBars, period);
              const pts = [];
              let leftAnchor = null;
              let rightAnchor = null;
              for (let i = 0; i < srcBars.length; i++) {
                if (smaVals[i] === null) continue;
                const x = reg.resolveTimeToX(timeScale, srcBars[i].time, this._bars, chartWidth);
                if (x === null || !Number.isFinite(x)) continue;
                const y = this._series.priceToCoordinate(smaVals[i]);
                if (y === null || !Number.isFinite(y)) continue;
                if (x < -80) {
                  leftAnchor = { x, y };
                } else if (x > chartWidth + 80) {
                  if (!rightAnchor) rightAnchor = { x, y };
                  break;
                } else {
                  if (leftAnchor && pts.length === 0) {
                    pts.push(leftAnchor);
                    leftAnchor = null;
                  }
                  pts.push({ x, y });
                }
              }
              if (pts.length === 0 && leftAnchor && rightAnchor) {
                pts.push(leftAnchor, rightAnchor);
              } else if (rightAnchor && pts.length > 0) {
                pts.push(rightAnchor);
              }
              if (pts.length >= 2) {
                maLines.push({
                  level: lv,
                  pts,
                  y: null,
                  color: maColor,
                  lineWidth: isFocused ? Math.max(1.8, baseWidth + 0.5) : baseWidth,
                  isFocused,
                  alpha: catalogDimAll ? (isFocused ? 1.0 : 0.08) : (isFocused ? 1.0 : 0.65),
                });
                drewCurve = true;
              }
            }
          }
          if (!drewCurve) {
            const y = this._series.priceToCoordinate(lv.price_ref);
            if (y !== null) {
              maLines.push({
                level: lv,
                pts: null,
                y,
                color: maColor,
                lineWidth: isFocused ? baseWidth : 1.0,
                isFocused,
                alpha: catalogDimAll ? (isFocused ? 1.0 : 0.08) : (isFocused ? 1.0 : 0.20),
              });
            }
          }
          continue;
        }

        const alwaysKeepPattern =
          lv.type === 'pattern_top_bottom' ||
          lv.type === 'pattern_neckline' ||
          lv.type === 'pattern_origin' ||
          lv.type === 'pattern_upper' ||
          lv.type === 'pattern_lower';
        if (hideFar && !lv.is_near_latest && !alwaysKeepPattern && !isFocused) continue;

        if (lv.type === 'horizontal_sr' && this._opts.showHsr) {
          const y = this._series.priceToCoordinate(lv.price_ref);
          if (y === null) continue;
          const isRes = lv.role === 'resistance';
          const isSup = lv.role === 'support';
          const color = isRes ? 'rgba(251, 191, 36, 0.88)' : isSup ? 'rgba(96, 165, 250, 0.88)' : 'rgba(192, 132, 252, 0.88)';
          const bandColor = isRes ? 'rgb(251, 191, 36)' : isSup ? 'rgb(96, 165, 250)' : 'rgb(192, 132, 252)';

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
            focusedLineWidth: Math.max(1.8, baseWidth + 0.75),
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
          const isTB = lv.type === 'pattern_top_bottom';
          const patKey = extractPatternKey(lv.id, lv.pattern_id);
          const isPatFocused = isFocused || Boolean(patKey && focusedPatternIds.has(patKey));
          const isInv = isItemInvalidated(lv, patKey, invalidatedPatternIds);
          const isNear = Boolean(lv.is_near_latest);
          const patAlpha = isInv
            ? computeInvalidatedAlpha(isPatFocused, catalogDimAll)
            : (isPatFocused ? 1.0 : catalogDimAll ? 0.08 : (isNear ? 0.92 : (isMM ? 0.30 : 0.44)));

          let xStart = 0;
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

          hLines.push({
            level: lv,
            y,
            xStart,
            isFocused: isPatFocused,
            isInvalidated: isInv,
            alpha: patAlpha,
            pts: pts && pts.length >= 2 ? pts : null,
            strokeColor: isInv
              ? INVALIDATED_COLOR
              : (isTB ? (lv.bias === 'bearish' ? '#e879f9' : '#7dd3fc') : isNeck ? '#fbbf24' : '#c084fc'),
            lineWidth: isInv ? 0.95 : baseWidth,
            focusedLineWidth: isInv ? 1.2 : (baseWidth + 0.7),
            dash: isInv ? INVALIDATED_DASH : [],
          });
        } else if (this._opts.showPatterns && lv.type === 'pattern_origin') {
          const y = this._series.priceToCoordinate(lv.price_ref);
          if (y === null) continue;
          const patKey = extractPatternKey(lv.id, lv.pattern_id);
          const isPatFocused = isFocused || Boolean(patKey && focusedPatternIds.has(patKey));
          const isInv = isItemInvalidated(lv, patKey, invalidatedPatternIds);
          const isNear = Boolean(lv.is_near_latest);
          let xStart = 0;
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
          hLines.push({
            level: lv,
            y,
            xStart,
            isFocused: isPatFocused,
            isInvalidated: isInv,
            alpha: isInv
              ? computeInvalidatedAlpha(isPatFocused, catalogDimAll)
              : (isPatFocused ? 1.0 : catalogDimAll ? 0.08 : (isNear ? 0.85 : 0.42)),
            strokeColor: isInv ? INVALIDATED_COLOR : (isPatFocused || isNear ? '#fde047' : '#94a3b8'),
            lineWidth: isInv ? 0.95 : Math.min(0.95, baseWidth),
            focusedLineWidth: isInv ? 1.2 : Math.min(1.6, baseWidth + 0.65),
            dash: isInv ? INVALIDATED_DASH : [4, 3],
          });
        } else if (
          this._opts.showPatterns &&
          (lv.type === 'pattern_upper' || lv.type === 'pattern_lower') &&
          Array.isArray(lv.points) &&
          lv.points.length >= 2
        ) {
          const isUpper = lv.type === 'pattern_upper';
          const pts = [];
          const touchPts = [];
          for (const pt of lv.points) {
            const x = resolveVertexX(
              reg,
              timeScale,
              pt,
              this._bars,
              chartWidth,
              this._currentTf,
              lv.timeframe,
              isUpper ? 'high' : 'low'
            );
            const py = this._series.priceToCoordinate(pt.price);
            if (x !== null && py !== null) {
              pts.push({ x, y: py });
              if (!pt.is_projected) touchPts.push({ x, y: py });
            }
          }
          if (pts.length >= 2) {
            const patKey = extractPatternKey(lv.id, lv.pattern_id);
            const isPatFocused = isFocused || Boolean(patKey && focusedPatternIds.has(patKey));
            const isInv = isItemInvalidated(lv, patKey, invalidatedPatternIds);
            const isNear = Boolean(lv.is_near_latest);
            const isChannelLv =
              String(lv.pattern_type || '').includes('channel') || String(lv.label || '').includes('通道');
            hLines.push({
              level: lv,
              y: pts[0].y,
              isFocused: isPatFocused,
              isInvalidated: isInv,
              alpha: isInv
                ? computeInvalidatedAlpha(isPatFocused, catalogDimAll)
                : (isPatFocused ? 1.0 : catalogDimAll ? 0.08 : (isNear ? 0.92 : 0.44)),
              pts,
              touchPts,
              touchDotR: 2.6,
              strokeColor: isInv
                ? INVALIDATED_COLOR
                : (lv.bias === 'bearish' ? '#e879f9' : (isChannelLv ? '#93c5fd' : '#7dd3fc')),
              lineWidth: isInv ? 0.95 : baseWidth,
              focusedLineWidth: isInv ? 1.2 : (baseWidth + 0.8),
              dash: isInv ? INVALIDATED_DASH : [],
            });
          }
        } else if (
          this._opts.showFib &&
          (lv.type === 'fib_382' || lv.type === 'fib_500' || lv.type === 'fib_618')
        ) {
          const y = this._series.priceToCoordinate(lv.price_ref);
          if (y === null) continue;
          const colorMap = {
            fib_382: 'rgba(253, 224, 71, 0.80)',
            fib_500: 'rgba(251, 191, 36, 0.85)',
            fib_618: 'rgba(245, 158, 11, 0.90)',
          };
          hLines.push({
            level: lv,
            y,
            isFocused,
            alpha,
            strokeColor: colorMap[lv.type] || 'rgba(251, 191, 36, 0.85)',
            lineWidth: 1.0,
            focusedLineWidth: 1.7,
            dash: [5, 4],
          });
        }
      }

      // 2. Classic & geometric pattern structures (up to 2 per timeframe: ongoing + previous)
      if (this._opts.showPatterns) {
        for (const pat of this._patterns) {
          if (!pat) continue;
          const tf = pat.timeframe || '1d';
          const patKey = extractPatternKey(pat.id, pat.pattern_id);
          const isPatFocused = Boolean((pat.id && focusedPatternIds.has(pat.id)) || (patKey && focusedPatternIds.has(patKey)));
          const isInv = isItemInvalidated(pat, patKey, invalidatedPatternIds);
          const isAnyPatLineNear = Boolean(pat.is_near_latest || (pat.id && nearPatternIds.has(pat.id)));
          const patAlpha = isInv
            ? computeInvalidatedAlpha(isPatFocused, catalogDimAll)
            : (isPatFocused ? 1.0 : catalogDimAll ? 0.08 : (isAnyPatLineNear ? 0.85 : 0.38));

          if (
            pat.geometry_kind === 'triangle' ||
            pat.geometry_kind === 'wedge' ||
            pat.geometry_kind === 'channel'
          ) {
            const resolveBoundary = (rawPts, kind) => {
              const out = [];
              if (!Array.isArray(rawPts)) return out;
              for (const pt of rawPts) {
                const x = resolveVertexX(reg, timeScale, pt, this._bars, chartWidth, this._currentTf, tf, kind);
                const y = this._series.priceToCoordinate(pt.price);
                if (x !== null && y !== null) {
                  out.push({ x, y, isProjected: Boolean(pt.is_projected) });
                }
              }
              return out;
            };
            const upperPts = resolveBoundary(pat.upper_points, 'high');
            const lowerPts = resolveBoundary(pat.lower_points, 'low');
            if (upperPts.length >= 2 || lowerPts.length >= 2) {
              const statusTag = pat.status === 'ongoing' ? '正在发生' : pat.status === 'previous' ? '上一个结构' : '';
              const baseLabel = reg.normalizePatternLabel(pat.label || pat.pattern_type || '');
              const displayLabel = baseLabel ? (statusTag ? `${baseLabel} · ${statusTag}` : baseLabel) : statusTag;
              geoPatternsOut.push({
                id: pat.id || null,
                pattern_type: pat.pattern_type || pat.geometry_kind,
                geometry_kind: pat.geometry_kind,
                displayLabel,
                status: pat.status || '',
                tf,
                bias: pat.bias || 'bullish',
                price_ref: pat.price_ref !== undefined ? pat.price_ref : pat.top_bottom_price,
                lineWidth: isInv ? 0.95 : reg.tfLineWidth(tf),
                isFocused: isPatFocused,
                invalidated: isInv,
                alpha: patAlpha,
                upperPts,
                lowerPts,
              });
            }
            continue;
          }

          if (pat.geometry_kind === 'rounding') {
            const curvePts = [];
            if (Array.isArray(pat.curve_points)) {
              for (const pt of pat.curve_points) {
                const x = resolveVertexX(reg, timeScale, pt, this._bars, chartWidth, this._currentTf, tf, pt.type || null);
                const y = this._series.priceToCoordinate(pt.price);
                if (x !== null && y !== null) curvePts.push({ x, y });
              }
            }
            if (curvePts.length >= 2) {
              const neckPrice = pat.neckline_price !== undefined && pat.neckline_price !== null ? Number(pat.neckline_price) : NaN;
              const neckY = Number.isFinite(neckPrice) ? this._series.priceToCoordinate(neckPrice) : null;
              const statusTag = pat.status === 'ongoing' ? '正在发生' : pat.status === 'previous' ? '上一个结构' : '';
              const baseLabel = reg.normalizePatternLabel(pat.label || pat.pattern_type || '');
              const displayLabel = baseLabel ? (statusTag ? `${baseLabel} · ${statusTag}` : baseLabel) : statusTag;
              roundingPatternsOut.push({
                id: pat.id || null,
                pattern_type: pat.pattern_type || 'rounding_top',
                displayLabel,
                status: pat.status || '',
                tf,
                bias: pat.bias || (pat.pattern_type === 'rounding_bottom' ? 'bullish' : 'bearish'),
                price_ref: pat.top_bottom_price !== undefined ? pat.top_bottom_price : pat.price_ref,
                lineWidth: isInv ? 0.95 : reg.tfLineWidth(tf),
                isFocused: isPatFocused,
                invalidated: isInv,
                alpha: patAlpha,
                curvePts,
                neckY,
              });
            }
            continue;
          }

          if (!Array.isArray(pat.points) || pat.points.length < 2) continue;
          const pts = [];
          for (const pt of pat.points) {
            const x = resolveVertexX(
              reg,
              timeScale,
              pt,
              this._bars,
              chartWidth,
              this._currentTf,
              tf,
              pt.type || pt.kind || (pat.bias === 'bearish' ? 'high' : 'low')
            );
            const y = this._series.priceToCoordinate(pt.price);
            if (x !== null && y !== null) pts.push({ x, y });
          }
          if (pts.length >= 2) {
            patternsOut.push({
              id: pat.id || null,
              label: pat.label || '',
              top_bottom_price: pat.top_bottom_price !== undefined ? pat.top_bottom_price : pat.price_ref,
              tf,
              currentTf: this._currentTf,
              isFocused: isPatFocused,
              invalidated: isInv,
              alpha: patAlpha,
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
              alpha: catalogDimAll ? 0.08 : (focusedIds && focusedIds.size > 0 ? 0.18 : 0.45),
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
        geoPatterns: geoPatternsOut,
        roundingPatterns: roundingPatternsOut,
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
