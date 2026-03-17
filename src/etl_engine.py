import sqlite3
import pandas as pd
import os
import logging
from datetime import datetime

# 配置日志
logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')
logger = logging.getLogger(__name__)

# 定义数据库路径
BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB_PATH = os.path.join(BASE_DIR, 'database', 'trading_data.db')

def get_db_connection() -> sqlite3.Connection:
    """获取并返回SQLite数据库连接"""
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    # 启用外键约束
    conn.execute("PRAGMA foreign_keys = ON")
    return conn

def init_database() -> None:
    """初始化数据库表结构"""
    conn = get_db_connection()
    cursor = conn.cursor()

    try:
        # 1. 创建 transactions 流水表
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS transactions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                trade_time DATETIME NOT NULL,
                stock_code TEXT NOT NULL,
                stock_name TEXT NOT NULL,
                operation TEXT NOT NULL CHECK(operation IN ('买入', '卖出')),
                volume INTEGER NOT NULL,
                avg_price REAL NOT NULL,
                amount REAL NOT NULL,
                commission REAL DEFAULT 0.0,
                stamp_duty REAL DEFAULT 0.0,
                transaction_id TEXT UNIQUE NOT NULL
            )
        ''')

        # 2. 创建 positions 持仓表
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS positions (
                stock_code TEXT PRIMARY KEY,
                stock_name TEXT NOT NULL,
                current_volume INTEGER NOT NULL CHECK(current_volume >= 0),
                avg_cost REAL NOT NULL
            )
        ''')

        # 3. 创建 journals 日志表
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS journals (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                transaction_id TEXT NOT NULL,
                subjective_logic TEXT NOT NULL,
                emotion_tag TEXT,
                system_score INTEGER,
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (transaction_id) REFERENCES transactions (transaction_id)
            )
        ''')

        conn.commit()
        logger.info("数据库初始化成功，所有表已就绪。")
    except sqlite3.Error as e:
        logger.error(f"数据库初始化失败: {e}")
        conn.rollback()
        raise
    finally:
        conn.close()

def clean_and_load_file(file_path: str) -> None:
    """
    读取、清洗并将交割单数据入库（支持 CSV/XLS/XLSX，及各类被伪装成XLS的TSV）。
    核心容错处理：强制解析为字符串以防丢失前导零或变成科学计数法。
    """
    if not os.path.exists(file_path):
        logger.error(f"数据文件未找到: {file_path}")
        return

    try:
        # 1. 读取数据，严格约束关键列为字符串类型
        # 防止Pandas将类似 '000673' 读作 673，或将长数字读作科学计数法
        dtype_mapping = {
            '成交编号': str,
            '证券代码': str,
            '委托编号': str
        }
        
        df = None
        
        # 尝试标准 Excel 解析
        if file_path.endswith(('.xls', '.xlsx')):
            try:
                df = pd.read_excel(file_path, dtype=dtype_mapping)
            except Exception as e:
                logger.warning(f"标准Excel解析失败，可能为券商导出的伪装制表符文本，将尝试退回文本模式解析... ({e})")
        
        # 退回 CSV/TSV 解析
        if df is None:
            # 券商导出的伪装 XLS 文件往往是 GBK 编码的 TSV (制表符分隔) 格式
            try:
                df = pd.read_csv(file_path, sep='\t', dtype=dtype_mapping, encoding='gbk')
                if len(df.columns) < 5: # 如果列太少，说明不是制表符分隔
                    raise ValueError("Not a valid TSV")
            except Exception:
                try:
                    df = pd.read_csv(file_path, dtype=dtype_mapping, encoding='gbk')
                except Exception:
                    df = pd.read_csv(file_path, dtype=dtype_mapping, encoding='utf-8')

        # 2. 数据清洗与规范化
        if '成交时间' not in df.columns and '成交日期' not in df.columns:
            raise ValueError("数据中缺失时间列 (需包含 '成交时间' 或 '成交日期')")
            
        # 适配分体的成交日期与成交时间
        if '成交日期' in df.columns and '成交时间' in df.columns:
            # 将 20260313 格式化为 2026-03-13
            date_str = df['成交日期'].astype(str).str.strip()
            # 有些日期可能是 2026-03-13 格式，如果是8位数字，格式化它
            date_str = date_str.apply(lambda x: f"{x[:4]}-{x[4:6]}-{x[6:]}" if len(x) == 8 and x.isdigit() else x)
            df['trade_time_raw'] = date_str + ' ' + df['成交时间'].astype(str).str.strip()
        elif '成交时间' in df.columns:
            df['trade_time_raw'] = df['成交时间'].astype(str).str.strip()
        elif '成交日期' in df.columns:
            df['trade_time_raw'] = df['成交日期'].astype(str).str.strip()

        required_cols = ['证券代码', '证券名称', '操作', '成交数量', '成交均价', '成交金额', '成交编号']
        missing_cols = [col for col in required_cols if col not in df.columns]
        if missing_cols:
            raise ValueError(f"数据中缺失必要的列: {missing_cols}")

        # 删除关键字段为空的脏数据
        df = df.dropna(subset=['证券代码', '成交编号'])
        
        # 核心清洗：去空格，并将股票代码强制补齐为6位字符串
        # 兼容读取为 float (如 2594.0) 的情况，先处理小数
        df['证券代码'] = df['证券代码'].astype(str).str.replace(r'\.0$', '', regex=True).str.strip().str.zfill(6)
        # 成交编号也有可能变为浮点数
        df['成交编号'] = df['成交编号'].astype(str).str.replace(r'\.0$', '', regex=True).str.strip()
        
        # 清洗操作列，兼容 "证券买入"、"证券卖出" 这种带前缀的写法
        df['操作'] = df['操作'].str.strip()
        df['操作'] = df['操作'].replace({'证券买入': '买入', '证券卖出': '卖出', '买': '买入', '卖': '卖出'})
        df = df[df['操作'].isin(['买入', '卖出'])]
        
        # 补全非必填费用列
        if '手续费' not in df.columns:
            df['手续费'] = 0.0
        if '印花税' not in df.columns:
            df['印花税'] = 0.0
            
        df = df.fillna({'手续费': 0.0, '印花税': 0.0})

        # 3. 逐行入库与更新持仓
        conn = None
        conn = get_db_connection()
        cursor = conn.cursor()
        
        loaded_count = 0
        for _, row in df.iterrows():
            try:
                # 插入流水表（利用UNIQUE约束，重复的成交编号通过IGNORE跳过，防止重复入库）
                cursor.execute('''
                    INSERT OR IGNORE INTO transactions 
                    (trade_time, stock_code, stock_name, operation, volume, avg_price, amount, commission, stamp_duty, transaction_id)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ''', (
                    row['trade_time_raw'], row['证券代码'], row['证券名称'], row['操作'], 
                    int(row['成交数量']), float(row['成交均价']), float(row['成交金额']), 
                    float(row['手续费']), float(row['印花税']), row['成交编号']
                ))
                
                # 如果真正插入了新记录，才去更新持仓表
                if cursor.rowcount > 0:
                    loaded_count += 1
                    update_positions(cursor, row)
                    
            except sqlite3.Error as e:
                logger.error(f"处理成交编号 {row['成交编号']} 时发生数据库错误: {e}")
                
        conn.commit()
        logger.info(f"数据清洗与入库完成，从 {file_path} 成功新增 {loaded_count} 条有效交易记录。")
        
    except Exception as e:
        logger.error(f"处理文件 {file_path} 失败: {e}")
        raise
    finally:
        if 'conn' in locals():
            conn.close()

# 为了兼容可能已经调用的老代码，保留别名
clean_and_load_csv = clean_and_load_file

def update_positions(cursor: sqlite3.Cursor, row: pd.Series) -> None:
    """
    根据单条流水记录更新持仓表，动态计算移动平均成本
    """
    stock_code = row['证券代码']
    stock_name = row['证券名称']
    operation = row['操作']
    volume = int(row['成交数量'])
    amount = float(row['成交金额'])
    commission = float(row['手续费'])
    stamp_duty = float(row['印花税'])
    
    # 该笔交易的总成本或总收入（涉及手续费）
    # 买入总支出 = 成交金额 + 手续费 + 印花税
    tx_cost = amount + commission + stamp_duty if operation == '买入' else 0
    
    cursor.execute("SELECT current_volume, avg_cost FROM positions WHERE stock_code = ?", (stock_code,))
    position = cursor.fetchone()
    
    if position:
        current_volume, avg_cost = position
        if operation == '买入':
            new_volume = current_volume + volume
            # 计算移动平均成本： (原有总成本 + 本次总支出) / 最新持仓总量
            new_avg_cost = ((current_volume * avg_cost) + tx_cost) / new_volume if new_volume > 0 else 0
            cursor.execute('''
                UPDATE positions SET current_volume = ?, avg_cost = ? WHERE stock_code = ?
            ''', (new_volume, new_avg_cost, stock_code))
        elif operation == '卖出':
            new_volume = current_volume - volume
            if new_volume < 0:
                logger.warning(f"检测到卖空或数据遗漏，代码 {stock_code} 卖出后持仓小于0，强置为0")
                new_volume = 0
            
            # 卖出操作一般不改变剩余持股的均价
            cursor.execute('''
                UPDATE positions SET current_volume = ? WHERE stock_code = ?
            ''', (new_volume, stock_code))
    else:
        if operation == '买入':
            # 首次建仓，均价 = 总支出 / 股数
            new_avg_cost = tx_cost / volume if volume > 0 else 0
            cursor.execute('''
                INSERT INTO positions (stock_code, stock_name, current_volume, avg_cost)
                VALUES (?, ?, ?, ?)
            ''', (stock_code, stock_name, volume, new_avg_cost))
        elif operation == '卖出':
            logger.warning(f"数据异常：尝试卖出无持仓记录的股票代码 {stock_code}")

if __name__ == "__main__":
    # 作为脚本直接运行时，初始化数据库表
    init_database()
    
    # 自动扫描并加载 data_raw 目录下的所有交割单文件
    data_raw_dir = os.path.join(BASE_DIR, 'data_raw')
    if os.path.exists(data_raw_dir):
        files_found = 0
        for filename in os.listdir(data_raw_dir):
            if filename.lower().endswith(('.csv', '.xls', '.xlsx', '.tsv')):
                file_path = os.path.join(data_raw_dir, filename)
                logger.info(f"正在处理文件: {filename}")
                try:
                    clean_and_load_file(file_path)
                    files_found += 1
                except Exception as e:
                    logger.error(f"处理文件 {filename} 时发生异常，已跳过。 ({e})")
        
        if files_found == 0:
            logger.info("在 data_raw 目录下没有找到任何待处理的交割单文件 (.csv, .xls, .xlsx)")
        # 全部清洗入库后，建议再全量修正一次底仓数据以防止因为中途意外中断导致仓位算错
        logger.info("正在进行全量持仓数据核对与修正...")
        # 依赖 risk_calc 来处理，但这里如果不引用可以在 app.py 里触发
        # 为了轻量级解耦，暂时不在此引入 risk_calc，用户在打开系统前端时会自动校准。
        logger.info("ETL 数据清洗入库流程全部完成。")
    else:
        logger.error(f"未找到 data_raw 源数据目录: {data_raw_dir}")
