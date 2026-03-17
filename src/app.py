import streamlit as st
import pandas as pd
import sqlite3
import os
import logging
from datetime import date, timedelta
from risk_calc import calculate_current_positions, get_realtime_quotes
from llm_agent import build_review_context, call_local_llm, update_memory

logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')
logger = logging.getLogger(__name__)

# ---------------- 配置与初始化 ---------------- #
st.set_page_config(page_title="TradeSoul 交易风控", layout="wide")

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB_PATH = os.path.join(BASE_DIR, 'database', 'trading_data.db')

def get_db_connection():
    return sqlite3.connect(DB_PATH)

# 可选：页面每次加载前主动修正一次最新持仓表
# calculate_current_positions()

# ---------------- 数据加载模块 ---------------- #
@st.cache_data(ttl=60)
def load_current_positions():
    """读取当前有持仓的数据"""
    conn = get_db_connection()
    df_pos = pd.read_sql("SELECT * FROM positions WHERE current_volume > 0", conn)
    conn.close()
    return df_pos

@st.cache_data(ttl=60)
def load_historical_positions():
    """计算历史持仓记录 (曾经买过但目前已经有卖出记录的股票表现)"""
    conn = get_db_connection()
    # 提取所有买入和卖出的汇总信息
    query = """
    SELECT 
        stock_code, 
        stock_name,
        SUM(CASE WHEN operation='买入' THEN volume ELSE 0 END) as total_buy_vol,
        SUM(CASE WHEN operation='卖出' THEN volume ELSE 0 END) as total_sell_vol,
        SUM(CASE WHEN operation='买入' THEN amount+commission+stamp_duty ELSE 0 END) as total_buy_cost,
        SUM(CASE WHEN operation='卖出' THEN amount-commission-stamp_duty ELSE 0 END) as total_sell_income,
        MIN(CASE WHEN operation='买入' THEN trade_time END) as first_buy_time,
        MAX(CASE WHEN operation='卖出' THEN trade_time END) as last_sell_time
    FROM transactions
    GROUP BY stock_code, stock_name
    HAVING total_sell_vol > 0
    ORDER BY last_sell_time DESC
    """
    df_hist = pd.read_sql(query, conn)
    conn.close()
    
    if not df_hist.empty:
        # 计算买卖均价和已兑现盈亏
        df_hist['avg_buy_price'] = df_hist['total_buy_cost'] / df_hist['total_buy_vol'].replace(0, 1)
        df_hist['avg_sell_price'] = df_hist['total_sell_income'] / df_hist['total_sell_vol'].replace(0, 1)
        # 已兑现盈亏 = 总卖出收入 - (总买入成本 / 总买入量 * 总卖出量)
        df_hist['realized_pnl'] = df_hist['total_sell_income'] - (df_hist['total_buy_cost'] / df_hist['total_buy_vol'].replace(0, 1) * df_hist['total_sell_vol'])
        df_hist['realized_pnl_pct'] = (df_hist['avg_sell_price'] - df_hist['avg_buy_price']) / df_hist['avg_buy_price'] * 100
        
    return df_hist

def load_all_operations():
    """加载所有流水并关联日志字典"""
    conn = get_db_connection()
    query = """
    SELECT 
        t.id as _id,
        t.trade_time as 交易时间,
        t.stock_code as 证券代码,
        t.stock_name as 证券名称,
        t.operation as 操作,
        t.volume as 成交数量,
        t.avg_price as 成交均价,
        t.amount as 成交金额,
        t.transaction_id,
        j.subjective_logic as 操作原因
    FROM transactions t
    LEFT JOIN journals j ON t.transaction_id = j.transaction_id
    ORDER BY t.trade_time DESC
    """
    df_ops = pd.read_sql(query, conn)
    conn.close()
    return df_ops

def save_journal(transaction_id, logic):
    """保存或更新复盘日志入库"""
    if not transaction_id or not logic or str(logic).strip() == "":
        return False
        
    conn = get_db_connection()
    cursor = conn.cursor()
    try:
        # 检查是否存在
        cursor.execute("SELECT id FROM journals WHERE transaction_id = ?", (transaction_id,))
        exists = cursor.fetchone()
        
        if exists:
            cursor.execute("UPDATE journals SET subjective_logic = ? WHERE transaction_id = ?", (logic, transaction_id))
        else:
            cursor.execute('''
                INSERT INTO journals (transaction_id, subjective_logic)
                VALUES (?, ?)
            ''', (transaction_id, logic))
        conn.commit()
        return True
    except sqlite3.Error as e:
        logger.error(f"保存日志失败: {e}")
        conn.rollback()
        return False
    finally:
        conn.close()

