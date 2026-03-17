import sqlite3
import pandas as pd
import json
import os
import logging
from openai import OpenAI

# 配置日志
logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')
logger = logging.getLogger(__name__)

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB_PATH = os.path.join(BASE_DIR, 'database', 'trading_data.db')
SOUL_PATH = os.path.join(BASE_DIR, 'ai_memory', 'SOUL.md')
MEMORY_PATH = os.path.join(BASE_DIR, 'ai_memory', 'Memory.md')

# 初始化本地 LLM 客户端
# 指向本地 docker 部署的 OpenClaw/vLLM/Ollama 服务端口 (示例: http://localhost:8000/v1)
client = OpenAI(
    base_url="http://localhost:8000/v1",
    api_key="local-sk-no-key-required"
)

def get_db_connection() -> sqlite3.Connection:
    return sqlite3.connect(DB_PATH)

def build_review_context(start_date: str, end_date: str) -> str:
    """
    拼装给定时间段内的交易流水、主观日志以及系统的核心规则和历史记忆，
    构建出信息密度极高的 Prompt 上下文。
    """
    conn = get_db_connection()
    try:
        # 联合查询该时间段的流水与对应主观日志
        query = '''
            SELECT 
                t.trade_time, t.stock_code, t.stock_name, t.operation, 
                t.volume, t.avg_price, t.amount, t.commission, t.stamp_duty,
                j.subjective_logic
            FROM transactions t
            LEFT JOIN journals j ON t.transaction_id = j.transaction_id
            WHERE date(t.trade_time) BETWEEN ? AND ?
            ORDER BY t.trade_time ASC
        '''
        df = pd.read_sql(query, conn, params=(start_date, end_date))
        
        if df.empty:
            return ""
        
        # 计算该复盘周期的总摩擦成本
        total_commission = df['commission'].sum()
        total_stamp_duty = df['stamp_duty'].sum()
        friction_cost = total_commission + total_stamp_duty
        
        # 读取静态风控规则与动态进化记忆
        try:
            with open(SOUL_PATH, 'r', encoding='utf-8') as f:
                soul_content = f.read()
        except FileNotFoundError:
            soul_content = "未找到 SOUL.md 核心风控规则文件。"
            
        try:
            with open(MEMORY_PATH, 'r', encoding='utf-8') as f:
                memory_content = f.read()
        except FileNotFoundError:
            memory_content = "[]"
            
        # 拼装给大模型的 Prompt 核心素材
        context = f"=== 核心风控规则 (SOUL) ===\n{soul_content}\n\n"
        context += f"=== 历史致命违纪记忆 (MEMORY) ===\n{memory_content}\n\n"
        context += f"=== 本期复盘时间段 ===\n{start_date} 至 {end_date}\n"
        context += f"⚠️ 本期由于交易产生的摩擦总成本 (手续费+印花税): ￥{friction_cost:.2f}\n\n"
        context += "=== 本期客观操作流水与主观日记比对 ===\n"
        
        for _, row in df.iterrows():
            logic = row['subjective_logic'] if pd.notna(row['subjective_logic']) else "【未记录主观逻辑，视为盲目主观情绪交易，此项必须严厉批评】"
            context += (
                f"时间: {row['trade_time']} | 操作: {row['operation']} {row['stock_name']} ({row['stock_code']}) | "
                f"均价: {row['avg_price']} | 数量: {row['volume']} | 金额: ￥{row['amount']}\n"
                f"交易者主观逻辑录入: {logic}\n"
                f"---\n"
            )
        
        # 强制格式输出指令
        context += (
            "\n【系统执行指令】\n"
            "请基于以上极其客观的事实，根据 SOUL 规则生成一份冷酷、一针见血的复盘审查报告。\n"
            "重点审查：知行合一、高频摩擦行为、止损果断度。\n\n"
            "【强制输出要求】\n"
            "1. 你的正文报告格式随意，但必须极具压迫感。\n"
            "2. 在报告的最末尾，你必须且只能提取本次复盘发现的最严重的1-3条违纪行为，输出为一个严格的JSON数组格式，用于更新Memory记忆库。\n"
            "3. JSON 格式必须使用 ```json 包裹，格式完全遵守如下范例：\n"
            "```json\n"
            "[\n"
            "  {\"date\": \"YYYY-MM-DD\", \"violation\": \"简述违规行为(如：均线未突破主观提前接盘)\", \"severity\": \"高\", \"lesson\": \"刻在骨子里的教训\"}\n"
            "]\n"
            "```"
        )
        return context
        
    except Exception as e:
        logger.error(f"构建复盘上下文失败: {e}")
        return ""
    finally:
        conn.close()

def call_local_llm(prompt: str) -> str:
    """
    调用本地大模型 API 服务进行审查推理。
    包含网络异常拦截与容错机制。
    """
    if not prompt:
        return "⚠️ 当前选择的时间段内没有任何交易流水记录，暂无需触发 AI 复盘。"
        
    try:
        logger.info("📡 正在连接本地大模型 (OpenClaw) 服务...")
        response = client.chat.completions.create(
            model="openclaw-v1", # 可在配置文件或环境变量中解耦
            messages=[
                {"role": "system", "content": "你是一个没有感情的量化风控审查系统。绝不预测市场，只审判人性弱点。"},
                {"role": "user", "content": prompt}
            ],
            temperature=0.1, # 极低温度，确保风控逻辑的确定性和严谨性，拒绝发散思维
            timeout=120.0    # 留给大模型充足的推理生成时间
        )
        return response.choices[0].message.content
        
    except Exception as e:
        error_msg = f"❌ AI 风控引擎调用失败。请检查本地大模型服务是否已在 {client.base_url} 启动。\n\n**详细异常：**\n{str(e)}"
        logger.error(error_msg)
        return error_msg

def update_memory(response_text: str) -> bool:
    """
    从大模型生成的复盘报告中，提取 JSON 格式的最新违纪点并追加写入 Memory.md。
    """
    try:
        # 解析 Markdown 格式中的 ```json 内容
        if "```json" not in response_text:
            logger.info("大模型回复中未提取到标准的 JSON 代码块，放弃更新记忆库。")
            return False
            
        json_str = response_text.split("```json")[1].split("```")[0].strip()
        new_insights = json.loads(json_str)
        
        if not isinstance(new_insights, list) or len(new_insights) == 0:
            return False
            
        # 读取已有的旧记忆
        existing_memory = []
        if os.path.exists(MEMORY_PATH):
            with open(MEMORY_PATH, 'r', encoding='utf-8') as f:
                content = f.read().strip()
                if content:
                    existing_memory = json.loads(content)
                    
        # 追加新记忆
        existing_memory.extend(new_insights)
        
        # 裁剪机制：保留最近最核心的 20 条，防止记忆库过度膨胀导致 Prompt 过长溢出
        if len(existing_memory) > 20:
            existing_memory = existing_memory[-20:]
            
        # 写回 Memory.md
        with open(MEMORY_PATH, 'w', encoding='utf-8') as f:
            json.dump(existing_memory, f, ensure_ascii=False, indent=4)
            
        logger.info(f"💾 成功从审查报告中提取并更新 {len(new_insights)} 条致命违纪记忆。")
        return True
        
    except json.JSONDecodeError as e:
        logger.error(f"解析大模型返回的 JSON 记忆时出错: {e}")
        return False
    except Exception as e:
        logger.error(f"更新记忆库发生未知异常: {e}")
        return False
