# Database Schema (`trading_data.db`)

当前的数据库包含三张核心表。未来的所有 SQL 查询、数据插入及状态计算必须严格遵循以下字段结构与数据类型：

## 1. transactions (流水表)
记录所有的客观交易流水动作。
- `id` INTEGER PRIMARY KEY AUTOINCREMENT
- `trade_time` DATETIME NOT NULL (交易时间)
- `stock_code` TEXT NOT NULL (证券代码，6位字符串格式，如 '000001')
- `stock_name` TEXT NOT NULL (证券名称)
- `operation` TEXT NOT NULL CHECK(operation IN ('买入', '卖出')) (操作方向)
- `volume` INTEGER NOT NULL (成交数量)
- `avg_price` REAL NOT NULL (成交均价)
- `amount` REAL NOT NULL (成交金额)
- `commission` REAL DEFAULT 0.0 (手续费)
- `stamp_duty` REAL DEFAULT 0.0 (印花税)
- `transaction_id` TEXT UNIQUE NOT NULL (成交编号，券商流水唯一标识，用于防重复入库)

## 2. positions (持仓表)
记录当前的实时底仓及移动平均成本。
- `stock_code` TEXT PRIMARY KEY (证券代码)
- `stock_name` TEXT NOT NULL (证券名称)
- `current_volume` INTEGER NOT NULL CHECK(current_volume >= 0) (当前剩余持仓总量)
- `avg_cost` REAL NOT NULL (移动平均持仓成本，包含历史印花税与手续费摊薄)

## 3. journals (日志表)
记录交易者针对每一笔交易主观写下的逻辑日志。
- `id` INTEGER PRIMARY KEY AUTOINCREMENT
- `transaction_id` TEXT NOT NULL (外键，关联 transactions 表的唯一成交编号)
- `subjective_logic` TEXT NOT NULL (交易者录入的主观操作逻辑)
- `emotion_tag` TEXT (情绪标签，预留字段)
- `system_score` INTEGER (系统评分，预留字段)
- `created_at` DATETIME DEFAULT CURRENT_TIMESTAMP (日志创建系统时间)
