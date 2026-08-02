"""
AI 意图识别模块（基于 Weixinchart 设计 + 增强）

意图类型：
  - greeting:        问候语（你好/在吗/谢谢），直接返回预设回复，不调AI
  - transfer_human:  请求转人工，触发转人工流程
  - kb_query:        知识库查询，需要 RAG 检索 + AI 回答
  - chitchat:        闲聊/情感交流，AI 自由发挥
  - out_of_scope:    超出能力范围（如代码、政治、暴力），礼貌拒绝

识别策略（双层）：
  1. 【规则层】关键词精确匹配（fast path）
     - greeting / transfer_human 用关键词命中即返回，避免 AI 调用
  2. 【AI 层】（可选）当规则无法判定时，让 AI 返回 JSON 意图
     - 由 enable_ai_intent 开关控制，默认关闭
     - 同 query 短时间内的结果会缓存

参考：Weixinchart.intent_service.detect_intent
"""
from __future__ import annotations
import logging
import json
import re
import time

logger = logging.getLogger(__name__)

# ── 意图类型 ──
INTENT_CHITCHAT = "chitchat"
INTENT_TRANSFER_HUMAN = "transfer_human"
INTENT_GUIDE_TRANSFER = "guide_transfer"  # 新增：情绪不满/投诉/复杂需求 → 引导转人工
INTENT_KB_QUERY = "kb_query"
INTENT_GREETING = "greeting"
INTENT_OUT_OF_SCOPE = "out_of_scope"

# ── 默认关键词表（规则层 fast path）──
DEFAULT_INTENT_KEYWORDS = {
    INTENT_GREETING: [
        "你好", "在吗", "谢谢", "感谢", "hi", "hello",
        "早上好", "下午好", "晚上好", "再见", "拜拜", "thanks", "thank you",
    ],
    INTENT_TRANSFER_HUMAN: [
        "转人工", "人工客服", "找人工", "转客服", "人工服务",
        "找客服", "真人客服", "接人工",
        # "投诉/举报"明确表达"我要换人"，不参与引导，直接转人工
        "投诉", "举报",
    ],
    # 引导转人工的"语义触发词" ——
    #   命中这些不代表用户明确要转人工，而是代表"他可能需要被引导一下"
    #   处理方式：用 AI 安抚，并主动告诉他关键词，让他发出关键词再触发转人工
    INTENT_GUIDE_TRANSFER: [
        # 注意：不要和 transfer_human 关键词重叠（如"投诉/举报"）
        # 这里只放"情绪不满 / 复杂需求 / 模糊诉求"类
        "态度差", "服务差", "敷衍", "骗", "坑", "黑心", "耍赖",
        "没收到", "没发货", "一直没收到",
        "我要差评", "差评", "曝光", "维权", "315",
        "老板", "叫你们老板", "经理", "主管", "负责人",
        "气死", "气人", "气死我", "太烂", "垃圾", "废物",
        "退钱", "退款迟迟不到", "退不了", "不给退",
        "解决不了", "解决不了问题", "处理不了",
    ],
    "kb_signal": [  # 不直接对应意图，只标记"很可能在查知识库"
        "怎么", "如何", "怎样", "什么是", "是什么", "请问", "咨询",
        "价格", "费用", "收费", "多少钱", "收费吗",
        "地址", "在哪", "位置", "营业时间", "几点",
        "流程", "步骤", "办理", "申请",
        "政策", "规定", "规则",
        "能不能", "可以吗", "是否", "有没有",
        "什么时候", "多久", "几天",
    ],
}


def parse_custom_intent_rules(rules_text: str) -> dict:
    """解析后台填写的自定义规则文本，格式：意图名:关键词1,关键词2
    参考 Weixinchart.intent_service.parse_custom_intent_rules
    """
    result = {}
    for line in (rules_text or "").splitlines():
        line = line.strip()
        if not line:
            continue
        # 兼容中英文冒号
        if ":" in line:
            intent, kws = line.split(":", 1)
        elif "：" in line:
            intent, kws = line.split("：", 1)
        else:
            continue
        intent = intent.strip()
        keywords = [k.strip() for k in kws.split(",") if k.strip()]
        if intent and keywords:
            result[intent] = keywords
    return result


def get_intent_keywords(bot=None) -> dict:
    """获取合并后的意图关键词表（默认 + Bot自定义覆盖）"""
    custom_rules = ""
    if bot:
        custom_rules = getattr(bot, "intent_rules_text", "") or ""

    custom = parse_custom_intent_rules(custom_rules)
    if not custom:
        return DEFAULT_INTENT_KEYWORDS

    merged = {k: v[:] for k, v in DEFAULT_INTENT_KEYWORDS.items()}
    merged.update(custom)
    return merged


