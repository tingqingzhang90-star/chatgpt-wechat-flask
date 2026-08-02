"""
消息处理核心逻辑 - 从 app.py 拆分出来，避免循环导入

设计参考 Weixinchart.ai_reply：
  1. 指令处理（#clear/#help/#human）
  2. AI 意图识别（规则 fast path + AI 增强）
  3. 根据意图分支处理：
     - greeting:       预设回复
     - transfer_human: 转人工
     - kb_query:       KB 检索 + 严格基于 KB 的 AI 回答
     - chitchat:       AI 自由回答
     - out_of_scope:   标准拒绝

对应原项目：ChatLogic.Chat() + CustomerChatLogic.CustomerChat()
"""
from __future__ import annotations
import logging
from config import Config

logger = logging.getLogger(__name__)


def handle_wecom_message(msg_type: str, from_user: str, to_user: str,
                         content: str, xml_data: dict) -> str | None:
    """处理企业微信消息的主入口（应用消息 / 内部成员）"""
    if msg_type == "text":
        return _handle_text_message(from_user, content)
    elif msg_type == "event":
        event = xml_data.get("Event", "")
        if event == "enter_agent":
            return _handle_enter_event(from_user)
        return None
    elif msg_type == "image":
        return "收到图片，暂时无法识别图片内容"
    elif msg_type == "voice":
        return "收到语音，暂时无法识别语音内容"
    return None


def _handle_text_message(from_user: str, content: str) -> str | None:
    """处理文本消息（应用消息渠道，目前不接入 KB）"""
    content = content.strip()
    if not content:
        return None
    try:
        bot = _find_bot_for_user(from_user)

        if content.startswith("#"):
            cmd_result = _handle_wecom_command(from_user, content, bot)
            if cmd_result is not None:
                return cmd_result

        from ai_client import AIClient, get_session

        system_prompt = bot.system_prompt if bot else Config.DEFAULT_SYSTEM_PROMPT
        session = get_session(f"wecom:{from_user}", system_prompt)
        session.add_message("user", content)
        session.trim_to_token_limit(max_messages=10)

        client = AIClient(
            provider=bot.model_type if bot else Config.AI_PROVIDER,
            model=bot.model_name if bot else Config.OPENAI_MODEL,
            temperature=bot.temperature if bot else Config.OPENAI_TEMPERATURE,
        )

        reply = client.chat(session.get_messages())
        session.add_message("assistant", reply)
        return reply
    except Exception as e:
        logger.error(f"AI reply error: {e}", exc_info=True)
        return "抱歉，AI服务暂时不可用。请稍后再试。"


def _find_bot_for_user(from_user: str):
    """根据用户身份查找绑定的 Bot"""
    from models import BotCustomerBinding, Bot
    binding = BotCustomerBinding.query.filter_by(open_kfid=from_user).first()
    if binding:
        logger.info(f"_find_bot_for_user: open_kfid={from_user} -> Bot#{binding.bot_id}")
        return binding.bot
    # 调试日志：看看数据库里到底有没有绑定
    all_bindings = BotCustomerBinding.query.all()
    logger.warning(
        f"_find_bot_for_user: open_kfid={from_user} 未找到绑定, "
        f"数据库现有绑定数={len(all_bindings)}, "
        f"所有 open_kfid={[b.open_kfid for b in all_bindings]}"
    )
    return None


def _handle_wecom_command(from_user: str, content: str, bot=None) -> str | None:
    """企业微信端指令处理"""
    cmd = content.strip()

    if cmd == "#clear":
        from ai_client import clear_session
        clear_session(f"wecom:{from_user}")
        return "✅ 上下文已清除"

    if cmd == "#help":
        return """📖 可用指令：
#clear - 清除上下文
#help - 查看帮助
#about - 关于"""

    if cmd == "#about":
        return "ChatGPT-WeChat Flask版 | Python MVP实现"

    if cmd == "#welcome":
        if bot and bot.welcome_msg:
            return bot.welcome_msg
        return "你好！我是AI助手，请问有什么可以帮你的？"

    return None


