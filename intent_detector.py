"""
AI意图识别模块（参考 Weixinchart 设计）
在调用主AI回复前，先判断用户意图：
  - greeting:        问候语（你好/在吗/谢谢），直接返回预设回复，不调AI
  - transfer_human:  请求转人工，触发转人工流程
  - query_knowledge: 知识库相关查询，需检索知识库增强回复
  - normal:          普通咨询，走正常AI回复

采用「关键词匹配 + 评分」策略：
  1. 对每个意图维护关键词表，命中数最多的意图胜出
  2. 支持后台自定义意图规则（意图名:关键词1,关键词2）
  3. 命中 greeting/transfer_human 时可直接返回预设回复，避免不必要的AI调用
"""
from __future__ import annotations
import logging
import json
import re

logger = logging.getLogger(__name__)

# ── 意图类型 ──
INTENT_NORMAL = "normal"
INTENT_TRANSFER_HUMAN = "transfer_human"
INTENT_QUERY_KNOWLEDGE = "query_knowledge"
INTENT_GREETING = "greeting"

# ── 默认意图关键词表（参考 Weixinchart）──
DEFAULT_INTENT_KEYWORDS = {
    INTENT_GREETING: ["你好", "在吗", "谢谢", "感谢", "hi", "hello",
                      "早上好", "下午好", "晚上好", "再见", "拜拜"],
    INTENT_TRANSFER_HUMAN: ["转人工", "人工客服", "找人工", "转客服", "人工服务",
                            "找客服", "真人客服", "接人工", "投诉", "举报"],
    "product": ["产品", "参数", "配置", "价格", "介绍", "型号", "多少钱"],
    "shipping": ["物流", "发货", "快递", "几天到", "到货", "什么时候到"],
    "refund": ["退货", "退款", "换货", "售后"],
    "invoice": ["发票", "税号", "抬头"],
}

# 知识库查询信号词
KNOWLEDGE_SIGNALS = [
    "怎么", "如何", "怎样", "什么是", "是什么", "请问", "咨询",
    "价格", "费用", "收费", "多少钱", "收费吗",
    "地址", "在哪", "位置", "营业时间", "几点",
    "流程", "步骤", "办理", "申请",
    "政策", "规定", "规则",
    "能不能", "可以吗", "是否", "有没有",
]


def parse_custom_intent_rules(rules_text: str) -> dict:
    """解析后台填写的自定义规则文本，格式：意图名:关键词1,关键词2
    参考 Weixinchart.intent_service.parse_custom_intent_rules
    """
    result = {}
    for line in (rules_text or "").splitlines():
        line = line.strip()
        if not line or ":" not in line and "：" not in line:
            continue
        # 兼容中英文冒号
        if ":" in line:
            intent, kws = line.split(":", 1)
        else:
            intent, kws = line.split("：", 1)
        intent = intent.strip()
        keywords = [k.strip() for k in kws.split(",") if k.strip()]
        if intent and keywords:
            result[intent] = keywords
    return result


def get_intent_keywords(bot=None) -> dict:
    """获取合并后的意图关键词表（默认 + Bot自定义覆盖）
    Bot 可通过 intent_rules_text 字段配置自定义规则
    """
    custom_rules = ""
    if bot:
        custom_rules = getattr(bot, "intent_rules_text", "") or ""

    custom = parse_custom_intent_rules(custom_rules)
    if not custom:
        return DEFAULT_INTENT_KEYWORDS

    # 合并：默认表 + 自定义覆盖
    merged = {k: v[:] for k, v in DEFAULT_INTENT_KEYWORDS.items()}
    merged.update(custom)
    return merged