def get_transfer_keywords(bot=None) -> list:
    """
    获取 Bot 实际生效的『转人工触发关键词』列表

    优先级：
      1. Bot.human_transfer_keywords （后台配置的自定义词，逗号分隔）
      2. intent_rules_text 里的 transfer_human 关键字
      3. DEFAULT_INTENT_KEYWORDS[INTENT_TRANSFER_HUMAN]
    """
    # 1. Bot 自定义字段（最高优先级）
    if bot:
        raw = getattr(bot, "human_transfer_keywords", "") or ""
        custom = [k.strip() for k in raw.split(",") if k.strip()]
        if custom:
            return custom

    # 2. intent_rules_text 自定义
    keywords_map = get_intent_keywords(bot)
    rule_kws = keywords_map.get(INTENT_TRANSFER_HUMAN, [])
    if rule_kws and rule_kws != DEFAULT_INTENT_KEYWORDS.get(INTENT_TRANSFER_HUMAN, []):
        return rule_kws

    # 3. 默认值
    return DEFAULT_INTENT_KEYWORDS.get(INTENT_TRANSFER_HUMAN, [])


# ── 意图结果缓存（避免重复 AI 调用）──
_intent_cache: dict = {}  # query_text -> (intent, expire_ts)
_CACHE_TTL = 300  # 5 分钟


def _cache_get(query: str) -> str | None:
    item = _intent_cache.get(query)
    if item and item[1] > time.time():
        return item[0]
    if item:
        _intent_cache.pop(query, None)
    return None


def _cache_set(query: str, intent: str):
    _intent_cache[query] = (intent, time.time() + _CACHE_TTL)
    # 控制缓存大小
    if len(_intent_cache) > 500:
        # 删除过期项
        now = time.time()
        expired = [k for k, v in _intent_cache.items() if v[1] <= now]
        for k in expired:
            _intent_cache.pop(k, None)


def detect_intent(content: str, bot=None) -> str:
    """
    检测用户消息意图（规则层 fast path）

    返回 INTENT_* 常量
    """
    content = (content or "").strip()
    if not content:
        return INTENT_CHITCHAT

    content_lower = content.lower()
    keywords_map = get_intent_keywords(bot)

    # 1. greeting fast path
    for kw in keywords_map.get(INTENT_GREETING, []):
        if kw.lower() in content_lower:
            logger.info(f"意图识别[规则]: greeting, content={content[:30]}")
            return INTENT_GREETING

    # 2. transfer_human fast path
    #    只识别「明确的转人工动作」，不识别「询问联系方式」
    #    例: "怎么联系客服" / "客服电话多少" / "你们联系方式" → 走 KB
    #        "转人工"     / "找客服"     / "要真人"      → 转人工
    transfer_keywords = keywords_map.get(INTENT_TRANSFER_HUMAN, [])
    if bot and getattr(bot, "human_transfer_keywords", ""):
        custom = [k.strip() for k in bot.human_transfer_keywords.split(",") if k.strip()]
        if custom:
            transfer_keywords = custom
    for kw in transfer_keywords:
        if kw.lower() in content_lower:
            logger.info(f"意图识别[规则]: transfer_human, content={content[:30]}")
            return INTENT_TRANSFER_HUMAN

    # 正则补充（自然语言表达）：
    #   - 必须包含「强动作词」(转/找/要/叫/请/来)+ (人工/客服/真人/接待)
    #   - 不能有「询问词」(怎么/如何/请问/哪里/多少/几/是什么/你们/可以)
    #     在动作词之后，否则视为询问 → 走 KB
    transfer_patterns = [
        r"转(接|给)?(我|一下)?(人工|真人|客服)",
        r"(找|要|叫|请).{0,2}(人工|真人|客服)",
        r"(人工|真人|客服).{0,2}(服务|接待|接|来)",
        r"人工(在线)?客服",
    ]
    # 询问词 —— 出现在「动作+客服」之后则判定为询问而非转人工
    ask_words = ["怎么", "如何", "请问", "哪里", "多少", "几",
                 "是什么", "你们", "可以", "你们这"]

    for pat in transfer_patterns:
        m = re.search(pat, content)
        if m:
            # 看动作之后是否跟了询问词
            tail = content[m.end():]
            if not any(w in tail for w in ask_words):
                logger.info(f"意图识别[正则]: transfer_human, content={content[:30]}")
                return INTENT_TRANSFER_HUMAN
            # 包含询问词 → 不转人工，继续往下走（交给 KB 检索）

    # 2b. 引导转人工（语义触发）
    #    —— 用户表达"情绪不满/复杂需求"但还没明确说"转人工"
    #    —— 由下游 AI 生成安抚语 + 提示自定义关键词
    guide_keywords = keywords_map.get(INTENT_GUIDE_TRANSFER, [])
    guide_hits = [kw for kw in guide_keywords if kw in content]
    if guide_hits:
        logger.info(f"意图识别[规则]: guide_transfer, hits={guide_hits}, "
                    f"content={content[:30]}")
        return INTENT_GUIDE_TRANSFER

    # 3. 知识库信号词 —— 命中即视为 kb_query
    kb_signal_kws = keywords_map.get("kb_signal", DEFAULT_INTENT_KEYWORDS["kb_signal"])
    for kw in kb_signal_kws:
        if kw in content:  # 中文信号词直接用原文匹配
            logger.info(f"意图识别[规则]: kb_query, content={content[:30]}")
            return INTENT_KB_QUERY

    # 3b. 业务关键词组合 —— 出现"联系/客服/电话/邮箱"等业务词且不是转人工
    #     的强动作，优先走 KB（用户大概率在问联系方式）
    business_words = ["客服", "联系", "电话", "邮箱", "微信", "热线",
                      "退款", "退货", "换货", "发货", "物流", "快递",
                      "价格", "费用", "地址", "营业", "营业时间"]
    biz_hits = sum(1 for w in business_words if w in content)
    if biz_hits > 0:
        logger.info(f"意图识别[业务词]: kb_query (biz_hits={biz_hits}), "
                    f"content={content[:30]}")
        return INTENT_KB_QUERY

    # 4. 评分机制（参考 Weixinchart）
    best_intent, best_score = INTENT_CHITCHAT, 0
    for intent, keywords in keywords_map.items():
        if intent in (INTENT_GREETING, INTENT_TRANSFER_HUMAN, "kb_signal"):
            continue
        score = sum(1 for kw in keywords if kw.lower() in content_lower)
        if score > best_score:
            best_score, best_intent = score, intent
    if best_score > 0 and best_intent != INTENT_CHITCHAT:
        logger.info(f"意图识别[评分]: {best_intent}, score={best_score}, "
                    f"content={content[:30]}")
        return best_intent

    # 5. 规则层无法判定 —— 默认视为闲聊
    logger.info(f"意图识别[默认]: chitchat, content={content[:30]}")
    return INTENT_CHITCHAT


