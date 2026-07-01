"""
消息处理核心逻辑 - 从 app.py 拆分出来，避免循环导入
对应原项目的 ChatLogic + CustomerChatLogic
"""
from __future__ import annotations
import logging
from config import Config

logger = logging.getLogger(__name__)


def handle_wecom_message(msg_type: str, from_user: str, to_user: str,
                         content: str, xml_data: dict) -> str | None:
    """
    处理企业微信消息的主入口
    对应原项目的 ChatLogic.Chat() 和 CustomerChatLogic.CustomerChat()
    """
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
    """处理文本消息"""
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
    """根据用户身份查找绑定的Bot"""
    from models import BotCustomerBinding
    binding = BotCustomerBinding.query.filter_by(open_kfid=from_user).first()
    if binding:
        return binding.bot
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


def handle_customer_message(open_kfid: str, customer_id: str,
                            msgtype: str, content: str,
                            msgid: str = "") -> str:
    """
    处理企业微信客服消息（外部微信用户）
    对应原项目的 CustomerChatLogic.CustomerChat()

    流程（参考 Weixinchart 设计，意图识别前置）：
    1. 根据 open_kfid 查找绑定的 Bot
    2. 检查指令（#clear/#help/#human等）
    3. AI意图识别（greeting/转人工/知识库查询/普通咨询）
       - greeting：直接返回预设回复，不调AI
       - transfer_human：根据配置决定是否转人工，否则提示
    4. 知识库检索增强（RAG）
    5. 调用 AI 获取回复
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
                    # 先发消息再转人工，避免转人工后状态变更导致发送失败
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

        # ── 2. AI意图识别（前置，参考 Weixinchart）──
        from intent_detector import (
            detect_intent, get_greeting_reply,
            INTENT_TRANSFER_HUMAN, INTENT_GREETING,
        )

        intent = detect_intent(content, bot)
        logger.info(f"意图识别结果: {intent}, customer={customer_id}")

        # ── 3a. 问候语意图：直接返回预设回复，不调用AI ──
        if intent == INTENT_GREETING:
            reply = get_greeting_reply(content, bot)
            logger.info(f"问候语预设回复: {reply[:50]}")
            return reply

        # ── 3b. 转人工意图处理 ──
        if intent == INTENT_TRANSFER_HUMAN:
            if bot and getattr(bot, "enable_human_transfer", False):
                # 关键：先发送提示消息，再执行转人工
                # 因为转人工后 state=2/3，send_customer_text_message 会因状态检查失败
                from wecom import get_wecom_client
                wecom_client = get_wecom_client()
                reply_text = ("您好，已为您转接人工客服，请稍候...\n"
                              "如需切回AI助手，请回复 #ai")
                if wecom_client:
                    # 先发消息（此时 state 还是 1，可以正常发送）
                    wecom_client.send_customer_text_message(
                        open_kfid, customer_id, reply_text,
                        skip_state_check=False,
                    )
                    # 再执行转人工（走网页客服通知流程，state保持1）
                    _do_transfer_human(open_kfid, customer_id, bot, content)
                    logger.info(f"已转人工并发送提示: customer={customer_id}")
                else:
                    _do_transfer_human(open_kfid, customer_id, bot, content)
                # 返回空字符串，表示消息已自行发送，wecom.py 不需要再发
                return ""
            else:
                # 未启用转人工功能，礼貌告知
                return ("您好，我是AI智能助手，暂时无法为您转接人工客服。\n"
                        "请尝试描述您的问题，我会尽力为您解答。如需帮助，请回复 #help")

        # ── 4. 知识库检索 + AI回复 ──
        from ai_client import AIClient, get_session

        system_prompt = bot.system_prompt if bot else Config.DEFAULT_SYSTEM_PROMPT

        # 知识库检索增强
        knowledge_context = ""
        if bot and getattr(bot, "enable_knowledge_base", False):
            from knowledge_base import search_knowledge, build_knowledge_context
            top_k = getattr(bot, "knowledge_top_k", 3) or 3
            kb_results = search_knowledge(bot.id, content, top_k=top_k)
            knowledge_context = build_knowledge_context(kb_results)
            if knowledge_context:
                logger.info(f"知识库命中，注入上下文: {len(kb_results)}条")

        # 构建增强后的system prompt
        full_system_prompt = system_prompt + knowledge_context

        session = get_session(f"kf:{open_kfid}:{customer_id}", full_system_prompt)
        session.add_message("user", content)
        session.trim_to_token_limit(max_messages=10)

        provider = bot.model_type if bot else Config.AI_PROVIDER
        model = bot.model_name if bot else Config.OPENAI_MODEL
        temperature = bot.temperature if bot else Config.OPENAI_TEMPERATURE

        logger.info(f"调用AI: provider={provider}, model={model}, "
                     f"bot={'绑定的Bot#' + str(bot.id) if bot else '默认配置'}, "
                     f"intent={intent}")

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


def _do_transfer_human(open_kfid: str, customer_id: str, bot=None,
                        customer_msg: str = ""):
    """执行转人工操作

    策略：
    - 如果Bot配置了 human_servicer_userid（指定接待人员），调用企微转人工API
      （会话状态变为2/3，由企微端接待人员处理）
    - 如果未指定接待人员，走网页客服工作台流程：
      不调用企微API（会话状态保持1），仅设置内部转人工标记并推送通知到网页客服端。
      客服接听后通过 send_msg API 回复（与AI回复同路径，state=1可正常发送）。
    """
    from wecom import get_wecom_client, _set_human_transfer

    servicer = ""
    if bot and getattr(bot, "human_servicer_userid", ""):
        servicer = bot.human_servicer_userid

    bot_name = bot.name if bot else "默认客服"

    if servicer:
        # 指定了接待人员 → 使用企微转人工API（state→2/3）
        client = get_wecom_client()
        if not client:
            logger.error("转人工失败: WeComClient不可用")
            return False
        return client.transfer_to_human(open_kfid, customer_id, servicer)
    else:
        # 未指定接待人员 → 网页客服工作台流程
        # 1. 设置转人工标记（阻止AI自动回复，客户可发 #ai 取消）
        _set_human_transfer(open_kfid, customer_id, True)
        # 2. 推送通知到网页客服工作台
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
