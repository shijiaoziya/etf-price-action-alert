/**
 * trendline_pattern.js
 * Lightweight Charts v5 Canvas Primitive:
 * - horizontal_sr / pattern_neckline / pattern_measured_move / pattern_top_bottom / fib_*
 * - trendline: multi-touch trendlines with slope-interpolated left clipping across timeframes
 * - patterns: M顶/W底/头肩顶底 polylines with strict Chinese localization
 * - zigzag: strictly alternating swing high/low polyline with H/L markers
 * - calcWindowStart: vertical dashed marker at 250-bar calculation window start
 */
(function (global) {
  'use strict';

  function drawPriceTag(ctx, hRatio, vRatio, width, rawY, labelY, text, bgColor, textColor, lineColor) {
    const fontSize = Math.round(10.5 * vRatio);
    ctx.font = `600 ${fontSize}px "Segoe UI", "PingFang SC", "Microsoft YaHei", sans-serif`;
    const padX = 6 * hRatio;
    const tagW = ctx.measureText(text).width + padX * 2;
    const tagH = 16 * vRatio;
    const tagX = width - tagW - 18 * hRatio;
    const cy = labelY * vRatio;
    const ry = rawY * vRatio;

    if (Math.abs(cy - ry) > 2 * vRatio) {
      ctx.save();
      ctx.strokeStyle = lineColor;
      ctx.lineWidth = 1 * vRatio;
      ctx.setLineDash([2 * hRatio, 2 * hRatio]);
      ctx.beginPath();
      ctx.moveTo(tagX - 12 * hRatio, ry);
      ctx.lineTo(tagX, cy);
      ctx.stroke();
      ctx.restore();
    }

    ctx.fillStyle = bgColor;
    ctx.beginPath();
    if (ctx.roundRect) {
      ctx.roundRect(tagX, cy - tagH / 2, tagW, tagH, 3 * vRatio);
    } else {
      ctx.rect(tagX, cy - tagH / 2, tagW, tagH);
    }
    ctx.fill();

    ctx.fillStyle = textColor;
    ctx.textBaseline = 'middle';
    ctx.fillText(text, tagX + padX, cy);
  }

  class TrendlinePatternRenderer {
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

        // 0. 250-bar calculation window start vertical dashed marker
        if (data.calcStartX !== null && data.calcStartX >= 0 && data.calcStartX <= width / hRatio) {
          const sx = data.calcStartX * hRatio;
          ctx.save();
          ctx.strokeStyle = 'rgba(144, 164, 174, 0.38)';
          ctx.lineWidth = 1.2 * hRatio;
          ctx.setLineDash([4 * hRatio, 4 * hRatio]);
          ctx.beginPath();
          ctx.moveTo(sx, 0);
          ctx.lineTo(sx, height);
          ctx.stroke();
          ctx.setLineDash([]);

          const fz = Math.round(10 * vRatio);
          ctx.font = `600 ${fz}px "Segoe UI", "PingFang SC", sans-serif`;
          const txt = '250根计算起点';
          const tw = ctx.measureText(txt).width + 8 * hRatio;
          const th = 14 * vRatio;
          ctx.fillStyle = 'rgba(38, 50, 56, 0.82)';
          ctx.fillRect(sx + 3 * hRatio, 4 * vRatio, tw, th);
          ctx.fillStyle = '#b0bec5';
          ctx.textBaseline = 'middle';
          ctx.fillText(txt, sx + 7 * hRatio, 4 * vRatio + th / 2);
          ctx.restore();
        }

        // 1. ZigZag alternating swing high/low polyline
        if (data.zigzag && data.zigzag.length >= 2) {
          ctx.save();
          ctx.strokeStyle = 'rgba(120, 144, 156, 0.72)';
          ctx.lineWidth = 1.4 * vRatio;
          ctx.beginPath();
          data.zigzag.forEach((pt, idx) => {
            if (idx === 0) ctx.moveTo(pt.x * hRatio, pt.y * vRatio);
            else ctx.lineTo(pt.x * hRatio, pt.y * vRatio);
          });
          ctx.stroke();

          const fz = Math.round(9.5 * vRatio);
          ctx.font = `700 ${fz}px Consolas, sans-serif`;
          ctx.textAlign = 'center';
          ctx.textBaseline = 'middle';
          for (const pt of data.zigzag) {
            const isHigh = pt.type === 'high';
            ctx.fillStyle = isHigh ? '#ef5350' : '#26a69a';
            ctx.beginPath();
            ctx.arc(pt.x * hRatio, pt.y * vRatio, 3.0 * vRatio, 0, Math.PI * 2);
            ctx.fill();

            const ty = isHigh
              ? Math.max(8 * vRatio, pt.y * vRatio - 9 * vRatio)
              : Math.min(height - 8 * vRatio, pt.y * vRatio + 9 * vRatio);
            ctx.fillStyle = isHigh ? 'rgba(239, 83, 80, 0.90)' : 'rgba(38, 166, 154, 0.90)';
            ctx.fillText(isHigh ? 'H' : 'L', pt.x * hRatio, ty);
          }
          ctx.restore();
        }

        // 2. Fib Leg diagonal dashed line
        for (const fl of data.fibLegs) {
          ctx.save();
          ctx.globalAlpha = fl.alpha;
          ctx.strokeStyle = 'rgba(255, 213, 79, 0.72)';
          ctx.lineWidth = (fl.tf === '1w' ? 2.2 : 1.3) * vRatio;
          ctx.setLineDash([5 * hRatio, 4 * hRatio]);
          ctx.beginPath();
          ctx.moveTo(fl.x1 * hRatio, fl.y1 * vRatio);
          ctx.lineTo(fl.x2 * hRatio, fl.y2 * vRatio);
          ctx.stroke();
          ctx.setLineDash([]);

          ctx.fillStyle = '#ffd54f';
          for (const pt of [{ x: fl.x1, y: fl.y1 }, { x: fl.x2, y: fl.y2 }]) {
            ctx.beginPath();
            ctx.arc(pt.x * hRatio, pt.y * vRatio, 3.5 * vRatio, 0, Math.PI * 2);
            ctx.fill();
          }
          ctx.restore();
        }

        // 3. Classic Patterns polyline (M顶/W底/头肩顶/头肩底)
        for (const pat of data.patterns) {
          if (pat.pts.length < 2) continue;
          ctx.save();
          ctx.globalAlpha = pat.alpha;
          const isBear = pat.bias === 'bearish';
          ctx.strokeStyle = isBear ? 'rgba(255, 112, 67, 0.90)' : 'rgba(38, 198, 218, 0.90)';
          ctx.lineWidth = (pat.tf === '1w' ? 2.8 : 1.8) * vRatio;
          ctx.beginPath();
          pat.pts.forEach((p, idx) => {
            if (idx === 0) ctx.moveTo(p.x * hRatio, p.y * vRatio);
            else ctx.lineTo(p.x * hRatio, p.y * vRatio);
          });
          ctx.stroke();

          ctx.fillStyle = isBear ? '#ff8a65' : '#4dd0e1';
          for (const p of pat.pts) {
            ctx.beginPath();
            ctx.arc(p.x * hRatio, p.y * vRatio, 3.5 * vRatio, 0, Math.PI * 2);
            ctx.fill();
          }

          const midPt = pat.pts[Math.floor(pat.pts.length / 2)];
          const fontSize = Math.round(10.5 * vRatio);
          ctx.font = `700 ${fontSize}px "Segoe UI", "PingFang SC", sans-serif`;
          const badgeText = pat.title;
          const tw = ctx.measureText(badgeText).width + 10 * hRatio;
          const th = 16 * vRatio;
          const bx = Math.max(4 * hRatio, Math.min(width - tw - 160 * hRatio, midPt.x * hRatio - tw / 2));
          const by = isBear
            ? Math.max(4 * vRatio, midPt.y * vRatio - th - 6 * vRatio)
            : Math.min(height - th - 4 * vRatio, midPt.y * vRatio + 6 * vRatio);

          ctx.fillStyle = isBear ? 'rgba(216, 67, 21, 0.90)' : 'rgba(0, 131, 143, 0.90)';
          ctx.beginPath();
          ctx.roundRect ? ctx.roundRect(bx, by, tw, th, 3 * vRatio) : ctx.rect(bx, by, tw, th);
          ctx.fill();
          ctx.fillStyle = '#ffffff';
          ctx.textBaseline = 'middle';
          ctx.fillText(badgeText, bx + 5 * hRatio, by + th / 2);
          ctx.restore();
        }

        // 4. Horizontal levels lines (draw all visible lines with appropriate alpha & width)
        for (const lv of data.hLines) {
          const yPx = lv.y * vRatio;
          if (yPx < 0 || yPx > height) continue;

          ctx.save();
          ctx.globalAlpha = lv.alpha;
          ctx.strokeStyle = lv.strokeColor;
          ctx.lineWidth = (lv.isFocused ? Math.max(3.2, lv.lineWidth + 1.0) : lv.lineWidth) * vRatio;
          if (lv.dash && lv.dash.length) {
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

        // 4b. Clustered right-side price tags for eligible horizontal levels
        for (const lv of data.hTagItems) {
          const yPx = lv.y * vRatio;
          if (yPx < 0 || yPx > height) continue;
          const labelY = reg ? reg.allocateY(lv.y, 14, logicalH - 14, 22, lv.isFocused) : lv.y;
          if (labelY === null) continue;

          ctx.save();
          ctx.globalAlpha = Math.max(0.85, lv.alpha);
          drawPriceTag(ctx, hRatio, vRatio, width, lv.y, labelY, lv.tagText, lv.badgeBg, '#f8fafc', lv.strokeColor);
          ctx.restore();
        }

        // 5. Multi-touch Trendlines
        for (const tl of data.trendlines) {
          if (tl.pts.length < 2) continue;
          ctx.save();
          ctx.globalAlpha = tl.alpha;
          const isUp = tl.direction === 'up';
          const lineColor = isUp ? '#26c6da' : '#ff7043';
          const badgeBg = isUp ? 'rgba(0, 151, 167, 0.94)' : 'rgba(216, 67, 21, 0.94)';

          ctx.strokeStyle = lineColor;
          ctx.lineWidth = (tl.isFocused ? Math.max(3.4, tl.lineWidth + 1.0) : tl.lineWidth) * vRatio;
          ctx.beginPath();
          const pFirst = tl.pts[0];
          const pLast = tl.pts[tl.pts.length - 1];
          ctx.moveTo(pFirst.x * hRatio, pFirst.y * vRatio);
          ctx.lineTo(pLast.x * hRatio, pLast.y * vRatio);
          ctx.stroke();

          for (let i = 0; i < tl.pts.length - 1; i++) {
            const p = tl.pts[i];
            ctx.fillStyle = '#131722';
            ctx.beginPath();
            ctx.arc(p.x * hRatio, p.y * vRatio, 4.2 * vRatio, 0, Math.PI * 2);
            ctx.fill();

            ctx.strokeStyle = lineColor;
            ctx.lineWidth = 1.6 * vRatio;
            ctx.beginPath();
            ctx.arc(p.x * hRatio, p.y * vRatio, 4.2 * vRatio, 0, Math.PI * 2);
            ctx.stroke();
          }

          if (tl.showTag) {
            const endRawY = pLast.y;
            const labelY = reg ? reg.allocateY(endRawY, 14, logicalH - 14, 22, tl.isFocused) : endRawY;
            if (labelY !== null) {
              drawPriceTag(ctx, hRatio, vRatio, width, endRawY, labelY, tl.tagText, badgeBg, '#ffffff', lineColor);
            }
          }
          ctx.restore();
        }

        ctx.restore();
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
      this._calcWindowStart = null;
      this._bars = [];
      this._opts = {
        showHsr: true,
        showTrendlines: true,
        showPatterns: true,
        showFib: true,
        showZigzag: true,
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
      this._keyLevels = (payload && payload.key_levels) || [];
      this._patterns = (payload && payload.patterns) || [];
      this._fibLegs = (payload && payload.fib_legs) || (payload && payload.fib_leg ? [payload.fib_leg] : []);
      this._zigzag = (payload && payload.zigzag) || [];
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
        return;
      }
      const timeScale = this._chart.timeScale();
      const chartWidth = timeScale.width ? timeScale.width() : 900;
      const reg = global.PALabelRegistry;
      const onlyNear = this._opts.onlyNear;
      const viewMode = this._opts.viewMode || 'focus';
      const focusedIds = this._opts.focusedIds;

      const calcStartX = this._calcWindowStart
        ? reg.resolveTimeToX(timeScale, this._calcWindowStart, this._bars, chartWidth)
        : null;

      // 1. ZigZag polyline
      const zigzagOut = [];
      if (this._opts.showZigzag && Array.isArray(this._zigzag)) {
        for (const z of this._zigzag) {
          const x = reg.resolveTimeToX(timeScale, z.ts || z.time, this._bars, chartWidth);
          const y = this._series.priceToCoordinate(z.price);
          if (x !== null && y !== null) {
            zigzagOut.push({ x, y, type: z.type });
          }
        }
      }

      const hLines = [];
      const hTagCandidates = [];
      const trendlines = [];
      const patternsOut = [];
      const fibLegsOut = [];

      const firstBar = this._bars.length > 0 ? this._bars[0] : null;
      const firstBarTs = firstBar ? reg.getBarTs(firstBar) : null;

      for (const lv of this._keyLevels) {
        if (onlyNear && !lv.is_near_latest) continue;
        const tf = lv.timeframe || '1d';
        const tfTag = tf === '1w' ? '[周]' : tf === '1d' ? '[日]' : '[1H]';
        const baseWidth = lv._strokeWidth || (tf === '1w' ? 3.0 : tf === '1d' ? 1.5 : 1.2);
        const isFocused = Boolean(focusedIds && focusedIds.has(lv.id));
        const alpha = reg.computeAlpha(lv.id, Boolean(lv.is_near_latest), focusedIds, viewMode);
        const showTag = isFocused || (viewMode === 'focus' ? Boolean(lv.is_near_latest) : viewMode === 'all');
        const cleanLabel = reg.normalizePatternLabel(lv.label);
        const interSuffix = lv.is_near_latest && lv.interaction_label ? ` · ${lv.interaction_label}` : '';
        const pStr = Number(lv.price_ref).toFixed(3);
        const priority = (tf === '1w' ? 30 : tf === '1d' ? 20 : 10) + (lv.is_near_latest ? 100 : 0) + (isFocused ? 200 : 0);

        if (lv.type === 'horizontal_sr' && this._opts.showHsr) {
          const y = this._series.priceToCoordinate(lv.price_ref);
          if (y === null) continue;
          const isRes = lv.role === 'resistance';
          const isSup = lv.role === 'support';
          const color = isRes ? 'rgba(239, 83, 80, 0.88)' : isSup ? 'rgba(38, 166, 154, 0.88)' : 'rgba(66, 165, 245, 0.88)';
          const badge = isRes ? 'rgba(198, 40, 40, 0.92)' : isSup ? 'rgba(0, 121, 107, 0.92)' : 'rgba(25, 118, 210, 0.92)';
          const item = {
            id: lv.id,
            tf,
            y,
            priceRef: Number(lv.price_ref),
            priority,
            isFocused,
            alpha,
            strokeColor: color,
            badgeBg: badge,
            lineWidth: baseWidth,
            dash: lv.is_near_latest ? [] : [5, 4],
            tagText: `${tfTag} ${cleanLabel} ${pStr}${interSuffix}`,
          };
          hLines.push(item);
          if (showTag) hTagCandidates.push(item);
        } else if (lv.type === 'trendline' && this._opts.showTrendlines && Array.isArray(lv.points) && lv.points.length >= 2) {
          // Interpolate left endpoint if earlier than bars[0]
          const rawPts = lv.points.map((pt) => ({
            ts: pt.ts || reg.parseTimeToTs(pt.time),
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
            const x = reg.resolveTimeToX(timeScale, pt.ts || pt.time, this._bars, chartWidth);
            const y = this._series.priceToCoordinate(pt.price);
            if (x !== null && y !== null) pts.push({ x, y });
          }
          if (pts.length >= 2) {
            trendlines.push({
              direction: lv.direction || 'up',
              isNear: Boolean(lv.is_near_latest),
              isFocused,
              alpha,
              lineWidth: baseWidth,
              showTag,
              pts,
              tagText: `${tfTag} ${cleanLabel} ${pStr}${interSuffix}`,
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
              const x = reg.resolveTimeToX(timeScale, pt.ts || pt.time, this._bars, chartWidth);
              const py = this._series.priceToCoordinate(pt.price);
              if (x !== null && py !== null) pts.push({ x, y: py });
            }
          }
          const isNeck = lv.type === 'pattern_neckline';
          const isMM = lv.type === 'pattern_measured_move';
          const item = {
            id: lv.id,
            tf,
            y,
            priceRef: Number(lv.price_ref),
            priority,
            isFocused,
            alpha,
            pts: pts && pts.length >= 2 ? pts : null,
            strokeColor: isNeck ? 'rgba(255, 167, 38, 0.95)' : isMM ? 'rgba(171, 71, 188, 0.90)' : 'rgba(144, 164, 174, 0.65)',
            badgeBg: isNeck ? 'rgba(230, 81, 0, 0.92)' : isMM ? 'rgba(123, 31, 162, 0.92)' : 'rgba(69, 90, 100, 0.88)',
            lineWidth: isNeck ? Math.max(2.0, baseWidth) : baseWidth,
            dash: isNeck ? [] : [6, 4],
            tagText: `${tfTag} ${cleanLabel} ${pStr}${interSuffix}`,
          };
          hLines.push(item);
          if (showTag) hTagCandidates.push(item);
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
          const item = {
            id: lv.id,
            tf,
            y,
            priceRef: Number(lv.price_ref),
            priority,
            isFocused,
            alpha,
            strokeColor: colorMap[lv.type] || 'rgba(255, 213, 79, 0.8)',
            badgeBg: 'rgba(180, 120, 10, 0.90)',
            lineWidth: baseWidth,
            dash: [3, 3],
            tagText: `${tfTag} ${cleanLabel} ${pStr}${interSuffix}`,
          };
          hLines.push(item);
          if (showTag) hTagCandidates.push(item);
        }
      }

      // 2. Classic pattern polylines (with strict Chinese names)
      if (this._opts.showPatterns && !onlyNear) {
        for (const pat of this._patterns) {
          if (!Array.isArray(pat.points)) continue;
          const pts = [];
          for (const pt of pat.points) {
            const x = reg.resolveTimeToX(timeScale, pt.ts || pt.time, this._bars, chartWidth);
            const y = this._series.priceToCoordinate(pt.price);
            if (x !== null && y !== null) pts.push({ x, y });
          }
          if (pts.length >= 2) {
            const tf = pat.timeframe || '1d';
            const tfTag = tf === '1w' ? '[周]' : tf === '1d' ? '[日]' : '[1H]';
            const rawType = pat.pattern_type || pat.type || '';
            const cnTitle = reg.PATTERN_TITLE_MAP[rawType] || reg.normalizePatternLabel(rawType);
            patternsOut.push({
              tf,
              alpha: focusedIds && focusedIds.size > 0 ? 0.25 : viewMode === 'focus' ? 0.75 : 1.0,
              bias: pat.bias || 'bearish',
              title: `${tfTag} ${cnTitle}`,
              pts,
            });
          }
        }
      }

      // 3. Fib Legs
      if (this._opts.showFib && !onlyNear) {
        for (const fl of this._fibLegs) {
          if (!fl) continue;
          const x1 = reg.resolveTimeToX(timeScale, fl.start_ts || fl.start_time, this._bars, chartWidth);
          const x2 = reg.resolveTimeToX(timeScale, fl.end_ts || fl.end_time, this._bars, chartWidth);
          const y1 = this._series.priceToCoordinate(fl.start_price);
          const y2 = this._series.priceToCoordinate(fl.end_price);
          if (x1 !== null && x2 !== null && y1 !== null && y2 !== null) {
            fibLegsOut.push({
              tf: fl.timeframe || '1d',
              alpha: focusedIds && focusedIds.size > 0 ? 0.25 : viewMode === 'focus' ? 0.65 : 1.0,
              direction: fl.direction,
              x1,
              y1,
              x2,
              y2,
            });
          }
        }
      }

      const hTagItems = reg.clusterHorizontalItems(hTagCandidates);

      this._renderData = {
        calcStartX,
        zigzag: zigzagOut,
        hLines,
        hTagItems,
        trendlines,
        patterns: patternsOut,
        fibLegs: fibLegsOut,
      };
    }

    paneViews() {
      return [this._paneView];
    }
  }

  global.TrendlinePatternPrimitive = TrendlinePatternPrimitive;
})(window);