def detect_intent_with_ai(content: str, bot=None) -> str:
    """
    AI 增强意图识别（规则层 + AI 兜底）

    流程：
      1. 先查缓存
      2. 调规则层 detect_intent
         - greeting / transfer_human 直接返回（这些必须精确，不能 AI 误判）
         - 其它情况，如果 Bot 开启了 enable_ai_intent 且 Bot 启用了知识库，
           则调用 AI 一次细化分类：kb_query / chitchat / out_of_scope
      3. 缓存结果

    返回意图常量
    """
    content = (content or "").strip()
    if not content:
        return INTENT_CHITCHAT

    # 缓存命中直接返回
    cached = _cache_get(content)
    if cached:
        logger.info(f"意图识别[缓存]: {cached}, content={content[:30]}")
        return cached

    # 规则层 fast path
    rule_intent = detect_intent(content, bot)

    # greeting / transfer_human / guide_transfer 规则层已足够精确，不再调 AI
    if rule_intent in (INTENT_GREETING, INTENT_TRANSFER_HUMAN, INTENT_GUIDE_TRANSFER):
        _cache_set(content, rule_intent)
        return rule_intent

    # 是否启用 AI 意图识别
    enable_ai = bool(bot and getattr(bot, "enable_ai_intent", False))
    if not enable_ai:
        _cache_set(content, rule_intent)
        return rule_intent

    # 调 AI 细化分类
    ai_intent = detect_intent_by_ai(content, bot)
    _cache_set(content, ai_intent)
    return ai_intent


def detect_intent_by_ai(content: str, bot=None) -> str:
    """
    AI 辅助意图识别（细化 kb_query / chitchat / out_of_scope）

    注意：
      - 仅用于细化闲聊/知识库查询类，不用于 greeting/transfer_human
      - 使用轻量 prompt + temperature=0，max_tokens=30
      - 失败时降级为规则层结果
    """
    try:
        from ai_client import AIClient
        from config import Config

        provider = bot.model_type if bot else Config.AI_PROVIDER
        model = bot.model_name if bot else Config.OPENAI_MODEL
        client = AIClient(provider=provider, model=model, temperature=0)

        prompt = (
            "你是客服场景的意图分类器。请判断用户消息属于哪一类，只返回一个词。\n"
            "可选：kb_query(询问业务知识、价格、政策、流程、地址、时间等具体信息)\n"
            "      chitchat(闲聊、问候、情感交流)\n"
            "      out_of_scope(代码、政治、暴力、与业务完全无关的内容)\n\n"
            f"用户消息: \"{content[:200]}\"\n\n"
            "只返回一个词，不要解释。"
        )

        messages = [
            {"role": "system", "content": "你是意图分类器，只返回一个词。"},
            {"role": "user", "content": prompt},
        ]
        result = client.chat(messages, max_tokens=30).strip().lower()

        if result in ("kb_query", "chitchat", "out_of_scope"):
            logger.info(f"意图识别[AI]: {result}, content={content[:30]}")
            return result

        # 容错：包含关键字
        if "kb" in result or "知识" in result or "查询" in result:
            return INTENT_KB_QUERY
        if "out" in result or "scope" in result or "无关" in result:
            return INTENT_OUT_OF_SCOPE
        return INTENT_CHITCHAT

    except Exception as e:
        logger.warning(f"AI 意图识别失败，降级为闲聊: {e}")
        return INTENT_CHITCHAT