# ---------------- 侧边栏：核心控制台 ---------------- #
with st.sidebar:
    st.title("🛡️ TradeSoul 控制台")
    st.markdown("---")
    
    st.markdown("### ⚙️ 数据操作")
    if st.button("🔄 强制重算底层持仓", use_container_width=True):
        calculate_current_positions()
        st.cache_data.clear()
        st.success("底层持仓重算完成！")
        st.rerun()
        
    st.markdown("---")
    st.markdown("### ⚠️ 系统状态")
    st.info("确保每天收盘后将最新的交割单放入 `data_raw` 文件夹，并运行 `etl_engine.py` 进行入库。")

# ---------------- 主界面 ---------------- #
st.title("⚖️ TradeSoul 交易系统")
st.markdown("---")

tab1, tab2, tab3 = st.tabs(["📊 当前持仓", "📜 历史持仓", "📝 所有操作记录 (填表)"])

# 样式渲染函数
def style_pnl(val):
    color = 'red' if val > 0 else 'green' if val < 0 else 'gray'
    return f'color: {color}'

# ==================== Tab 1: 当前持仓 ====================
with tab1:
    st.subheader("📊 当前持仓 (Current Positions)")
    df_positions = load_current_positions()
    
    if not df_positions.empty:
        codes = df_positions['stock_code'].tolist()
        quotes_dict = get_realtime_quotes(codes)
        
        display_data = []
        total_market_value = 0.0
        total_floating_pnl = 0.0
        
        for _, row in df_positions.iterrows():
            code = row['stock_code']
            name = row['stock_name']
            vol = row['current_volume']
            cost = row['avg_cost']
            
            # 现价保护
            current_price = quotes_dict.get(code, {}).get('现价', cost)
            if current_price == 0.0: 
                current_price = cost
                
            market_value = current_price * vol
            pnl = (current_price - cost) * vol
            pnl_pct = (current_price - cost) / cost * 100 if cost > 0 else 0
            
            total_market_value += market_value
            total_floating_pnl += pnl
            
            display_data.append({
                "代码": code,
                "名称": name,
                "持仓数量": vol,
                "成本价": cost,
                "现价": current_price,
                "浮动盈亏": pnl,
                "盈亏率(%)": pnl_pct,
                "持仓市值": market_value
            })
            
        df_display = pd.DataFrame(display_data)
        
        # 顶部的总计指标
        col1, col2 = st.columns(2)
        with col1:
            st.metric("📊 总持仓市值", f"¥ {total_market_value:,.2f}")
        with col2:
            pnl_symbol = "🔴" if total_floating_pnl > 0 else "🟢" if total_floating_pnl < 0 else "⚪"
            st.metric(f"⚖️ 总浮动盈亏 {pnl_symbol}", f"¥ {total_floating_pnl:,.2f}")
            
        st.dataframe(
            df_display.style
            .format({"成本价": "{:.3f}", "现价": "{:.3f}", "浮动盈亏": "{:.2f}", "盈亏率(%)": "{:.2f}", "持仓市值": "{:.2f}"})
            .map(style_pnl, subset=['浮动盈亏', '盈亏率(%)']),
            hide_index=True,
            use_container_width=True
        )
    else:
        st.info("当前空仓，无持仓数据。")

# ==================== Tab 2: 历史持仓 ====================
with tab2:
    st.subheader("📜 历史持仓 (Historical Positions)")
    df_hist = load_historical_positions()
    
    if not df_hist.empty:
        display_hist = df_hist[[
            'stock_code', 'stock_name', 'first_buy_time', 'last_sell_time', 
            'avg_buy_price', 'avg_sell_price', 'realized_pnl', 'realized_pnl_pct'
        ]].copy()
        
        display_hist.columns = [
            '证券代码', '证券名称', '首次买入时间', '最后卖出时间', 
            '买入均价', '卖出均价', '已兑现盈亏', '盈亏率(%)'
        ]
        
        st.dataframe(
            display_hist.style
            .format({"买入均价": "{:.3f}", "卖出均价": "{:.3f}", "已兑现盈亏": "{:.2f}", "盈亏率(%)": "{:.2f}"})
            .map(style_pnl, subset=['已兑现盈亏', '盈亏率(%)']),
            hide_index=True,
            use_container_width=True
        )
    else:
        st.info("暂无历史卖出记录。")