def detect_intent(content: str, bot=None) -> str:
    """
    检测用户消息意图（参考 Weixinchart 评分机制）

    评分规则：对每个意图统计命中关键词数，得分最高的意图胜出。
    特殊处理：
    - 问候语（greeting）：直接命中即返回，优先级高
    - 转人工（transfer_human）：无论是否启用转人工功能，都识别意图
      （是否实际转人工由调用方根据 bot.enable_human_transfer 决定）
    - 知识库查询：命中信号词即返回

    :param content: 用户消息文本
    :param bot: Bot对象（含转人工关键词等配置）
    :return: 意图类型常量
    """
    content = (content or "").strip()
    if not content:
        return INTENT_NORMAL

    content_lower = content.lower()
    keywords_map = get_intent_keywords(bot)

    # 1. 优先检查 greeting（问候语直接返回，不调AI）
    greeting_keywords = keywords_map.get(INTENT_GREETING, [])
    for kw in greeting_keywords:
        if kw.lower() in content_lower:
            logger.info(f"意图识别[规则]: greeting, content={content[:30]}")
            return INTENT_GREETING

    # 2. 检查转人工意图（无论是否启用转人工功能，都识别意图）
    #    是否实际执行转人工由调用方决定
    transfer_keywords = keywords_map.get(INTENT_TRANSFER_HUMAN, [])
    # 从Bot配置读取自定义转人工关键词
    if bot and getattr(bot, "human_transfer_keywords", ""):
        custom_transfer = [k.strip() for k in bot.human_transfer_keywords.split(",") if k.strip()]
        if custom_transfer:
            transfer_keywords = custom_transfer

    for kw in transfer_keywords:
        if kw.lower() in content_lower:
            logger.info(f"意图识别[规则]: transfer_human, content={content[:30]}")
            return INTENT_TRANSFER_HUMAN

    # 正则补充：我要转人工 / 请帮我转人工 / 帮我找人工客服
    transfer_patterns = [
        r"转(接)?人工",
        r"(找|联系|叫|要|请).{0,4}(人工|客服)",
        r"人工.{0,2}(服务|客服|接待)",
    ]
    for pat in transfer_patterns:
        if re.search(pat, content):
            logger.info(f"意图识别[正则]: transfer_human, content={content[:30]}")
            return INTENT_TRANSFER_HUMAN

    # 3. 评分机制：对其他意图统计命中数（参考 Weixinchart）
    best_intent, best_score = INTENT_NORMAL, 0
    for intent, keywords in keywords_map.items():
        if intent in (INTENT_GREETING, INTENT_TRANSFER_HUMAN):
            continue  # 已处理
        score = sum(1 for kw in keywords if kw.lower() in content_lower)
        if score > best_score:
            best_score, best_intent = score, intent

    # 4. 知识库查询信号词检查
    for sig in KNOWLEDGE_SIGNALS:
        if sig in content:
            logger.info(f"意图识别[规则]: query_knowledge, content={content[:30]}")
            return INTENT_QUERY_KNOWLEDGE

    # 5. 如果评分命中的是已知业务意图，归类为知识库查询
    if best_score > 0 and best_intent != INTENT_NORMAL:
        logger.info(f"意图识别[评分]: query_knowledge({best_intent}), score={best_score}, content={content[:30]}")
        return INTENT_QUERY_KNOWLEDGE

    logger.info(f"意图识别: normal, content={content[:30]}")
    return INTENT_NORMAL


def get_greeting_reply(content: str, bot=None) -> str:
    """根据问候内容返回预设回复（不调用AI）"""
    content_lower = content.lower()

    # 感谢类
    if any(kw in content_lower for kw in ["谢谢", "感谢", "thanks", "thank"]):
        return "不客气，很高兴能帮到您！还有其他问题吗？😊"

    # 告别类
    if any(kw in content_lower for kw in ["再见", "拜拜", "bye"]):
        return "再见！期待下次为您服务～👋"

    # 时段问候
    if any(kw in content_lower for kw in ["早上好", "上午好", "早"]):
        return "早上好！新的一天开始了，有什么可以帮您的吗？☀️"
    if any(kw in content_lower for kw in ["下午好"]):
        return "下午好！有什么可以帮您的吗？🌤️"
    if any(kw in content_lower for kw in ["晚上好"]):
        return "晚上好！有什么可以帮您的吗？🌙"

    # 通用问候
    # 优先使用 Bot 的欢迎语
    if bot and getattr(bot, "welcome_msg", ""):
        return bot.welcome_msg

    return "你好！很高兴为您服务～请问有什么可以帮您的？😊"


def detect_intent_by_ai(content: str, bot=None) -> str:
    """
    AI辅助意图识别（可选，当规则无法判断时调用）
    使用轻量提示词让AI返回JSON: {"intent": "normal|transfer_human|query_knowledge|greeting"}

    注意：此方法会增加一次AI调用延迟，默认不启用。
    可在Bot配置中开启 enable_ai_intent 开关后使用。
    """
    try:
        from ai_client import AIClient
        from config import Config

        provider = bot.model_type if bot else Config.AI_PROVIDER
        model = bot.model_name if bot else Config.OPENAI_MODEL
        client = AIClient(provider=provider, model=model, temperature=0)

        prompt = f"""请判断用户消息的意图，只返回JSON，不要其他内容。
意图分类：
- "greeting": 问候语（你好/在吗/谢谢等）
- "transfer_human": 用户明确要求转人工/人工客服
- "query_knowledge": 用户在询问业务知识、价格、流程、政策等可检索问题
- "normal": 普通闲聊或一般咨询

用户消息: "{content[:200]}"

返回格式: {{"intent": "normal"}}"""

        messages = [{"role": "user", "content": prompt}]
        result = client.chat(messages, max_tokens=50)
        result = result.strip()

        # 尝试解析JSON
        if result.startswith("{"):
            data = json.loads(result)
            intent = data.get("intent", INTENT_NORMAL)
            if intent in (INTENT_NORMAL, INTENT_TRANSFER_HUMAN,
                          INTENT_QUERY_KNOWLEDGE, INTENT_GREETING):
                logger.info(f"意图识别[AI]: {intent}, content={content[:30]}")
                return intent
    except Exception as e:
        logger.warning(f"AI意图识别失败，降级为普通咨询: {e}")

    return INTENT_NORMAL
