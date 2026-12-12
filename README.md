# 三板块价格行为学关键位雷达系统

面向 **120 只高流动性 A 股场内 ETF**、**52 个 A 股行业板块** 与 **21 个 A/港/美主要指数** 的多周期（周线 `1w` / 日线 `1d` / 1小时 `1h`）价格行为学关键位监测、共振打分与可视化看板系统。

---

## 1. 云端在线访问（推荐，免开机每日 15:30 自动更新）

- **在线看板网址**：<https://shijiaoziya.github.io/etf-price-action-alert/>
- **三阶段自动更新机制**：GitHub Actions 每个交易日（周一至周五）北京时间 **15:30** 分三阶段自动执行并发布至 GitHub Pages：
  1. `core-boards`：拉取并计算核心三榜（120 只 ETF + 52 个行业板块 + 21 个指数），生成核心数据与全市场库外非货币 ETF 列表；
  2. `extra-etfs`（4 路矩阵分片并行）：并发拉取并分析全市场库外非货币 ETF，输出 `symbols_extra/` 与 400 根前日线分块 `history_1d/`；
  3. `merge-and-deploy`：合并分片生成 `etf_extra_index.json`，校验 `web/` 总大小 `< 900 MB` 后部署至 GitHub Pages。
- **手动立即更新**：如需盘中或非 15:30 立即重算，打开仓库的 **Actions → Daily 15:30 Multi-Board Price Action Radar → Run workflow**，等待部署完成后刷新网页即可。

---

## 2. 本地一键启动（离线/本地兜底）

直接双击项目根目录下的：

```text
start_viewer.bat
```

脚本会自动检测本地服务 `http://127.0.0.1:8765` 是否已运行：
- 若未运行，自动在后台启动 `src.pipeline.server`；
- 自动调用系统默认浏览器打开看板页面 `http://127.0.0.1:8765`。

本地看板页面右上角 **「立即刷新最新行情」** 按钮支持直接触发后端全量拉取与重算。

---

## 3. 本地手动跑批命令

在 PowerShell（工作目录 `d:\做单提醒`）中执行：

- **全量跑批（联网拉取三板块最新行情 + 清洗校验 + 三周期打分导出）**：
  ```powershell
  E:\Python\python.exe -m src.pipeline.run_daily --full
  ```
- **快速重算（仅基于本地 `data/cache/` 三板块缓存，不联网）**：
  ```powershell
  E:\Python\python.exe -m src.pipeline.run_daily --skip-fetch
  ```
- **临时开启 AI 复核（仅限每榜 Top 25，受每日上限保护）**：
  ```powershell
  E:\Python\python.exe -m src.pipeline.run_daily --full --ai
  ```

> 每次跑批均**直接覆盖** `web/data/latest_report.json`（含 `boards.etf` / `boards.sector` / `boards.index`）、各板块紧凑打包文件（`web/data/bundle_etf.json`、`web/data/bundle_sector.json`、`web/data/bundle_index.json`）与 `web/data/symbols/<id>.json`，不保留历史快照。

---

## 4. 多因子排序与极速本地缓存

- **多因子横截面打分（动量 / 反转）**：基于各板块全量日线历史计算严格因果的 8 个子因子，并在板块内做横截面标准化与 `[0, 100]` 校准，生成 **动量评分**（`momentum_score`：波动率调整收益、趋势平滑度、近 250 日新高接近度、均线/量能趋势确认）与 **反转评分**（`reversal_score`：短期超卖、均线/布林偏离、RSI14 与下影线企稳、20 日回撤衰竭），支持前端按 **关键度 / 涨幅 / 动量 / 反转** 一键排序。
- **板块紧凑打包与 IndexedDB 本地缓存**：流水线同步导出 `compact_v1` 格式的板块打包文件 `web/data/bundle_<board>.json`（K 线 6 元组数组压缩 + `shared_vp` `tuple3` 筹码分布去重压缩 + 剔除前端未使用冗余字段），单个 `web/data/symbols/<id>.json` 同步采用紧凑格式输出，前端切换板块时自动预热并持久化至浏览器 **IndexedDB**，实现标间切换毫秒级秒开；若打包未就绪则自动降级按需拉取 `web/data/symbols/<id>.json`。
- **全市场库外 ETF 检索与日线历史分块懒加载**：支持在 ETF 榜搜索框检索全市场非货币库外 ETF（`etf_extra_index.json` + `symbols_extra/<id>.json`，搜索结果严格保持库内 ETF 置顶）；日线主包仅保留近 400 根（约 1.6 年）K 线，更早历史按需从 `web/data/history_1d/<id>.json` 无缝懒加载并持久化至 IndexedDB。

---

## 4. 本地每日 15:30 自动定时跑批（可选）

在 PowerShell 中执行注册脚本（仅支持周一至周五 15:30 自动触发）：

```powershell
# 先预览（不会实际写入计划任务）
powershell -ExecutionPolicy Bypass -File .\scripts\register_task.ps1 -WhatIf

# 正式注册计划任务 ETF_KeyLevels_Daily_1530
powershell -ExecutionPolicy Bypass -File .\scripts\register_task.ps1
```

- 若提示权限不足，请以**管理员身份**打开 PowerShell 后再执行上述命令。
- 定时任务会调用 `scripts\run_1530.ps1`，并将最新一次运行日志覆盖写入 `logs\latest_run.log`。

---

## 5. 可选 AI 控量复核配置

系统默认关闭外网 AI 依赖（`config/settings.json` 中 `ai_review.enabled: false`），可 100% 离线独立运行。

如需对每日共振排名 **Top 25**（`max_ai_calls_per_day: 25`）开启大模型结构复核：
1. 在系统环境变量中配置 API Key（默认环境变量名 `ETF_RADAR_AI_API_KEY`）：
   ```powershell
   $env:ETF_RADAR_AI_API_KEY = "sk-your-api-key"
   ```
2. 将 `config/settings.json` 中的 `"enabled": false` 改为 `"enabled": true`（或跑批时附加 `--ai` 参数）。
3. 如使用兼容 OpenAI 接口的自定义网关，可在 `config/settings.json` 的 `ai_review` 中追加 `"base_url"` 字段。