# ==================== Tab 3: 所有操作记录 ====================
with tab3:
    st.subheader("📝 所有操作记录 (填表入库)")
    st.write("请在表格的最后一列直接填写并记录你的【操作原因】。表格失去焦点后会自动暂存，点击下方保存按钮入库。")
    
    df_ops = load_all_operations()
    
    if not df_ops.empty:
        # 为了 Data Editor 的健壮性，填充 None
        df_ops['操作原因'] = df_ops['操作原因'].fillna("")
        
        # 配置列的可编辑性，仅允许编辑最末尾的 "操作原因"
        column_config = {
            "_id": None, # 隐藏数据库主键
            "transaction_id": None, # 隐藏单号
            "交易时间": st.column_config.Column(disabled=True),
            "证券代码": st.column_config.Column(disabled=True),
            "证券名称": st.column_config.Column(disabled=True),
            "操作": st.column_config.Column(disabled=True),
            "成交数量": st.column_config.NumberColumn(disabled=True),
            "成交均价": st.column_config.NumberColumn(disabled=True, format="%.3f"),
            "成交金额": st.column_config.NumberColumn(disabled=True, format="%.2f"),
            "操作原因": st.column_config.TextColumn(
                "✍️ 操作原因 (点击修改)", 
                help="请严肃、客观地记录操作逻辑",
                max_chars=500
            )
        }
        
        # 使用 data_editor
        edited_df = st.data_editor(
            df_ops,
            column_config=column_config,
            hide_index=True,
            use_container_width=True,
            num_rows="fixed",
            key="ops_editor"
        )
        
        # 找出被修改的行进行保存
        if st.button("💾 保存已填写的主观日志", type="primary"):
            saved_count = 0
            # 比较原始 df 和编辑后的 df
            for index, row in edited_df.iterrows():
                original_logic = df_ops.at[index, '操作原因']
                new_logic = row['操作原因']
                
                # 如果有内容且发生了更改，或者原来为空现在不为空
                if new_logic and new_logic != original_logic and new_logic.strip() != "":
                    if save_journal(row['transaction_id'], new_logic.strip()):
                        saved_count += 1
            
            if saved_count > 0:
                st.success(f"成功保存 {saved_count} 条操作日志！")
                st.cache_data.clear()
            else:
                st.info("没有检测到需要更新的日志内容。")
    else:
        st.info("暂无任何交易流水，请先执行数据入库。")


# ---------------- 主界面底端：极寒 AI 风控复盘 ---------------- #
st.markdown("---")
st.subheader("🧠 夜间 AI 审查")
st.caption("基于系统纪律《SOUL.md》与历史错误《Memory.md》，对指定周期的交易流水与主观日记进行无情审判。")

col1, col2 = st.columns([1, 3])
with col1:
    end_dt = date.today()
    start_dt = end_dt - timedelta(days=7)
    date_range = st.date_input(
        "选择复盘周期",
        value=(start_dt, end_dt),
        max_value=end_dt
    )

with col2:
    st.write("")
    st.write("")
    if st.button("⚖️ 启动极寒风控审查", type="primary", use_container_width=True):
        if len(date_range) != 2:
            st.error("请选择完整的起始和结束日期。")
        else:
            s_date, e_date = date_range
            with st.spinner("风控大脑正在调取本地记忆与流水数据..."):
                context = build_review_context(s_date.strftime("%Y-%m-%d"), e_date.strftime("%Y-%m-%d"))
                if not context:
                    st.warning(f"⚠️ {s_date} 至 {e_date} 期间没有找到任何交易流水，无需复盘。")
                else:
                    review_report = call_local_llm(context)
                    st.markdown("### 📜 审查报告")
                    st.markdown(f"> {s_date} 至 {e_date} 复盘结论")
                    with st.container(border=True):
                        st.markdown(review_report)
                    
                    if update_memory(review_report):
                        st.success("⚠️ 致命违纪点已提取，并永久刻入系统记忆库 (Memory.md)。")
                    else:
                        st.info("本次复盘未提取到新的结构化致命违纪点，或大模型未输出指定格式。")
