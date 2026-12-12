# 三板块价格行为学关键位雷达系统

面向 **120 只高流动性 A 股场内 ETF**、**52 个 A 股行业板块** 与 **21 个 A/港/美主要指数** 的多周期（周线 `1w` / 日线 `1d` / 1小时 `1h`）价格行为学关键位监测、共振打分与可视化看板系统。

---

## 1. 云端在线访问（推荐，免开机每日 15:30 自动更新）

- **在线看板网址**：<https://shijiaoziya.github.io/etf-price-action-alert/>
- **自动更新机制**：GitHub Actions 每个交易日（周一至周五）北京时间 **15:30** 自动拉取最新行情、执行三周期价格行为学计算，并发布至 GitHub Pages。
- **手动立即更新**：如需盘中或非 15:30 立即重算，打开仓库的 **Actions → Daily 15:30 ETF Price Action Radar → Run workflow**，等待约 1~2 分钟完成部署后刷新网页即可。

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

> 每次跑批均**直接覆盖** `web/data/latest_report.json`（含 `boards.etf` / `boards.sector` / `boards.index`）与 `web/data/symbols/<id>.json`，不保留历史快照。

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