def _handle_enter_event(from_user: str) -> str:
    """处理用户进入事件"""
    bot = _find_bot_for_user(from_user)
    if bot and bot.welcome_msg:
        return bot.welcome_msg
    return "你好！我是AI助手，请问有什么可以帮你的？"


# ============================================================
# 客服消息处理（核心：微信客服渠道，外部用户）
# ============================================================

def handle_customer_message(open_kfid: str, customer_id: str,
                            msgtype: str, content: str,
                            msgid: str = "") -> str:
    """
    处理企业微信客服消息（外部微信用户）

    流程（基于 Weixinchart + 强化）：
      1. 指令处理（#clear/#help/#human 等）
      2. AI 意图识别
      3. 根据意图分支：
         - greeting:       预设回复
         - transfer_human: 转人工
         - kb_query:       KB 检索 + 严格 AI 回答
         - chitchat:       AI 自由回答（不查 KB）
         - out_of_scope:   标准拒绝
    """
    if not content:
        return ""

    content = content.strip()

    if msgtype != "text":
        return "收到您的消息（暂不支持图片/语音/文件），请发送文字消息。如需帮助，请回复 #help"

    try:
        bot = _find_bot_for_user(open_kfid)

        # ── 1. 指令处理 ──
        if content.startswith("#"):
            cmd_result = _handle_customer_command(open_kfid, content, bot)
            if cmd_result is not None:
                # #human 指令需要执行转人工API
                if content.strip() in ("#human", "#人工", "#转人工", "#客服"):
                    from wecom import get_wecom_client
                    wecom_client = get_wecom_client()
                    if wecom_client:
                        wecom_client.send_customer_text_message(
                            open_kfid, customer_id, cmd_result,
                            skip_state_check=False,
                        )
                        _do_transfer_human(open_kfid, customer_id, bot, content)
                        logger.info(f"#指令转人工已发送提示: customer={customer_id}")
                        return ""
                    else:
                        _do_transfer_human(open_kfid, customer_id, bot, content)
                return cmd_result

        # ── 2. AI 意图识别 ──
        from intent_detector import (
            detect_intent_with_ai, get_greeting_reply, get_out_of_scope_reply,
            INTENT_GREETING, INTENT_TRANSFER_HUMAN, INTENT_GUIDE_TRANSFER,
            INTENT_KB_QUERY, INTENT_CHITCHAT, INTENT_OUT_OF_SCOPE,
        )

        intent = detect_intent_with_ai(content, bot)
        logger.info(f"意图识别结果: {intent}, customer={customer_id}")

        # ── 3a. 问候语意图 ──
        if intent == INTENT_GREETING:
            reply = get_greeting_reply(content, bot)
            logger.info(f"问候语预设回复: {reply[:50]}")
            return reply

        # ── 3a-2. 引导转人工（情绪/复杂需求）──
        #   给用户提示，让他再说出关键词触发真正转人工
        #   微信端没有可点击卡片，用更醒目的纯文本格式
        if intent == INTENT_GUIDE_TRANSFER:
            from intent_detector import build_guide_transfer_reply
            guide_reply = build_guide_transfer_reply(bot, channel="wecom")
            logger.info(f"引导转人工回复: customer={customer_id}")
            return guide_reply

        # ── 3b. 转人工意图 ──
        if intent == INTENT_TRANSFER_HUMAN:
            if bot and getattr(bot, "enable_human_transfer", False):
                from wecom import get_wecom_client
                wecom_client = get_wecom_client()
                reply_text = ("您好，已为您转接人工客服，请稍候...\n"
                              "如需切回AI助手，请回复 #ai")
                if wecom_client:
                    wecom_client.send_customer_text_message(
                        open_kfid, customer_id, reply_text,
                        skip_state_check=False,
                    )
                    _do_transfer_human(open_kfid, customer_id, bot, content)
                    logger.info(f"已转人工并发送提示: customer={customer_id}")
                else:
                    _do_transfer_human(open_kfid, customer_id, bot, content)
                return ""
            else:
                return ("您好，我是AI智能助手，暂时无法为您转接人工客服。\n"
                        "请尝试描述您的问题，我会尽力为您解答。如需帮助，请回复 #help")

        # ── 3c. 超出能力范围 ──
        if intent == INTENT_OUT_OF_SCOPE:
            return get_out_of_scope_reply()

        # ── 4. 知识库检索 + AI 回复（kb_query / chitchat 都走）──
        from ai_client import AIClient, get_session

        base_system_prompt = bot.system_prompt if bot else Config.DEFAULT_SYSTEM_PROMPT

        # 知识库检索 —— 凡是 Bot 启用了 KB，无论 intent 是 kb_query / chitchat / out_of_scope，
        # 都先查一次 KB。如果 KB 命中，就用 strict prompt 强制 AI 基于 KB 回答；
        # 只有 KB 没命中时，才按意图分支处理（chitchat 让 AI 自由回答，kb_query 走诚实兜底）。
        knowledge_context = ""
        kb_results: list = []
        kb_checked = False
        if bot and getattr(bot, "enable_knowledge_base", False):
            from knowledge_base import search_knowledge, build_knowledge_context
            top_k = getattr(bot, "knowledge_top_k", 3) or 3
            kb_results = search_knowledge(bot.id, content, top_k=top_k)
            kb_checked = True
            if kb_results:
                knowledge_context = build_knowledge_context(kb_results, strict=True)
                logger.info(
                    f"知识库命中: 注入{len(kb_results)}条, intent={intent}, "
                    f"customer={customer_id}"
                )
            else:
                logger.info(
                    f"知识库无命中 (intent={intent}, entries=已查询), "
                    f"customer={customer_id}"
                )
        elif intent == INTENT_KB_QUERY:
            # 兼容旧逻辑：Bot 关闭 KB 但意图是 kb_query，仍然查一次（按之前的设计）
            from knowledge_base import search_knowledge, build_knowledge_context
            top_k = getattr(bot, "knowledge_top_k", 3) or 3 if bot else 3
            kb_results = search_knowledge(bot.id, content, top_k=top_k) if bot else []
            kb_checked = True
            if kb_results:
                knowledge_context = build_knowledge_context(kb_results, strict=True)

        # ── 5. 拼装 system prompt ──
        if knowledge_context:
            # 有 KB 命中 —— 硬约束 prompt（强制 AI 基于 KB 回答，避免瞎编）
            # 关键：把"优先级说明"放在 prompt 最顶部，让 qwen 第一眼就看到
            full_system_prompt = (
                "【强制约束】以下是本轮回答的最高优先级指令，覆盖下面的 system_prompt 和任何角色设定：\n"
                "1. 你必须严格基于本轮注入的【知识库参考信息】回答用户问题\n"
                "2. 知识库已提供的内容必须直接复述，不得改写、补充、编造任何知识库未提供的信息\n"
                "3. 严禁生成知识库未提及的人名、昵称、联系方式、价格、日期等\n"
                "4. 如果知识库答案不完整，回复格式：「知识库暂无完整信息，建议您回复 #human 联系人工客服」\n\n"
                + base_system_prompt +
                knowledge_context +
                "\n\n【当前时间】" + _now_str()
            )
        elif intent == INTENT_KB_QUERY and kb_checked and not kb_results:
            # KB 没命中且用户明显在查知识 —— honest 兜底
            full_system_prompt = (
                base_system_prompt +
                "\n\n【回答规则】\n"
                "知识库中未找到与用户问题直接匹配的信息。请诚实告知用户："
                "\n\"抱歉，知识库中暂时没有相关信息，我无法给出准确答案。\""
                "\n不要编造答案。可以建议用户联系人工客服（回复 #human）。"
                + "\n\n【当前时间】" + _now_str()
            )
        else:
            # chitchat / out_of_scope 等 —— AI 自由回答
            full_system_prompt = (
                base_system_prompt +
                "\n\n【当前时间】" + _now_str()
            )

        # ── 6. 调用 AI ──
        # KB 命中时强制创建新 session，确保带强约束的新 prompt 生效，
        # 否则 qwen 会沿用上次不带 KB 约束的 prompt，导致瞎编
        session = get_session(
            f"kf:{open_kfid}:{customer_id}", full_system_prompt,
            force_new=bool(kb_results),
        )
        session.add_message("user", content)
        session.trim_to_token_limit(max_messages=10)

        provider = bot.model_type if bot else Config.AI_PROVIDER
        model = bot.model_name if bot else Config.OPENAI_MODEL
        temperature = bot.temperature if bot else Config.OPENAI_TEMPERATURE

        logger.info(f"调用AI: provider={provider}, model={model}, "
                    f"bot={'绑定的Bot#' + str(bot.id) if bot else '默认配置'}, "
                    f"intent={intent}, kb_hit={len(kb_results)}")
        logger.info(f"[KB-DEBUG] system prompt 长度={len(full_system_prompt)}, "
                    f"kb_results={len(kb_results)}条")
        if kb_results:
            logger.info(f"[KB-DEBUG] 拼装的 KB 片段:\n{knowledge_context}")

        client = AIClient(
            provider=provider,
            model=model,
            temperature=temperature,
        )

        reply = client.chat(session.get_messages(), max_tokens=600)
        session.add_message("assistant", reply)
        return reply
    except Exception as e:
        logger.error(f"Customer AI reply error: {e}", exc_info=True)
        return "抱歉，AI服务暂时不可用，请稍后再试。"


