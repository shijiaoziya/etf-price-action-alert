/**
 * user_drawings.js
 * TradingView-style interactive drawing tools for Lightweight Charts v5:
 * - Tools: select | hline | trendline | rect | fib | measure
 * - Live rubber-band preview, click-to-place, chart scroll/scale lock while drawing
 * - Hit-test selection, Ctrl+Z undo, Delete/Backspace remove, clear all
 * - Persists per symbol + timeframe in localStorage
 */
(function (global) {
  'use strict';

  const FIB_LEVELS = [0, 0.236, 0.382, 0.5, 0.618, 0.786, 1.0];

  function distToSegment(px, py, x1, y1, x2, y2) {
    const dx = x2 - x1;
    const dy = y2 - y1;
    const lenSq = dx * dx + dy * dy;
    if (lenSq === 0) return Math.hypot(px - x1, py - y1);
    let t = ((px - x1) * dx + (py - y1) * dy) / lenSq;
    t = Math.max(0, Math.min(1, t));
    return Math.hypot(px - (x1 + t * dx), py - (y1 + t * dy));
  }

  class UserDrawingsRenderer {
    constructor(source) {
      this._source = source;
    }

    draw(target) {
      const data = this._source._renderData;
      if (!data || data.items.length === 0) return;

      target.useBitmapCoordinateSpace((scope) => {
        const ctx = scope.context;
        const hRatio = scope.horizontalPixelRatio;
        const vRatio = scope.verticalPixelRatio;
        const width = scope.bitmapSize.width;
        const height = scope.bitmapSize.height;

        ctx.save();
        for (const d of data.items) {
          const isSel = d.selected;
          const isPrev = d.preview;

          ctx.save();
          if (isPrev) ctx.globalAlpha = 0.78;

          if (d.type === 'hline') {
            const y = d.y1 * vRatio;
            if (y >= 0 && y <= height) {
              ctx.strokeStyle = isSel ? '#ffca28' : '#42a5f5';
              ctx.lineWidth = (isSel ? 2.2 : 1.6) * vRatio;
              ctx.setLineDash([6 * hRatio, 4 * hRatio]);
              ctx.beginPath();
              ctx.moveTo(0, y);
              ctx.lineTo(width, y);
              ctx.stroke();
              ctx.setLineDash([]);

              const txt = `自画水平 ${Number(d.p1).toFixed(3)}`;
              ctx.font = `600 ${Math.round(10.5 * vRatio)}px "Segoe UI", sans-serif`;
              const tw = ctx.measureText(txt).width + 12 * hRatio;
              const th = 16 * vRatio;
              const tx = 10 * hRatio;
              ctx.fillStyle = isSel ? 'rgba(230, 145, 0, 0.92)' : 'rgba(25, 118, 210, 0.92)';
              ctx.fillRect(tx, y - th / 2, tw, th);
              ctx.fillStyle = '#ffffff';
              ctx.textBaseline = 'middle';
              ctx.fillText(txt, tx + 6 * hRatio, y);
            }
          } else if (d.type === 'trendline') {
            const x1 = d.x1 * hRatio;
            const y1 = d.y1 * vRatio;
            const x2 = d.x2 * hRatio;
            const y2 = d.y2 * vRatio;

            ctx.strokeStyle = isSel ? '#ffca28' : '#29b6f6';
            ctx.lineWidth = (isSel ? 2.4 : 1.8) * vRatio;
            ctx.beginPath();
            ctx.moveTo(x1, y1);
            ctx.lineTo(x2, y2);
            ctx.stroke();

            if (isSel || isPrev) {
              for (const pt of [{ x: x1, y: y1 }, { x: x2, y: y2 }]) {
                ctx.fillStyle = '#ffffff';
                ctx.beginPath();
                ctx.arc(pt.x, pt.y, 4 * vRatio, 0, Math.PI * 2);
                ctx.fill();
                ctx.strokeStyle = '#2962ff';
                ctx.lineWidth = 1.5 * vRatio;
                ctx.stroke();
              }
            }
          } else if (d.type === 'rect') {
            const rx = Math.min(d.x1, d.x2) * hRatio;
            const ry = Math.min(d.y1, d.y2) * vRatio;
            const rw = Math.max(2 * hRatio, Math.abs(d.x2 - d.x1) * hRatio);
            const rh = Math.max(2 * vRatio, Math.abs(d.y2 - d.y1) * vRatio);

            ctx.fillStyle = isSel ? 'rgba(255, 202, 40, 0.14)' : 'rgba(66, 165, 245, 0.12)';
            ctx.fillRect(rx, ry, rw, rh);
            ctx.strokeStyle = isSel ? '#ffca28' : '#42a5f5';
            ctx.lineWidth = (isSel ? 2.0 : 1.4) * vRatio;
            ctx.strokeRect(rx, ry, rw, rh);
          } else if (d.type === 'fib') {
            const xLeft = Math.min(d.x1, d.x2) * hRatio;
            const xRight = Math.max(d.x1, d.x2) * hRatio;
            const spanW = Math.max(40 * hRatio, xRight - xLeft);
            const y1 = d.y1 * vRatio;
            const y2 = d.y2 * vRatio;

            // Diagonal anchor line
            ctx.strokeStyle = 'rgba(255, 213, 79, 0.75)';
            ctx.lineWidth = 1.2 * vRatio;
            ctx.setLineDash([4 * hRatio, 4 * hRatio]);
            ctx.beginPath();
            ctx.moveTo(d.x1 * hRatio, y1);
            ctx.lineTo(d.x2 * hRatio, y2);
            ctx.stroke();
            ctx.setLineDash([]);

            const fz = Math.round(10 * vRatio);
            ctx.font = `600 ${fz}px Consolas, sans-serif`;
            ctx.textBaseline = 'middle';

            for (const ratio of FIB_LEVELS) {
              const ly = y1 + (y2 - y1) * ratio;
              const lp = d.p1 + (d.p2 - d.p1) * ratio;
              const isKey = ratio === 0.382 || ratio === 0.5 || ratio === 0.618;
              ctx.strokeStyle = isSel ? '#ffca28' : isKey ? 'rgba(255, 183, 77, 0.92)' : 'rgba(176, 190, 197, 0.65)';
              ctx.lineWidth = (isKey ? 1.5 : 1.0) * vRatio;
              ctx.beginPath();
              ctx.moveTo(xLeft, ly);
              ctx.lineTo(xLeft + spanW, ly);
              ctx.stroke();

              const lbl = `${ratio.toFixed(3)} (${Number(lp).toFixed(3)})`;
              ctx.fillStyle = isKey ? '#ffe082' : '#cfd8dc';
              ctx.fillText(lbl, xLeft + 4 * hRatio, ly - 7 * vRatio);
            }
          } else if (d.type === 'measure') {
            const rx = Math.min(d.x1, d.x2) * hRatio;
            const ry = Math.min(d.y1, d.y2) * vRatio;
            const rw = Math.max(2 * hRatio, Math.abs(d.x2 - d.x1) * hRatio);
            const rh = Math.max(2 * vRatio, Math.abs(d.y2 - d.y1) * vRatio);
            const isUp = d.p2 >= d.p1;

            ctx.fillStyle = isUp ? 'rgba(239, 83, 80, 0.16)' : 'rgba(38, 166, 154, 0.16)';
            ctx.fillRect(rx, ry, rw, rh);
            ctx.strokeStyle = isUp ? 'rgba(239, 83, 80, 0.85)' : 'rgba(38, 166, 154, 0.85)';
            ctx.lineWidth = 1.4 * vRatio;
            ctx.strokeRect(rx, ry, rw, rh);

            // Arrow line
            ctx.beginPath();
            ctx.moveTo(d.x1 * hRatio, d.y1 * vRatio);
            ctx.lineTo(d.x2 * hRatio, d.y2 * vRatio);
            ctx.stroke();

            // Info tooltip box
            const diff = d.p2 - d.p1;
            const pct = d.p1 > 0 ? (diff / d.p1) * 100 : 0;
            const barSpan = Math.abs((d.idx2 || 0) - (d.idx1 || 0));
            const infoTxt = `${diff >= 0 ? '+' : ''}${diff.toFixed(3)} (${pct >= 0 ? '+' : ''}${pct.toFixed(2)}%) | ${barSpan}根K线`;
            const fz = Math.round(11 * vRatio);
            ctx.font = `700 ${fz}px "Segoe UI", Consolas, sans-serif`;
            const tw = ctx.measureText(infoTxt).width + 14 * hRatio;
            const th = 20 * vRatio;
            const bx = Math.max(4 * hRatio, Math.min(width - tw - 4 * hRatio, rx + rw / 2 - tw / 2));
            const by = Math.max(4 * vRatio, ry - th - 4 * vRatio);

            ctx.fillStyle = isUp ? 'rgba(198, 40, 40, 0.94)' : 'rgba(0, 121, 107, 0.94)';
            ctx.beginPath();
            ctx.roundRect ? ctx.roundRect(bx, by, tw, th, 4 * vRatio) : ctx.rect(bx, by, tw, th);
            ctx.fill();
            ctx.fillStyle = '#ffffff';
            ctx.textBaseline = 'middle';
            ctx.fillText(infoTxt, bx + 7 * hRatio, by + th / 2);
          }

          ctx.restore();
        }
        ctx.restore();
      });
    }
  }

  class UserDrawingsPaneView {
    constructor(source) {
      this._source = source;
      this._renderer = new UserDrawingsRenderer(source);
    }

    zOrder() {
      return 'top';
    }

    renderer() {
      return this._renderer;
    }
  }

  class UserDrawingsPrimitive {
    constructor(manager) {
      this._manager = manager;
      this._chart = null;
      this._series = null;
      this._requestUpdate = null;
      this._paneView = new UserDrawingsPaneView(this);
      this._renderData = { items: [] };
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

    requestRedraw() {
      if (this._requestUpdate) this._requestUpdate();
    }

    updateAllViews() {
      if (!this._chart || !this._series) {
        this._renderData = { items: [] };
        return;
      }
      const timeScale = this._chart.timeScale();
      const chartWidth = timeScale.width ? timeScale.width() : 900;
      const bars = this._manager._bars || [];
      const reg = global.PALabelRegistry;
      const allList = this._manager._drawings.slice();
      if (this._manager._preview) {
        allList.push(Object.assign({}, this._manager._preview, { _isPreview: true }));
      }

      const items = [];
      for (const d of allList) {
        const y1 = this._series.priceToCoordinate(d.p1);
        if (y1 === null) continue;
        if (d.type === 'hline') {
          items.push({
            id: d.id,
            type: 'hline',
            y1,
            p1: d.p1,
            selected: d.id === this._manager._selectedId,
            preview: Boolean(d._isPreview),
          });
          continue;
        }
        const y2 = this._series.priceToCoordinate(d.p2);
        const x1 = reg ? reg.resolveTimeToX(timeScale, d.ts1 || d.t1, bars, chartWidth) : null;
        const x2 = reg ? reg.resolveTimeToX(timeScale, d.ts2 || d.t2, bars, chartWidth) : null;
        if (y2 === null || x1 === null || x2 === null) continue;
        items.push({
          id: d.id,
          type: d.type,
          x1,
          y1,
          x2,
          y2,
          p1: d.p1,
          p2: d.p2,
          idx1: d.idx1,
          idx2: d.idx2,
          selected: d.id === this._manager._selectedId,
          preview: Boolean(d._isPreview),
        });
      }
      this._renderData = { items };
    }

    paneViews() {
      return [this._paneView];
    }
  }

  class UserDrawingsManager {
    constructor(opts) {
      this._chart = opts.chart;
      this._series = opts.series;
      this._container = opts.container;
      this._onToolChange = opts.onToolChange || (() => {});
      this._onStatus = opts.onStatus || (() => {});

      this._tool = 'select';
      this._symbol = null;
      this._timeframe = '1d';
      this._bars = [];
      this._drawings = [];
      this._preview = null;
      this._pendingStart = null;
      this._selectedId = null;
      this._rafPending = false;

      this._primitive = new UserDrawingsPrimitive(this);
      this._series.attachPrimitive(this._primitive);
      this._bindContainerEvents();
    }

    setContext(symbol, timeframe, bars) {
      this._symbol = symbol;
      this._timeframe = timeframe;
      this._bars = bars || [];
      this._pendingStart = null;
      this._preview = null;
      this._selectedId = null;
      this._loadFromStorage();
      this._primitive.requestRedraw();
    }

    setTool(tool) {
      this._tool = tool || 'select';
      this._pendingStart = null;
      this._preview = null;
      const isDrawing = this._tool !== 'select';
      this._chart.applyOptions({
        handleScroll: !isDrawing,
        handleScale: !isDrawing,
      });
      this._container.style.cursor = isDrawing ? 'crosshair' : 'default';
      this._onToolChange(this._tool);
      this._primitive.requestRedraw();
    }

    undo() {
      if (this._drawings.length === 0) return;
      this._drawings.pop();
      this._selectedId = null;
      this._saveToStorage();
      this._primitive.requestRedraw();
      this._onStatus('已撤销最后一笔画图');
    }

    deleteSelected() {
      if (!this._selectedId) return;
      this._drawings = this._drawings.filter((d) => d.id !== this._selectedId);
      this._selectedId = null;
      this._saveToStorage();
      this._primitive.requestRedraw();
      this._onStatus('已删除选中画图');
    }

    clearAll() {
      this._drawings = [];
      this._selectedId = null;
      this._pendingStart = null;
      this._preview = null;
      this._saveToStorage();
      this._primitive.requestRedraw();
      this._onStatus('已清空当前周期画图');
    }

    _storageKey() {
      return `pa_drawings_${this._symbol || 'none'}_${this._timeframe || '1d'}`;
    }

    _loadFromStorage() {
      try {
        const raw = global.localStorage.getItem(this._storageKey());
        this._drawings = raw ? JSON.parse(raw) : [];
      } catch (_) {
        this._drawings = [];
      }
    }

    _saveToStorage() {
      try {
        global.localStorage.setItem(this._storageKey(), JSON.stringify(this._drawings));
      } catch (_) {}
    }

    _coordToDataPoint(clientX, clientY) {
      const rect = this._container.getBoundingClientRect();
      const x = clientX - rect.left;
      const y = clientY - rect.top;
      const price = this._series.coordinateToPrice(y);
      if (price === null || !Number.isFinite(price)) return null;

      const timeScale = this._chart.timeScale();
      const logical = timeScale.coordinateToLogical(x);
      if (logical === null || !Number.isFinite(logical) || this._bars.length === 0) return null;
      const idx = Math.max(0, Math.min(this._bars.length - 1, Math.round(logical)));
      const bar = this._bars[idx];
      const reg = global.PALabelRegistry;
      const ts = reg ? reg.getBarTs(bar) : null;
      return { x, y, price: Number(price), idx, t: bar.time, ts };
    }

    _hitTest(x, y) {
      const items = this._primitive._renderData ? this._primitive._renderData.items : [];
      for (let i = items.length - 1; i >= 0; i--) {
        const d = items[i];
        if (d.preview) continue;
        if (d.type === 'hline') {
          if (Math.abs(y - d.y1) <= 7) return d.id;
        } else if (d.type === 'trendline' || d.type === 'fib' || d.type === 'measure') {
          if (distToSegment(x, y, d.x1, d.y1, d.x2, d.y2) <= 8) return d.id;
        } else if (d.type === 'rect') {
          const minX = Math.min(d.x1, d.x2);
          const maxX = Math.max(d.x1, d.x2);
          const minY = Math.min(d.y1, d.y2);
          const maxY = Math.max(d.y1, d.y2);
          if (x >= minX - 5 && x <= maxX + 5 && y >= minY - 5 && y <= maxY + 5) return d.id;
        }
      }
      return null;
    }

    _bindContainerEvents() {
      this._container.addEventListener('mousedown', (e) => {
        if (e.button !== 0) return;
        const rect = this._container.getBoundingClientRect();
        const x = e.clientX - rect.left;
        const y = e.clientY - rect.top;

        if (this._tool === 'select') {
          const hitId = this._hitTest(x, y);
          if (hitId !== this._selectedId) {
            this._selectedId = hitId;
            this._primitive.requestRedraw();
          }
          return;
        }

        const pt = this._coordToDataPoint(e.clientX, e.clientY);
        if (!pt) return;

        if (this._tool === 'hline') {
          this._drawings.push({
            id: `drw_${Date.now()}_${Math.random().toString(36).slice(2, 6)}`,
            type: 'hline',
            p1: pt.price,
          });
          this._saveToStorage();
          this.setTool('select');
          this._onStatus('已添加水平线');
          return;
        }

        if (!this._pendingStart) {
          this._pendingStart = pt;
          this._preview = {
            id: '__preview__',
            type: this._tool,
            t1: pt.t,
            ts1: pt.ts,
            idx1: pt.idx,
            p1: pt.price,
            t2: pt.t,
            ts2: pt.ts,
            idx2: pt.idx,
            p2: pt.price,
          };
          this._primitive.requestRedraw();
        } else {
          const st = this._pendingStart;
          this._drawings.push({
            id: `drw_${Date.now()}_${Math.random().toString(36).slice(2, 6)}`,
            type: this._tool,
            t1: st.t,
            ts1: st.ts,
            idx1: st.idx,
            p1: st.price,
            t2: pt.t,
            ts2: pt.ts,
            idx2: pt.idx,
            p2: pt.price,
          });
          this._saveToStorage();
          this.setTool('select');
          this._onStatus('画图完成');
        }
      });

      this._container.addEventListener('mousemove', (e) => {
        if (!this._pendingStart || this._tool === 'select') return;
        const pt = this._coordToDataPoint(e.clientX, e.clientY);
        if (!pt) return;
        this._preview = {
          id: '__preview__',
          type: this._tool,
          t1: this._pendingStart.t,
          ts1: this._pendingStart.ts,
          idx1: this._pendingStart.idx,
          p1: this._pendingStart.price,
          t2: pt.t,
          ts2: pt.ts,
          idx2: pt.idx,
          p2: pt.price,
        };
        if (!this._rafPending) {
          this._rafPending = true;
          global.requestAnimationFrame(() => {
            this._rafPending = false;
            this._primitive.requestRedraw();
          });
        }
      });

      global.addEventListener('keydown', (e) => {
        if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'z') {
          if (document.activeElement && document.activeElement.tagName === 'INPUT') return;
          e.preventDefault();
          this.undo();
        } else if ((e.key === 'Delete' || e.key === 'Backspace') && this._selectedId) {
          if (document.activeElement && document.activeElement.tagName === 'INPUT') return;
          e.preventDefault();
          this.deleteSelected();
        } else if (e.key === 'Escape' && this._tool !== 'select') {
          this.setTool('select');
        }
      });
    }
  }

  global.UserDrawingsManager = UserDrawingsManager;
})(window);
