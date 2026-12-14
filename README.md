# ETF Price Action Radar · 价格行为学关键位雷达

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![GitHub Pages](https://img.shields.io/badge/Live%20Demo-GitHub%20Pages-brightgreen?logo=github)](https://shijiaoziya.github.io/etf-price-action-alert/)
[![Daily 15:30 Radar](https://github.com/shijiaoziya/etf-price-action-alert/actions/workflows/daily_1530.yml/badge.svg)](https://github.com/shijiaoziya/etf-price-action-alert/actions/workflows/daily_1530.yml)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white)](requirements.txt)
[![TradingView Lightweight Charts](https://img.shields.io/badge/Charts-Lightweight%20Charts-131722?logo=tradingview)](https://github.com/tradingview/lightweight-charts)

面向 **A 股全市场 ETF / 同花顺细分行业 / A·港·美及商品·海外主要指数** 的多周期价格行为学（Price Action）关键位雷达与纯静态极速看盘前端。

👉 **在线体验直达**：**<https://shijiaoziya.github.io/etf-price-action-alert/>**（免安装、免开机，每个交易日北京时间盘中 `4` 次 1h 快照 + `15:30` 盘后全量由 GitHub Actions 自动更新并发布）

---

## 效果预览

| 斜向结构与楔形 / 通道识别 | 圆弧顶底与形态结构高亮 |
| :---: | :---: |
| ![斜向结构与楔形识别预览](docs/screenshots/preview_wedge.png) | ![圆弧结构与关键位预览](docs/screenshots/preview_rounding.png) |

---

## 核心特性

- **全市场多维度覆盖**：
  - **241 只核心标的**：**120 只**核心低相关高流动性 ETF + **90 个**同花顺细分行业（`2007+` 全历史 `1d / 1w / 1M`，无 `1h`）+ **31 个**主要/商品/海外基准指数（A 股 12 / 港股 3 / 美股 6 / 商品·海外 10），支持板块/指数全 A 相关性最高 `best_etf` 一键跳转；
  - **行业板块全量覆盖与可选去重**：默认显示全部 **90 个**同花顺细分行业；**`去重`** 为可选筛选开关，开启后按日收益率相关性 `corr < 0.92` 精简为 **73 个**代表性细分行业；
  - **统一筛选栏多选组合**：所有分类与信号筛选（如 `科技 / 周期 / 消费 / 医药 / 金融制造 / 去重 / 流入背离 / 流出背离`）均整合在统一筛选栏并**支持多选组合**，点击 **`全部`** 可一键清空当前筛选；
  - 支持在 ETF 榜懒加载检索 **1,486 只**库外全 A 股可投资非货币 ETF（搜索结果严格保持库内核心 ETF 置顶）。
- **4 周期 × 单步大周期叠加**：
  - 覆盖小时线（`1h`）、日线（`1d`）、周线（`1w`）与月线（`1M`）四个周期，4 个级别各自独立计算关键度分值（同花顺行业板块提供 `1d / 1w / 1M` 三周期，无 `1h`；`1M` 不足 8 根月 K 时仅保留 K 线展示，跳过结构识别）；
  - 支持顶栏单步**「大周期」**叠加（`1h → 1d → 1w → 1M`），在当前小周期主图上同步透视高一级别周期的关键结构与摆动连线。
- **价格行为学（Price Action）核心能力**：
  - **结构识别与生命周期**：自动识别水平支撑阻力区、筹码分布（POC / VAH / VAL），以及趋势线、通道、楔形、三角形、矩形/箱体、旗形、双顶/双底（W底/M顶）、头肩顶/底、圆弧顶/底等价格行为结构；内置形态生命周期管理（同周期 ≤ 2 个互斥结构）与 **1 倍起涨/起跌点**定位（仅抓取 1 倍距离附近的真实摆动高低点）；
  - **形态与波段区间联动**：点击 W 底 / M 顶等形态线或 ZigZag 波段线，同步高亮形态详情弹窗，并在对应区间自动绘制黄金分割（`0.382` / `0.5` / `0.618`）及 **144-bin 区间成交量分布（VP）**；
  - **极端 PA K 线高亮（与爆量日严格区分）**：自动标注看涨/看跌 Pin Bar、吞没、外包反转、极端十字星（青 / 品红 / 银白高亮），与 `2×MA20` 琥珀金爆量日严格区分；
  - **跨境与商品 ETF 保护**：自动跳过因期货溢价或时区跳空导致 K 线失真的跨境/商品 ETF 形态分析，并在顶栏提供 **`原K线` 一键导引按钮**直达原生期货/海外指数（如 `GC=F` COMEX 黄金、`NDX` 纳斯达克 100 等）。
- **关键度排序与多因子横截面评分**：
  - 列表默认按 **`关键度 ↓`** 降序排列，支持通过 `关键度 ▾` 下拉多选计算级别（默认 **`周 + 日`** 等权求和），并支持一键切换 **`涨幅`** / **`动量`** / **`反转`** 排序；
  - 基于全量日线历史计算严格因果的 8 个子因子，经板块内横截面标准化与 `[0, 100]` 校准，输出 **动量评分**（`momentum_score`）与 **反转评分**（`reversal_score`）。
- **行业资金净流入排行（`净流入 ▾`）与「流入背离 / 流出背离」双归一化量价监控**：
  - 行业板块支持按 **`净流入 ▾`** 降序排行与红/绿 `亿` 资金徽标展示，支持 **`当日` / `3日` / `5日` / `10日` / `20日`** 5 个时间维度一键切换；
  - 每日跑批按交易日幂等持久化 30 日滚动资金流快照至 `data/ths_fund_flow_history.json`；
  - 在统一筛选栏提供 **`流入背离`** / **`流出背离`** 信号筛选（可与板块分类、`去重` 等自由多选组合），采用**双归一化 + 横截面相对排名**自动判定异常资金信号：
    - **资金流归一化**：`净流入占比 = net_1d / (inflow_1d + outflow_1d)`，消除大盘与小盘板块间的成交体量差异；
    - **波动率归一化涨幅**：`Z_1d = change_pct / sigma_60d`、`Z_Nd = cum_ret_Nd / (sigma_60d * sqrt(N))`（`sigma_60d` 为近 60 日日收益率标准差，设 `0.3%` 下限），消除板块高低波动率差异；
    - **一日与多日互斥判定规则**：
      - **当日规则**：`净流入占比` 排名前 25%（`norm_flow > 0`）且 `Z_1d` 排名后一半触发 **`流入背离`**；`净流出占比` 排名前 25%（`norm_flow < 0`）且 `Z_1d` 排名前一半触发 **`流出背离`**；
      - **多日规则**（近 `3–5` 天快照中满足 `>= 75%` 天数，即 `ceil(0.75 * N)`）：持续位列归一化净流入前 30% 且 `Z_Nd` 排名后一半触发 **`流入背离`**；持续位列归一化净流出前 30% 且 `Z_Nd` 排名前一半触发 **`流出背离`**；
      - **严格互斥**：单日与多日规则同时命中不同方向时，按最新交易日 `norm_flow` 正负互斥裁决，确保每只板块至多归属一类信号。
- **30 天本地记忆（`localStorage` 持久化）**：
  - 自动在浏览器 `localStorage` 保存用户偏好、按「标的 + 周期」记忆 K 线缩放/拖动视口（最多 **120 组**）、离线指标开关及手工画线，并采用 **30 天滑动有效期**自动延续活跃记忆；
  - 在顶栏 **「图层 ▾」** 菜单底部提供 **「恢复默认设置」** 按钮，支持一键清空并恢复初始配置。
- **前端零阻塞性能架构（Web Worker + IndexedDB v2 + Service Worker）**：
  - 后端导出 `compact_v1` 紧凑打包格式（K 线 6 元组压缩 + 筹码分布 `shared_vp` 去重），日线主包保留近 400 根 K 线，更早历史按需从 `history_1d/` 懒加载；
  - **`web/cache_worker.js`** 在独立 Web Worker 线程后台下载、解析 `bundle_{board}.json` 并分片写入 **IndexedDB v2**，实现主线程零阻塞；
  - **`web/indicators/offline_indicators.js`** 采用副图与 Series 原地复用机制，切换标的或周期时免于重复销毁重建；
  - 悬停高亮 `setOptions` 与 144 格波段 VP 缓存解耦，保障高频鼠标交互与图形渲染丝滑响应；
  - 顶栏**「最新数据」徽标**（`#snapshotStatusBadge`）实时展示盘中/收盘快照状态与更新时间，配合 `data_version` 校验与 **`web/sw.js`** 缓存策略实现静态托管下的秒开与版本一致性。
- **GitHub Pages + GitHub Actions 每日 4+1 次零成本自动化**：
  - 采用 GitHub Pages 纯静态托管，每个交易日（周一至周五）北京时间自动执行 **4 次盘中快照 + 1 次盘后大检查**：
    - **盘中 4 次 1h 快照**（`.github/workflows/intraday_1h.yml`，采用 `check-staleness` + `intraday-update` 双作业拆分设计，错开 `:00/:15/:30/:45` 全球整点/刻钟峰点，覆盖北京时间 `10:32, 10:47, 11:32, 11:47, 14:02, 14:17, 14:32, 15:02, 15:17` 共 **9 个盘中过时自检时点**）：前置轻量作业通过 `scripts/check_intraday_stale.py` 检查 `latest_1h_bar_time` 是否过时，未过时则 10 秒结束且零部署记录；过时则自动用 `1h` 合成当日 `1d / 1w / 1M` 快照并重算结构（`update_mode: "intraday"`、`snapshot_slot`: `10:30` / `11:30` / `14:00` / `15:00`），**绝不写入或污染 `data/ths_fund_flow_history.json`**；
    - **`15:30` 盘后大检查**（`.github/workflows/daily_1530.yml`，`15:32` CST 错峰触发，`update_mode: "post_close"`、`snapshot_slot: "close"`）：分三阶段自动执行并部署：
      1. `core-boards`：拉取并计算全量三板（120 ETF + 90 同花顺行业 + 31 指数）、库外非货币 ETF 清单及同花顺资金流日度归档；
      2. `extra-etfs`（4 路矩阵分片并行）：并发分析全市场库外非货币 ETF；
      3. `merge-and-deploy`（仅此作业持有 `pages` 并发锁）：合并分片生成 `etf_extra_index.json`，保存核心缓存 `web-data-core-` 与扩展缓存 `extra-etfs-published-`，校验体积后自动部署。
  - **行情延迟范围与原因说明（GitHub Actions 免费版）**：
    - **盘中 1h 快照**：通常延迟约 **3–15 分钟**（高峰队列可能略长），原因：使用 **GitHub Actions 免费版**，包含数据源整点落稳（约 1 分钟）+ GitHub 免费 Runner 定时调度队列抖动 + 241 只标的拉取/计算与 Pages 发布耗时（约 2–3 分钟）；通过 `10:32, 10:47, 11:32, 11:47, 14:02, 14:17, 14:32, 15:02, 15:17` 共 9 个错峰过时自检时点（避开 `:00/:15/:30/:45` 全球整点/刻钟拥堵峰点）自动兜底防漏更。
    - **`15:30` 盘后总检（含全市场库外 ETF 4 分片）**：于 `15:32` 错峰触发，通常延迟约 **10–15 分钟**（约 `15:40–15:50` 上线）。
  - **可选零延迟触发（Cloudflare Workers Cron Trigger）**：若希望消除 GitHub `schedule` 队列抖动，可部署零依赖脚本 `scripts/cloudflare_cron_worker.js`（配置 `GITHUB_TOKEN` Secret 与 `GITHUB_REPO`，`wrangler.toml` `crons` 设为 `31 2 * * 1-5`、`31 3 * * 1-5`、`1 6 * * 1-5`、`1 7 * * 1-5`、`31 7 * * 1-5`），在北京时间 `10:31 / 11:31 / 14:01 / 15:01`（盘中 `intraday_1h.yml`）及 `15:31`（盘后 `daily_1530.yml`）通过 GitHub `workflow_dispatch` API 准点触发；
  - **混合本机复盘就绪校验**：提供 `scripts/check_postclose_ready.py`，用于本机 Antigravity `15:30` 复盘辅助时校验 `latest_report.json` 中 `update_mode == "post_close"`（及 `trading_date` / `snapshot_slot` / `data_version`）；
  - **`latest_report.json`、`bundle_{b}.json` 与 `universe_map.json` 版本元数据**：均包含 `update_mode`（`intraday` / `post_close`）、`snapshot_slot`（`10:30` / `11:30` / `14:00` / `15:00` / `close`）、`latest_1h_bar_time` 与 `data_version`。
  - **前端极速自动部署**（`.github/workflows/deploy_pages.yml`）：监听 `web/**`、`data/watchlist/**` 与 `.github/workflows/deploy_pages.yml` 推送至 `main`（或手动触发 `workflow_dispatch`），优先恢复 `web-data-core-` 与 `extra-etfs-published-` 缓存（缺失时走 `--skip-fetch` 兜底重建）、强制同步 `data/watchlist/active_watchlist.json -> web/data/watchlist.json`、校验 `web/` 体积 `< 900 MB` 并直推 GitHub Pages，无需重跑行情流水线。
  - 如需手动重算，可在仓库 **Actions** 中手动触发对应工作流（`workflow_dispatch`）。

---

## 关键度评分与结构聚焦

### 1. 6 档关键度打分表

单周期关键度分值由「结构基础分 + 条件加分（按单条上限封顶）」乘以「交互乘数」与「贴合度乘数」计算：

| 档位 | 结构类型 | 基础分 | 条件加分规则 | 单条封顶 |
| :--- | :--- | :---: | :--- | :---: |
| **Tier 1 · 大型形态** | 形态颈线（`pattern_neckline`） | `3.5` | 进行中 `+1.0`；三重/头肩形态 `+0.5` | `5.0` |
| | 形态上下沿（`pattern_upper` / `pattern_lower`） | `2.5` | 进行中 `+0.8`；触及 `≥ 5` 次 `+0.7` | `4.0` |
| | 形态顶底线（`pattern_top_bottom`） | `2.5` | 进行中 `+1.0` | `3.5` |
| | 1 倍目标 / 起涨跌（`pattern_measured_move` / `pattern_origin`） | `2.0` | 进行中 `+0.5` | `2.5` |
| **Tier 2 · 盘整平台与水平带** | 中枢盘整平台（`consolidation_zone`） | `2.5` | 每满 15 根 K 线 `+0.5`（最多 `+2.0`）；`≥ 5` 触 `+0.5` | `5.0` |
| | 多次水平支撑/阻力（`horizontal_sr`，`≥ 2` 触） | `2.0` | 每多 1 触 `+0.8`（最多 `+2.4`） | `4.4` |
| | 单触前高/前低（`horizontal_sr`，`< 2` 触） | `1.5` | 趋势极值 `+0.5` | `2.0` |
| **Tier 3 · 多次试探斜线** | 趋势斜线（`trendline`） | `2.0` | 每多 1 触 `+0.8`（最多 `+2.4`）；跨度 `≥ 30` 根 K 线 `+0.5` | `4.9` |
| **Tier 4 · 爆量 K 与缺口 / VP** | 日线最新爆量 K（`≥ 2x` MA20） | `3.5` | `≥ 3x` 量能 `+1.0`（不叠加交互/贴合度乘数） | `4.5` |
| | 日线历史爆量 K 锚定（`≤ 60` 根且近价） | `1.8` | `≥ 3x` 量能 `+0.6`；`≤ 20` 根内 `+0.4` | `2.8` |
| | 跳空缺口（`gap`） | `2.0` | 缺口幅度 `≥ 1.0 ATR` `+0.6` | `2.6` |
| | 周线筹码核心（`vp_poc`） | `2.2` | 现价靠近 VA 边缘 `+0.3` | `2.5` |
| | 波段筹码核心（`leg_vp_poc`） | `1.8` | — | `2.0` |
| **Tier 5 · 极端 PA K 线** | 近 `1~2` 根 K 线（`bars_ago ∈ {0, 1}`）Pin Bar / 吞没 / 外包反转 / 极端十字星 | `2.2` | 最新 K 线 `+0.8`；非十字星 `+0.5`（不叠加交互/贴合度乘数） | `3.5` |
| **Tier 6 · 黄金分割与均线小关键位** | 黄金分割位（`fib_382` / `fib_500` / `fib_618`） | `0.8` | `0.5` / `0.618` 核心比例 `+0.2` | `1.0` |
| | 均线关键位（`ma_5` ~ `ma_250`） | `0.5` | 中长均线（`MA ≥ 60`）`+0.5` | `1.0` |

- **交互与贴合度动态乘数**（适用于近价关键位及历史爆量 K 锚定）：
  - **交互类型乘数**：假突破 `×1.30`、突破回踩 `×1.25`、突破 `×1.15`、即将到达 / 无近价交互 `×1.00`；
  - **贴合度动态乘数**：价格距关键位 `≤ 0.35 × 触发阈值(prox)` 时取 `×1.00`，超出部分随距离增大线性衰减至最低 `×0.75`（区间 `[0.75, 1.00]`）。
- **防刷分上限**：
  - 同周期最多仅计入 **1 条**最近触发的黄金分割位（`fib`）；
  - 同周期最多仅计入 **2 条**最高分均线（`MA`），且同级均线总分封顶 **`2.0`**；
  - 日线历史爆量 K 锚定最多取 **2 个**最高分项；波段 `leg_vp_poc` 与周线 `vp_poc` 距离 `≤ 0.25 ATR` 时自动去重不重复计分。

### 2. 多选级别等权求和

- 标榜默认按 **`关键度 ↓`** 降序排列；
- 点击排序栏 **`关键度 ▾`** 右侧小三角下拉菜单，可多选 **`1M (月线)`** / **`1w (周线)`** / **`1d (日线)`** / **`1h (1H)`** 四个级别（默认勾选 **`1w + 1d`**）；
- 前端实时对已选级别的关键度分值做**等权求和**并动态重排列表。

### 3. 右侧「结构目录」聚焦栏

- 点击顶栏 **`结构目录 (N)`** 打开右侧浮动「关键结构目录」抽屉，按当前 `关键度 ▾` 所选级别汇总全部触发结构、单条分值与总分；
- **全局淡化背景**：打开目录即自动淡化主图上的全部背景结构，降低多周期叠加时的视觉干扰；
- **悬停透显高亮**：鼠标悬停目录中的任意一项时，主图即时透显并高亮该结构（即使该结构所属高周期未开启叠加）；
- **点击单选固定**：点击目录条目可固定单选聚焦显示，再次点击或按 `Esc` 取消固定。

---

## 手机端适配与默认横屏（PWA）

- **PWA 原生默认横屏**：安卓 Chrome / Edge 通过浏览器菜单「添加到主屏幕」安装为 PWA 后，打开即默认原生横屏全屏（`web/manifest.webmanifest` 已配置 `orientation: "landscape"`、`display: "standalone"`）。
- **一键横屏全屏与竖屏引导**：移动端顶栏提供 **`横屏全屏`** 一键切换按钮；竖屏访问时主图顶部自动弹出非阻塞 **`一键横屏全屏`** 引导条（可随时关闭）。
- **横竖屏自适应布局**：
  - **手机横屏**：保留 **`172px` 窄版左侧榜单常驻**，便于逐只快速点选，并自动隐藏画图工具栏以最大化 K 线视野；
  - **手机竖屏**：默认收起左侧榜单，点击左上角展开为浮层抽屉，点选标的后自动收回。
- **兼容性提示**：iOS Safari / 微信内置浏览器若受系统限制无法由网页直接锁定横屏，可关闭系统「竖排方向锁定」后横置手机，或「添加到主屏幕」获得最佳全屏体验。

---

## 快捷键说明

| 快捷键 | 功能说明 |
| :--- | :--- |
| `↑` / `↓` 或小键盘 `8` / `2` | 切换上 / 下一个标的 |
| `←` / `→` 或小键盘 `4` / `6` | 循环切换周期（`1M` / `1w` / `1d` / `1h`） |
| `Ctrl + ←` / `→`（macOS：`Cmd + ←` / `→`） | 循环切换板块（ETF / 行业板块 / 主要指数） |
| `1` / `2` / `3` / `4` | 直达 `1M` / `1w` / `1d` / `1h` 周期 |
| `Esc` | 关闭当前弹出面板并取消选中结构高亮 |

---

## AI Agent & 多模态接入指南

本项目内置面向 LLM / AI Agent 与多模态视觉模型的标准静态数据层与纯净看盘视图（部署路径位于站点根目录下，源码对应 `web/` 目录）：

### 1. 标准入口与规范文档

- **标准索引入口**：[`web/llms.txt`](web/llms.txt)（在线路径 `/llms.txt`），汇总三层数据路径、URL 直达参数与 CLI 用法；
- **机器可读词典**：[`web/data/agent/schema.json`](web/data/agent/schema.json)（在线路径 `data/agent/schema.json`），定义全部字段含义、4 类近价交互、6 档关键度打分、`shared_vp` 三元组解包公式与双归一化资金流背离公式；
- **逐像素视觉图例**：[`web/data/agent/visual_legend.md`](web/data/agent/visual_legend.md)（在线路径 `data/agent/visual_legend.md`），与前端 `web/primitives/*.js` 严格对齐的配色、线型、极值高亮与图层视觉规范；
- **价格行为决策指南**：[`web/data/agent/pa_guide.md`](web/data/agent/pa_guide.md)（在线路径 `data/agent/pa_guide.md`），提供主信号与辅助信号判定、左右侧买点、盈亏比（R:R）估算及顺大顺小/剔除规则。

### 2. 三层无损数据架构

1. **Layer 1 · 全市场索引（`data/agent/universe_map.json`）**：覆盖全 **241** 只核心标的（120 ETF + 90 行业 + 31 指数），提供多周期趋势、6 档关键度、动量/反转多因子、资金流背离信号与相似走势聚类（**AI 边界红线**：大盘/指数仅作客观原始数据供人类交易员研判，AI 严禁分析大盘、严禁贴防御/中性/进攻标签或给仓位建议，仅客观分析 ETF 与同花顺行业板块），支持毫秒级初筛；
2. **Layer 2 · 单标的全景视图（`data/agent/charts/{id}.md`）**：241 份紧凑 Markdown 全景图，包含上下价位阶梯（`R3~R1` / `S1~S3`）、4 周期 ZigZag 结构链、筹码分布（VP）及最近 `20日 / 12周 / 8月 / 16小时` 紧凑 K 线（OHLCV + 量比 + 影线）；
3. **Layer 3 · 原始无损明细（`data/latest_report.json` + `data/bundle_{b}.json` + `data/symbols/{id}.json` + `data/history_1d/{id}.json` + `data/ths_fund_flow_history.json`）**：提供全量 `1M / 1w / 1d（近 400 根）/ 1h` K 线、完整 `key_levels`、`patterns`、`shared_vp`、更早期日线历史、同花顺 90 行业 30 日资金流快照，以及 `update_mode`（`intraday` / `post_close`）、`snapshot_slot`（`10:30` / `11:30` / `14:00` / `15:00` / `close`）与 `data_version` 元数据。

### 3. 多模态纯净截屏直达与配套 CLI 工具

- **纯净截屏直达 URL**：支持通过查询参数直达指定标的、周期并开启大周期叠加与无干扰纯净模式（自动隐藏侧边栏与无关控件，专为多模态 VLM 截屏识图设计）：
  ```text
  ?board={etf|sector|index}&symbol={id}&tf=1d&higher_tf=1&clean=1
  ```
- **命令行筛选与看盘工具（`scripts/agent_radar.py`）**：
  ```powershell
  # 查看 31 只指数原始客观数据列表
  python scripts/agent_radar.py --board index --limit 31
  # 按板块、关键度等条件筛选与排序
  python scripts/agent_radar.py --board etf --sort score --limit 10
  # 输出单标的 Layer 2 Markdown 全景图 / Layer 3 无损 JSON
  python scripts/agent_radar.py --chart 159930
  python scripts/agent_radar.py --raw 159930
  ```
- **无头 Playwright 批量截屏工具（`scripts/render_agent_chart.py`）**：
  ```powershell
  # 自动拉起本地静态服务并批量渲染纯净 K 线截图
  python scripts/render_agent_chart.py --symbols 588000,159930 --tfs 1d,1w --out-dir tmp/charts
  ```

---

## 目录结构

```text
.
├── .github/workflows/
│   ├── daily_1530.yml          # GitHub Actions 交易日 15:30 盘后三阶段自动化流水线
│   ├── deploy_pages.yml        # GitHub Actions 极速前端 Pages 自动部署（监听 web/** 与 data/watchlist/**）
│   └── intraday_1h.yml         # GitHub Actions 盘中 2-job 1h 快照（9 个错峰过时自检时点：10:32~15:17）
├── config/
│   ├── etf_universe.json       # 120 只核心低相关 ETF 列表
│   ├── etf_extra_universe.json # 1,486 只库外全 A 股可投资非货币 ETF 列表
│   ├── sector_universe.json    # 90 个同花顺细分行业列表（含去重标记与 best_etf 映射）
│   ├── index_universe.json     # 31 个 A/港/美及商品·海外基准指数列表
│   └── settings.json           # 周期、评分权重、AI 复核开关等全局配置
├── data/
│   ├── ths_fund_flow_history.json # 同花顺行业 30 日滚动资金流快照
│   └── watchlist/              # 盯盘与重点跟踪池（active_watchlist.json 等）
├── docs/
│   ├── screenshots/            # README 预览截图
│   └── TASK_SPEC.md            # 系统规格与设计说明
├── scripts/
│   ├── agent_radar.py          # AI Agent 三层数据命令行筛选与全景导出工具
│   ├── check_intraday_stale.py # 盘中 1h 快照过时自检脚本（比对 latest_1h_bar_time，9 个盘中时点防漏更）
│   ├── check_postclose_ready.py # 15:30 盘后快照就绪校验脚本（校验 update_mode == "post_close"）
│   ├── cloudflare_cron_worker.js # 可选零延迟 Cloudflare Workers Cron 触发模板（workflow_dispatch）
│   ├── launch_viewer.ps1       # 本地看盘服务启动脚本
│   ├── register_task.ps1       # Windows 计划任务注册脚本（可选 15:30 本地定时）
│   ├── render_agent_chart.py   # 无头 Playwright 纯净 K 线批量截屏工具（多模态用）
│   └── run_1530.ps1            # 本地定时跑批入口脚本
├── src/
│   ├── data/                   # 多源行情拉取、清洗与缓存
│   ├── pipeline/               # 日常跑批导出（run_daily.py）、Agent 导出（agent_export.py）与本地服务（server.py）
│   └── price_action/           # 拐点识别、水平区间、形态斜线、筹码分布、多因子与打分引擎
├── tests/
│   ├── test_data_invariants.py # 数据一致性与因果不变量测试
│   ├── test_intraday_snapshot.py # 盘中快照合成、除权防误报、高周期对齐与 CI 工作流测试
│   ├── test_pa_invariants.py   # 价格行为结构与评分不变量测试
│   └── visual_audit.py         # 图形绘制与视觉回归审计脚本
├── web/
│   ├── data/                   # 导出数据包（symbols/、history_1d/、latest_report.json、ths_fund_flow_history.json 等）
│   │   └── agent/              # AI Agent 数据层（universe_map.json、schema.json、visual_legend.md、pa_guide.md、charts/）
│   ├── indicators/             # 离线指标计算
│   ├── primitives/             # Lightweight Charts 自定义图层（水平区、斜线形态、筹码、极端PA高亮、手绘批注等）
│   ├── vendor/                 # Lightweight Charts 独立运行时
│   ├── app.js / cache_worker.js / index.html / styles.css / sw.js / manifest.webmanifest / icon.svg
│   └── llms.txt                # AI Agent 标准数据层入口索引
├── LICENSE
├── requirements.txt
└── start_viewer.bat            # Windows 一键启动本地看盘看板
```

---

## 本地运行与测试

### 1. 环境准备

```powershell
pip install -r requirements.txt
```

### 2. 一键启动本地看盘前端

双击根目录 `start_viewer.bat`（或在终端运行 `.\scripts\launch_viewer.ps1`），脚本会自动检测 `http://127.0.0.1:8765` 并启动 `src.pipeline.server`，随后打开默认浏览器。本地页面右上角支持 **「立即刷新最新行情」**。

### 3. 手动跑批命令

```powershell
# 全量跑批（联网拉取最新行情 + 清洗校验 + 4周期打分导出）
python -m src.pipeline.run_daily --full

# 快速重算（仅基于本地 data/cache/ 缓存，不联网）
python -m src.pipeline.run_daily --skip-fetch

# 临时开启 AI 结构复核（需设置环境变量 ETF_RADAR_AI_API_KEY，受每日上限保护）
python -m src.pipeline.run_daily --full --ai
```

### 4. 运行自动化测试

```powershell
python -m pytest tests -q
```

<details>
<summary>可选：Windows 本地 15:30 定时任务与 AI 复核配置</summary>

- **本地定时任务**（仅周一至周五 15:30 触发，日志覆盖写入 `logs/latest_run.log`）：
  ```powershell
  powershell -ExecutionPolicy Bypass -File .\scripts\register_task.ps1 -WhatIf
  powershell -ExecutionPolicy Bypass -File .\scripts\register_task.ps1
  ```
- **可选 AI 控量复核**：默认关闭（`config/settings.json` 中 `ai_review.enabled: false`），可 100% 离线运行。如需开启，配置环境变量 `ETF_RADAR_AI_API_KEY` 并将 `enabled` 设为 `true`（或命令行传入 `--ai`），每日受 `max_ai_calls_per_day` 上限保护。

</details>

---

## 免责声明

本项目所有数据抓取、技术形态识别、多因子评分与图表展示仅供个人量化研究与技术分析学习参考，**不构成任何投资建议或买卖依据**。市场有风险，投资需谨慎。

## License

[MIT](LICENSE) © 2026 [shijiaoziya](https://github.com/shijiaoziya)