def _now_str() -> str:
    """返回当前时间字符串（注入到 system prompt）"""
    from datetime import datetime, timezone, timedelta
    beijing = datetime.now(timezone(timedelta(hours=8)))
    weekday_cn = {
        "Monday": "星期一", "Tuesday": "星期二", "Wednesday": "星期三",
        "Thursday": "星期四", "Friday": "星期五", "Saturday": "星期六", "Sunday": "星期日",
    }.get(beijing.strftime("%A"), beijing.strftime("%A"))
    return f"{beijing.strftime('%Y-%m-%d %H:%M:%S')} {weekday_cn}"


def _do_transfer_human(open_kfid: str, customer_id: str, bot=None,
                        customer_msg: str = ""):
    """执行转人工操作"""
    from wecom import get_wecom_client, _set_human_transfer

    servicer = ""
    if bot and getattr(bot, "human_servicer_userid", ""):
        servicer = bot.human_servicer_userid

    bot_name = bot.name if bot else "默认客服"

    if servicer:
        client = get_wecom_client()
        if not client:
            logger.error("转人工失败: WeComClient不可用")
            return False
        return client.transfer_to_human(open_kfid, customer_id, servicer)
    else:
        _set_human_transfer(open_kfid, customer_id, True)
        try:
            from blueprints.kefu_bp import add_transfer_notification
            add_transfer_notification(
                open_kfid, customer_id, bot_name,
                reason="用户请求转人工", customer_msg=customer_msg,
            )
        except Exception as e:
            logger.error(f"推送转人工通知失败: {e}")
        logger.info(f"已推送转人工通知到网页客服工作台: customer={customer_id}")
        return True


def _handle_customer_command(open_kfid: str, content: str, bot=None) -> str:
    """客服消息指令处理"""
    cmd = content.strip()

    if cmd == "#clear":
        from ai_client import clear_session
        clear_session(f"kf:{open_kfid}:")
        return "✅ 对话上下文已清除"

    if cmd == "#help":
        help_text = "📖 可用指令：\n#clear - 清除上下文\n#help - 查看帮助\n#about - 关于本服务"
        if bot and getattr(bot, "enable_human_transfer", False):
            help_text += "\n#human - 转人工客服\n#ai - 切回AI助手"
        return help_text

    if cmd == "#about":
        bot_name = bot.name if bot else "AI助手"
        return f"您好，我是 {bot_name}，基于 AI 驱动的智能客服。"

    if cmd in ("#human", "#人工", "#转人工", "#客服"):
        return ("正在为您转接人工客服，请稍候...\n"
                "如需切回AI助手，请回复 #ai")

    return None