def get_greeting_reply(content: str, bot=None) -> str:
    """根据问候内容返回预设回复（不调用AI）"""
    content_lower = (content or "").lower()

    if any(kw in content_lower for kw in ["谢谢", "感谢", "thanks", "thank"]):
        return "不客气，很高兴能帮到您！还有其他问题吗？😊"
    if any(kw in content_lower for kw in ["再见", "拜拜", "bye"]):
        return "再见！期待下次为您服务～👋"
    if any(kw in content_lower for kw in ["早上好", "上午好", "早"]):
        return "早上好！新的一天开始了，有什么可以帮您的吗？☀️"
    if any(kw in content_lower for kw in ["下午好"]):
        return "下午好！有什么可以帮您的吗？🌤️"
    if any(kw in content_lower for kw in ["晚上好"]):
        return "晚上好！有什么可以帮您的吗？🌙"

    if bot and getattr(bot, "welcome_msg", ""):
        return bot.welcome_msg
    return "你好！很高兴为您服务～请问有什么可以帮您的？😊"


def get_out_of_scope_reply() -> str:
    """out_of_scope 意图的标准回复"""
    return ("抱歉，我是专业的客服助手，仅能回答与本店相关的业务问题。"
            "如需其他帮助，建议您联系相关专业人士。😊")


def build_guide_transfer_reply(bot=None, channel: str = "web") -> str:
    """
    生成"引导转人工"的固定话术

    参数：
      channel: "web"（Web 测试页面）|"wecom"（微信客服）
                — 微信端没有可点击卡片，需要用更醒目的纯文本格式

    设计：
    - 上半段：固定安抚语（不调用 AI，可控）
    - 下半段：明确告诉用户要输入哪些关键词才能触发转人工

    这样既给用户明确的指引，又让客户看到自己配置的关键
    """
    keywords = get_transfer_keywords(bot)

    # ── 微信端：用更醒目的纯文本，关键字单独列出来 ──
    if channel == "wecom":
        # 微信输入框支持直接复制文字，用方括号包起来，用户一眼能看到
        # 关键词过多时只展示前 3 个 + 「或更多」提示，避免刷屏
        if len(keywords) > 3:
            kw_lines = "\n".join(f"　【{k}】" for k in keywords[:3])
            extra = f"\n　（更多关键词：{ '、'.join(keywords[3:]) }）"
        else:
            kw_lines = "\n".join(f"　【{k}】" for k in keywords)
            extra = ""
        return (
            "非常抱歉给您带来不好的体验 😔\n"
            "您的反馈我们非常重视，会立即安排专属客服为您处理。\n"
            "\n"
            "━━━━━━━━━━━━━━━\n"
            "📌 请直接复制下方任一关键词发送：\n"
            f"{kw_lines}{extra}\n"
            "━━━━━━━━━━━━━━━\n"
            "\n"
            "发送后系统会立即为您转接真人客服，"
            "请稍等 1-2 分钟 🙏"
        )

    # ── Web 端：稍简洁，用于渲染卡片中的文字部分 ──
    if len(keywords) > 3:
        kw_display = "、".join(f"「{k}」" for k in keywords[:3]) + " 等"
    else:
        kw_display = "、".join(f"「{k}」" for k in keywords)

    return (
        "非常抱歉给您带来不好的体验 😔\n\n"
        "为了更好地帮您处理这个问题，建议您直接联系我们的专属客服。\n\n"
        f"👉 请直接回复关键词 {kw_display}，"
        "系统会立即为您转接真人客服处理～\n\n"
        "（输入关键词后请稍等，客服接入需要 1-2 分钟）"
    )


# ── 兼容旧代码的别名 ──
INTENT_NORMAL = INTENT_CHITCHAT
INTENT_QUERY_KNOWLEDGE = INTENT_KB_QUERY