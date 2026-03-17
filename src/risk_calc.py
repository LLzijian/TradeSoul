import sqlite3
import pandas as pd
import tushare as ts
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
    """获取数据库连接"""
    return sqlite3.connect(DB_PATH)

def calculate_current_positions() -> None:
    """
    根据 transactions (流水表) 全量重新计算当前持仓和平均成本。
    并将结果（仅保留 current_volume > 0 的标的）更新覆盖到 positions 表中。
    这保证了持仓数据的绝对一致性和鲁棒性。
    """
    conn = get_db_connection()
    try:
        # 按照交易时间严格升序读取所有流水
        df_trans = pd.read_sql("SELECT * FROM transactions ORDER BY trade_time ASC", conn)
        
        positions_dict = {} # 结构: stock_code -> {'stock_name': name, 'volume': int, 'total_cost': float, 'avg_cost': float}
        
        for _, row in df_trans.iterrows():
            code = row['stock_code']
            name = row['stock_name']
            op = row['operation']
            vol = int(row['volume'])
            amount = float(row['amount'])
            comm = float(row['commission'])
            stamp = float(row['stamp_duty'])
            
            if code not in positions_dict:
                positions_dict[code] = {
                    'stock_name': name, 
                    'volume': 0, 
                    'total_cost': 0.0, 
                    'avg_cost': 0.0
                }
                
            pos = positions_dict[code]
            
            if op == '买入':
                # 买入总成本 = 成交金额 + 手续费 + 印花税
                cost = amount + comm + stamp
                pos['volume'] += vol
                pos['total_cost'] += cost
                # 重新计算移动平均成本
                if pos['volume'] > 0:
                    pos['avg_cost'] = pos['total_cost'] / pos['volume']
            elif op == '卖出':
                pos['volume'] -= vol
                if pos['volume'] <= 0:
                    # 卖完或异常卖空，清空持仓与成本
                    pos['volume'] = 0
                    pos['total_cost'] = 0.0
                    pos['avg_cost'] = 0.0
                else:
                    # 卖出不改变剩余持仓的移动平均成本，但总成本需按比例扣减
                    pos['total_cost'] = pos['avg_cost'] * pos['volume']

        # 将计算结果全量覆盖更新到 positions 表
        cursor = conn.cursor()
        cursor.execute("DELETE FROM positions") # 清空旧表
        
        update_count = 0
        for code, pos in positions_dict.items():
            if pos['volume'] > 0:
                cursor.execute('''
                    INSERT INTO positions (stock_code, stock_name, current_volume, avg_cost)
                    VALUES (?, ?, ?, ?)
                ''', (code, pos['stock_name'], pos['volume'], pos['avg_cost']))
                update_count += 1
                
        conn.commit()
        logger.info(f"底仓计算完成，共计 {update_count} 只标的有持仓，已更新至数据库。")
        
    except Exception as e:
        logger.error(f"计算底仓数据时发生严重异常: {e}")
        conn.rollback()
    finally:
        conn.close()

# Initialize Tushare with user token
ts.set_token('ab52ce7f32e4fbb8079b63d606bdb9a1bfadf7d3f51f27bfa01859a8')
pro = ts.pro_api()

def _format_ts_code(code: str) -> str:
    """将6位股票代码转换为Tushare格式 (例如 000001 -> 000001.SZ)"""
    code = str(code).zfill(6)
    if code.startswith('6'):
        return f"{code}.SH"
    elif code.startswith('8') or code.startswith('4'):
        return f"{code}.BJ"
    else:
        return f"{code}.SZ"

def get_realtime_quotes(stock_codes_list: list) -> dict:
    """
    接入 Tushare 获取传入股票列表的 A 股实时现价。
    包含严密的异常处理，保证无论网络如何都不导致系统崩溃。
    
    返回字典结构:
    {
        '000001': {'现价': 10.50, '昨收': 10.30},
        ...
    }
    """
    if not stock_codes_list:
        return {}
    
    result = {}
    try:
        # Tushare 的实时行情接口不太稳定，推荐使用 pro.daily 获取最新收盘价代替实时价，或者尝试通用行情
        # 这里尝试获取所有需要的股票最新日线数据
        ts_codes = ",".join([_format_ts_code(c) for c in stock_codes_list])
        
        # 获取最新一个交易日的数据。如果不指定日期，默认取最近一天。
        # 为了防范休市或停牌，我们可以取最近一天的全市场行情，然后在本地匹配
        # 这里为了稳定，我们通过查询最近几个交易日的数据来确保能拿到现价
        import datetime
        end_date = datetime.datetime.now().strftime('%Y%m%d')
        start_date = (datetime.datetime.now() - datetime.timedelta(days=10)).strftime('%Y%m%d')
        
        # 批量获取多只股票的数据
        df_daily = pro.daily(ts_code=ts_codes, start_date=start_date, end_date=end_date)
        
        if df_daily is not None and not df_daily.empty:
            # 取每只股票最新的一条记录
            df_latest = df_daily.sort_values('trade_date', ascending=False).groupby('ts_code').first().reset_index()
            
            for code in stock_codes_list:
                ts_code = _format_ts_code(code)
                stock_data = df_latest[df_latest['ts_code'] == ts_code]
                
                if not stock_data.empty:
                    price = float(stock_data.iloc[0]['close'])
                    pre_close = float(stock_data.iloc[0]['pre_close'])
                    
                    result[code] = {
                        '现价': price,
                        '昨收': pre_close
                    }
                else:
                    # 接口查不到对应代码
                    result[code] = {'现价': 0.0, '昨收': 0.0}
        else:
            # 数据为空时兜底
            for code in stock_codes_list:
                result[code] = {'现价': 0.0, '昨收': 0.0}
                
    except Exception as e:
        logger.error(f"通过 Tushare 接口获取行情失败: {e}")
        # 终极保底：一切皆崩时返回 0，由前端按“成本价”兜底计算盈亏
        for code in stock_codes_list:
            result[code] = {'现价': 0.0, '昨收': 0.0}
                
    return result

if __name__ == "__main__":
    # 测试一下计算逻辑
    calculate_current_positions()
