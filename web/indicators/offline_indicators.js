/**
 * offline_indicators.js
 * 100% offline technical indicator math & Lightweight Charts v5 multi-pane manager:
 * - Main pane overlays: MA(5/10/20/60/120), BOLL(20,2), VWAP, SuperTrend(10,3)
 * - Embedded main-pane bottom 14% volume histogram (priceScaleId: 'vol')
 * - Native sub-panes (created only on toggle): MACD(12,26,9), RSI(14), KDJ(9,3,3), ATR(14)
 * - Clean removal of series & empty panes on toggle off
 */
(function (global) {
  'use strict';

  function calcSMA(values, period) {
    const out = new Array(values.length).fill(null);
    let sum = 0;
    for (let i = 0; i < values.length; i++) {
      sum += values[i];
      if (i >= period) sum -= values[i - period];
      if (i >= period - 1) out[i] = sum / period;
    }
    return out;
  }

  function calcEMA(values, period) {
    const out = new Array(values.length).fill(null);
    if (values.length < period) return out;
    let sum = 0;
    for (let i = 0; i < period; i++) sum += values[i];
    let ema = sum / period;
    out[period - 1] = ema;
    const k = 2 / (period + 1);
    for (let i = period; i < values.length; i++) {
      ema = values[i] * k + ema * (1 - k);
      out[i] = ema;
    }
    return out;
  }

  function calcBOLL(closes, period, mult) {
    const mid = calcSMA(closes, period);
    const upper = new Array(closes.length).fill(null);
    const lower = new Array(closes.length).fill(null);
    for (let i = period - 1; i < closes.length; i++) {
      const m = mid[i];
      let sq = 0;
      for (let j = i - period + 1; j <= i; j++) {
        const d = closes[j] - m;
        sq += d * d;
      }
      const std = Math.sqrt(sq / period);
      upper[i] = m + mult * std;
      lower[i] = m - mult * std;
    }
    return { upper, mid, lower };
  }

  function calcVWAP(bars) {
    const out = new Array(bars.length).fill(null);
    let cumPV = 0;
    let cumV = 0;
    for (let i = 0; i < bars.length; i++) {
      const b = bars[i];
      const h = Number(b.high);
      const l = Number(b.low);
      const c = Number(b.close);
      const tp = (h + l + c) / 3;
      const vRaw = Number(b.volume || 0);
      const v = Number.isFinite(vRaw) ? Math.max(0, vRaw) : 0;
      if (!Number.isFinite(tp)) continue;
      cumPV += tp * v;
      cumV += v;
      const val = cumV > 0 ? cumPV / cumV : c;
      out[i] = Number.isFinite(val) ? val : null;
    }
    return out;
  }

  function calcATR(bars, period) {
    const out = new Array(bars.length).fill(null);
    if (bars.length === 0) return out;
    const tr = new Float64Array(bars.length);
    const tr0 = Number(bars[0].high) - Number(bars[0].low);
    tr[0] = Number.isFinite(tr0) ? tr0 : 0;
    for (let i = 1; i < bars.length; i++) {
      const h = Number(bars[i].high);
      const l = Number(bars[i].low);
      const pc = Number(bars[i - 1].close);
      const val = Math.max(h - l, Math.abs(h - pc), Math.abs(l - pc));
      tr[i] = Number.isFinite(val) ? val : 0;
    }
    if (bars.length < period) return out;
    let sum = 0;
    for (let i = 0; i < period; i++) sum += tr[i];
    let atr = sum / period;
    out[period - 1] = atr;
    for (let i = period; i < bars.length; i++) {
      atr = (atr * (period - 1) + tr[i]) / period;
      out[i] = atr;
    }
    return out;
  }

  function calcSuperTrend(bars, period, mult) {
    const atr = calcATR(bars, period);
    const out = new Array(bars.length).fill(null);
    const dir = new Array(bars.length).fill(1);
    let finalUpper = 0;
    let finalLower = 0;
    let trend = 1;

    for (let i = 0; i < bars.length; i++) {
      if (atr[i] === null || !Number.isFinite(atr[i])) continue;
      const h = Number(bars[i].high);
      const l = Number(bars[i].low);
      const c = Number(bars[i].close);
      if (!Number.isFinite(h) || !Number.isFinite(l) || !Number.isFinite(c)) continue;
      const hl2 = (h + l) / 2;
      const basicUpper = hl2 + mult * atr[i];
      const basicLower = hl2 - mult * atr[i];

      if (i === period - 1) {
        finalUpper = basicUpper;
        finalLower = basicLower;
      } else {
        const pc = Number(bars[i - 1].close);
        finalUpper = basicUpper < finalUpper || pc > finalUpper ? basicUpper : finalUpper;
        finalLower = basicLower > finalLower || pc < finalLower ? basicLower : finalLower;
      }

      if (trend === 1 && c < finalLower) {
        trend = -1;
      } else if (trend === -1 && c > finalUpper) {
        trend = 1;
      }
      dir[i] = trend;
      const stVal = trend === 1 ? finalLower : finalUpper;
      out[i] = Number.isFinite(stVal) ? stVal : null;
    }
    return { values: out, dir };
  }

  function calcMACD(closes, fast, slow, sig) {
    const emaFast = calcEMA(closes, fast);
    const emaSlow = calcEMA(closes, slow);
    const dif = closes.map((_, i) => (emaFast[i] !== null && emaSlow[i] !== null ? emaFast[i] - emaSlow[i] : null));
    const validStart = dif.findIndex((v) => v !== null);
    const dea = new Array(closes.length).fill(null);
    const hist = new Array(closes.length).fill(null);
    if (validStart >= 0) {
      const sub = dif.slice(validStart);
      const subDea = calcEMA(sub, sig);
      for (let i = 0; i < subDea.length; i++) {
        if (subDea[i] !== null) {
          const idx = validStart + i;
          dea[idx] = subDea[i];
          hist[idx] = (dif[idx] - dea[idx]) * 2;
        }
      }
    }
    return { dif, dea, hist };
  }

  function calcRSI(closes, period) {
    const out = new Array(closes.length).fill(null);
    if (closes.length <= period) return out;
    let gainSum = 0;
    let lossSum = 0;
    for (let i = 1; i <= period; i++) {
      const diff = closes[i] - closes[i - 1];
      if (diff >= 0) gainSum += diff;
      else lossSum -= diff;
    }
    let avgGain = gainSum / period;
    let avgLoss = lossSum / period;
    out[period] = avgLoss === 0 ? 100 : 100 - 100 / (1 + avgGain / avgLoss);

    for (let i = period + 1; i < closes.length; i++) {
      const diff = closes[i] - closes[i - 1];
      const g = diff > 0 ? diff : 0;
      const l = diff < 0 ? -diff : 0;
      avgGain = (avgGain * (period - 1) + g) / period;
      avgLoss = (avgLoss * (period - 1) + l) / period;
      out[i] = avgLoss === 0 ? 100 : 100 - 100 / (1 + avgGain / avgLoss);
    }
    return out;
  }

  function calcKDJ(bars, nPeriod, kSmooth, dSmooth) {
    const kArr = new Array(bars.length).fill(null);
    const dArr = new Array(bars.length).fill(null);
    const jArr = new Array(bars.length).fill(null);
    let k = 50;
    let d = 50;

    for (let i = 0; i < bars.length; i++) {
      const start = Math.max(0, i - nPeriod + 1);
      let lowN = Infinity;
      let highN = -Infinity;
      for (let j = start; j <= i; j++) {
        const lo = Number(bars[j].low);
        const hi = Number(bars[j].high);
        if (Number.isFinite(lo) && lo < lowN) lowN = lo;
        if (Number.isFinite(hi) && hi > highN) highN = hi;
      }
      const c = Number(bars[i].close);
      const rsv = Number.isFinite(c) && Number.isFinite(lowN) && Number.isFinite(highN) && highN > lowN
        ? ((c - lowN) / (highN - lowN)) * 100
        : 50;
      k = ((kSmooth - 1) * k + rsv) / kSmooth;
      d = ((dSmooth - 1) * d + k) / dSmooth;
      const j = 3 * k - 2 * d;
      if (i >= nPeriod - 1) {
        kArr[i] = k;
        dArr[i] = d;
        jArr[i] = j;
      }
    }
    return { k: kArr, d: dArr, j: jArr };
  }

  function toSeriesData(bars, values) {
    const res = [];
    for (let i = 0; i < bars.length; i++) {
      if (values[i] !== null && Number.isFinite(values[i])) {
        res.push({ time: bars[i].time, value: values[i] });
      }
    }
    return res;
  }

  class OfflineIndicatorManager {
    constructor(chart) {
      this._chart = chart;
      this._LWC = global.LightweightCharts;
      this._bars = [];
      this._enabled = {
        ma: false,
        boll: false,
        vwap: false,
        supertrend: false,
        vol: true,      // 嵌入主图底部 14% 区域
        macd: false,
        rsi: false,
        kdj: false,
      };
      this._seriesMap = new Map(); // indicatorKey -> series[]
      this._builtSignature = null;
    }

    _computeSignature(bars) {
      if (!bars || bars.length === 0) return null;
      const timeKind = typeof bars[0].time === 'number' ? 'num' : 'str';
      const keys = ['ma', 'boll', 'vwap', 'supertrend', 'vol', 'macd', 'rsi', 'kdj'];
      const flags = keys.map((k) => (this._enabled[k] ? '1' : '0')).join('');
      return `${timeKind}|${flags}`;
    }

    getEnabled() {
      return Object.assign({}, this._enabled);
    }

    isEnabled(key) {
      return Boolean(this._enabled[key]);
    }

    toggle(key) {
      this._enabled[key] = !this._enabled[key];
      this.rebuild();
      return this._enabled[key];
    }

    setEnabledMap(map) {
      if (!map || typeof map !== 'object') return;
      for (const k of Object.keys(this._enabled)) {
        if (Object.prototype.hasOwnProperty.call(map, k)) {
          this._enabled[k] = Boolean(map[k]);
        }
      }
      this.rebuild();
    }

    setBars(bars) {
      this._bars = bars || [];
      const sig = this._computeSignature(this._bars);
      if (this._bars.length > 0 && this._seriesMap.size > 0 && sig && sig === this._builtSignature) {
        this._updateSeriesInPlace(this._bars);
        return;
      }
      this.rebuild();
    }

    _updateSeriesInPlace(bars) {
      const closes = bars.map((b) => Number(b.close));

      if (this._enabled.ma) {
        const list = this._seriesMap.get('ma');
        const periods = [5, 10, 20, 60, 120];
        if (list && list.length === periods.length) {
          for (let i = 0; i < periods.length; i++) {
            list[i].setData(toSeriesData(bars, calcSMA(closes, periods[i])));
          }
        }
      }

      if (this._enabled.boll) {
        const list = this._seriesMap.get('boll');
        if (list && list.length === 3) {
          const b = calcBOLL(closes, 20, 2);
          list[0].setData(toSeriesData(bars, b.upper));
          list[1].setData(toSeriesData(bars, b.mid));
          list[2].setData(toSeriesData(bars, b.lower));
        }
      }

      if (this._enabled.vwap) {
        const list = this._seriesMap.get('vwap');
        if (list && list.length === 1) {
          list[0].setData(toSeriesData(bars, calcVWAP(bars)));
        }
      }

      if (this._enabled.supertrend) {
        const list = this._seriesMap.get('supertrend');
        if (list && list.length === 1) {
          const st = calcSuperTrend(bars, 10, 3);
          const stData = [];
          for (let i = 0; i < bars.length; i++) {
            if (st.values[i] !== null && Number.isFinite(st.values[i])) {
              stData.push({
                time: bars[i].time,
                value: st.values[i],
                color: st.dir[i] === 1 ? '#26a69a' : '#ef5350',
              });
            }
          }
          list[0].setData(stData);
        }
      }

      if (this._enabled.vol) {
        const list = this._seriesMap.get('vol');
        if (list && list.length === 1) {
          list[0].setData(
            bars.map((b) => ({
              time: b.time,
              value: Number(b.volume || 0),
              color: Number(b.close) >= Number(b.open) ? 'rgba(239, 83, 80, 0.42)' : 'rgba(38, 166, 154, 0.42)',
            }))
          );
        }
      }

      if (this._enabled.macd) {
        const list = this._seriesMap.get('macd');
        if (list && list.length === 3) {
          const m = calcMACD(closes, 12, 26, 9);
          const histData = [];
          for (let i = 0; i < bars.length; i++) {
            if (m.hist[i] !== null && Number.isFinite(m.hist[i])) {
              histData.push({
                time: bars[i].time,
                value: m.hist[i],
                color: m.hist[i] >= 0 ? 'rgba(239, 83, 80, 0.7)' : 'rgba(38, 166, 154, 0.7)',
              });
            }
          }
          list[0].setData(histData);
          list[1].setData(toSeriesData(bars, m.dif));
          list[2].setData(toSeriesData(bars, m.dea));
        }
      }

      if (this._enabled.rsi) {
        const list = this._seriesMap.get('rsi');
        if (list && list.length === 1) {
          list[0].setData(toSeriesData(bars, calcRSI(closes, 14)));
        }
      }

      if (this._enabled.kdj) {
        const list = this._seriesMap.get('kdj');
        if (list && list.length === 3) {
          const kdj = calcKDJ(bars, 9, 3, 3);
          list[0].setData(toSeriesData(bars, kdj.k));
          list[1].setData(toSeriesData(bars, kdj.d));
          list[2].setData(toSeriesData(bars, kdj.j));
        }
      }
    }

    clearAllSeries() {
      for (const list of this._seriesMap.values()) {
        for (const s of list) {
          try {
            this._chart.removeSeries(s);
          } catch (_) {}
        }
      }
      this._seriesMap.clear();

      // Clean up empty sub-panes (keep pane 0)
      if (this._chart.panes && this._chart.removePane) {
        const panes = this._chart.panes();
        for (let i = panes.length - 1; i >= 1; i--) {
          try {
            const pSeries = panes[i].getSeries ? panes[i].getSeries() : [];
            if (pSeries.length === 0) {
              this._chart.removePane(i);
            }
          } catch (_) {}
        }
      }
    }

    rebuild() {
      if (!this._chart || !this._LWC) return;
      this.clearAllSeries();

      const bars = this._bars;
      if (!bars || bars.length === 0) {
        this._builtSignature = null;
        return;
      }

      const closes = bars.map((b) => Number(b.close));
      const LWC = this._LWC;

      // --- Main Pane (paneIndex = 0) ---
      if (this._enabled.ma) {
        const specs = [
          { p: 5, color: '#fdd835', title: 'MA5' },
          { p: 10, color: '#ab47bc', title: 'MA10' },
          { p: 20, color: '#29b6f6', title: 'MA20' },
          { p: 60, color: '#66bb6a', title: 'MA60' },
          { p: 120, color: '#ff7043', title: 'MA120' },
        ];
        const created = [];
        for (const sp of specs) {
          const s = this._chart.addSeries(LWC.LineSeries, {
            color: sp.color,
            lineWidth: 1,
            priceLineVisible: false,
            lastValueVisible: false,
            title: sp.title,
          }, 0);
          s.setData(toSeriesData(bars, calcSMA(closes, sp.p)));
          created.push(s);
        }
        this._seriesMap.set('ma', created);
      }

      if (this._enabled.boll) {
        const b = calcBOLL(closes, 20, 2);
        const created = [];
        for (const [arr, col, tit] of [
          [b.upper, '#7e57c2', 'BOLL上'],
          [b.mid, '#b39ddb', 'BOLL中'],
          [b.lower, '#7e57c2', 'BOLL下'],
        ]) {
          const s = this._chart.addSeries(LWC.LineSeries, {
            color: col,
            lineWidth: 1,
            lineStyle: tit === 'BOLL中' ? 0 : 2,
            priceLineVisible: false,
            lastValueVisible: false,
            title: tit,
          }, 0);
          s.setData(toSeriesData(bars, arr));
          created.push(s);
        }
        this._seriesMap.set('boll', created);
      }

      if (this._enabled.vwap) {
        const s = this._chart.addSeries(LWC.LineSeries, {
          color: '#ffee58',
          lineWidth: 1.5,
          lineStyle: 1,
          priceLineVisible: false,
          lastValueVisible: false,
          title: 'VWAP',
        }, 0);
        s.setData(toSeriesData(bars, calcVWAP(bars)));
        this._seriesMap.set('vwap', [s]);
      }

      if (this._enabled.supertrend) {
        const st = calcSuperTrend(bars, 10, 3);
        const s = this._chart.addSeries(LWC.LineSeries, {
          lineWidth: 2,
          priceLineVisible: false,
          lastValueVisible: false,
          title: 'SuperTrend',
        }, 0);
        const stData = [];
        for (let i = 0; i < bars.length; i++) {
          if (st.values[i] !== null && Number.isFinite(st.values[i])) {
            stData.push({
              time: bars[i].time,
              value: st.values[i],
              color: st.dir[i] === 1 ? '#26a69a' : '#ef5350',
            });
          }
        }
        s.setData(stData);
        this._seriesMap.set('supertrend', [s]);
      }

      // Embedded Volume in bottom 14% of main pane (paneIndex = 0, priceScaleId = 'vol')
      try {
        this._chart.priceScale('right').applyOptions({
          scaleMargins: { top: 0.05, bottom: this._enabled.vol ? 0.16 : 0.06 },
        });
      } catch (_) {}

      if (this._enabled.vol) {
        const vSeries = this._chart.addSeries(LWC.HistogramSeries, {
          priceScaleId: 'vol',
          priceFormat: { type: 'volume' },
          priceLineVisible: false,
          lastValueVisible: false,
        }, 0);
        vSeries.setData(
          bars.map((b) => ({
            time: b.time,
            value: Number(b.volume || 0),
            color: Number(b.close) >= Number(b.open) ? 'rgba(239, 83, 80, 0.42)' : 'rgba(38, 166, 154, 0.42)',
          }))
        );
        try {
          this._chart.priceScale('vol').applyOptions({
            scaleMargins: { top: 0.86, bottom: 0 },
            borderVisible: false,
          });
        } catch (_) {}
        this._seriesMap.set('vol', [vSeries]);
      }

      // --- Native Sub-Panes (paneIndex >= 1, created only when user enables) ---
      let nextPane = 1;

      if (this._enabled.macd) {
        const paneIdx = nextPane++;
        const m = calcMACD(closes, 12, 26, 9);
        const histS = this._chart.addSeries(LWC.HistogramSeries, {
          priceLineVisible: false,
          lastValueVisible: false,
          title: 'MACD柱',
        }, paneIdx);
        const histData = [];
        for (let i = 0; i < bars.length; i++) {
          if (m.hist[i] !== null && Number.isFinite(m.hist[i])) {
            histData.push({
              time: bars[i].time,
              value: m.hist[i],
              color: m.hist[i] >= 0 ? 'rgba(239, 83, 80, 0.7)' : 'rgba(38, 166, 154, 0.7)',
            });
          }
        }
        histS.setData(histData);

        const difS = this._chart.addSeries(LWC.LineSeries, {
          color: '#42a5f5',
          lineWidth: 1.4,
          priceLineVisible: false,
          lastValueVisible: false,
          title: 'DIF',
        }, paneIdx);
        difS.setData(toSeriesData(bars, m.dif));

        const deaS = this._chart.addSeries(LWC.LineSeries, {
          color: '#ffa726',
          lineWidth: 1.4,
          priceLineVisible: false,
          lastValueVisible: false,
          title: 'DEA',
        }, paneIdx);
        deaS.setData(toSeriesData(bars, m.dea));

        this._seriesMap.set('macd', [histS, difS, deaS]);
      }

      if (this._enabled.rsi) {
        const paneIdx = nextPane++;
        const rsiS = this._chart.addSeries(LWC.LineSeries, {
          color: '#ab47bc',
          lineWidth: 1.5,
          priceLineVisible: false,
          lastValueVisible: true,
          title: 'RSI(14)',
        }, paneIdx);
        rsiS.setData(toSeriesData(bars, calcRSI(closes, 14)));
        this._seriesMap.set('rsi', [rsiS]);
      }

      if (this._enabled.kdj) {
        const paneIdx = nextPane++;
        const kdj = calcKDJ(bars, 9, 3, 3);
        const kS = this._chart.addSeries(LWC.LineSeries, { color: '#f5f5f5', lineWidth: 1.2, priceLineVisible: false, lastValueVisible: false, title: 'K' }, paneIdx);
        const dS = this._chart.addSeries(LWC.LineSeries, { color: '#ffca28', lineWidth: 1.2, priceLineVisible: false, lastValueVisible: false, title: 'D' }, paneIdx);
        const jS = this._chart.addSeries(LWC.LineSeries, { color: '#ec407a', lineWidth: 1.2, priceLineVisible: false, lastValueVisible: false, title: 'J' }, paneIdx);
        kS.setData(toSeriesData(bars, kdj.k));
        dS.setData(toSeriesData(bars, kdj.d));
        jS.setData(toSeriesData(bars, kdj.j));
        this._seriesMap.set('kdj', [kS, dS, jS]);
      }

      this._builtSignature = this._computeSignature(bars);
    }
  }

  global.OfflineIndicatorManager = OfflineIndicatorManager;
})(window);
