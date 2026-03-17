# TradeSoul System - TODO List

## 已完成任务 (Completed)
- [x] 初始化项目基础目录结构。
- [x] 编写 `etl_engine.py` (构建 SQLite 底层数据库与高容错 CSV 清洗入库)。
- [x] 编写 `risk_calc.py` (底仓成本重算与高可用实时行情获取)。
- [x] 编写 `app.py` (Streamlit 严肃风控看板与交易日记录入交互)。

## 待办任务 (Pending)
- [x] 建立项目规范与状态管理 (`PROJECT_STATE.md`, `TODO.md`, `SCHEMA.md`)。
- [x] 初始化 AI 灵魂文件 `SOUL.md` 和 `Memory.md`。
- [x] 编写 `llm_agent.py` (构建提示词与本地 OpenClaw API 交互逻辑，解析更新记忆)。
- [x] 在 `app.py` 中接入复盘触发按钮，联动 `llm_agent.py` 展示 AI 审查报告。

## 最新进展 (Recent Updates)
- [x] 重构前端架构，使用 Tabs 细分当前持仓、历史持仓与所有操作记录视图。
- [x] 修复 `current_volume` 计算逻辑，过滤已清仓股票。
- [x] 行情数据源从 akshare 迁移至更稳定的 tushare。
- [x] 升级 `etl_engine.py` 实现 `data_raw` 文件夹全量自动扫库及防重数据（UPSERT/IGNORE）。
- [x] 清理无用测试文件，初始化本地 Git 仓库并准备推送到 GitHub。
