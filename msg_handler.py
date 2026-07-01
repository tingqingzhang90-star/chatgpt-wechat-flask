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

    流程：
    1. 根据 open_kfid 查找绑定的 Bot
    2. 检查指令
    3. 调用 AI 获取回复
    """
    if not content:
        return ""

    content = content.strip()

    if msgtype != "text":
        return "收到您的消息（暂不支持图片/语音/文件），请发送文字消息。如需帮助，请回复 #help"

    try:
        # 查找绑定的 Bot（移入 try 块，避免数据库异常导致无日志）
        bot = _find_bot_for_user(open_kfid)

        # 指令处理
        if content.startswith("#"):
            cmd_result = _handle_customer_command(open_kfid, content, bot)
            if cmd_result is not None:
                return cmd_result

        # AI 回复
        from ai_client import AIClient, get_session

        system_prompt = bot.system_prompt if bot else Config.DEFAULT_SYSTEM_PROMPT
        session = get_session(f"kf:{open_kfid}:{customer_id}", system_prompt)
        session.add_message("user", content)
        session.trim_to_token_limit(max_messages=10)

        provider = bot.model_type if bot else Config.AI_PROVIDER
        model = bot.model_name if bot else Config.OPENAI_MODEL
        temperature = bot.temperature if bot else Config.OPENAI_TEMPERATURE

        logger.info(f"调用AI: provider={provider}, model={model}, "
                     f"bot={'绑定的Bot#' + str(bot.id) if bot else '默认配置'}")

        client = AIClient(
            provider=provider,
            model=model,
            temperature=temperature,
        )

        # 客服消息限制较短回复，加快响应速度避免会话过期
        reply = client.chat(session.get_messages(), max_tokens=600)
        session.add_message("assistant", reply)
        return reply
    except Exception as e:
        logger.error(f"Customer AI reply error: {e}", exc_info=True)
        return "抱歉，AI服务暂时不可用，请稍后再试。"


def _handle_customer_command(open_kfid: str, content: str, bot=None) -> str:
    """客服消息指令处理"""
    cmd = content.strip()

    if cmd == "#clear":
        from ai_client import clear_session
        # 清除该客服下所有用户的会话
        clear_session(f"kf:{open_kfid}:")
        return "✅ 对话上下文已清除"

    if cmd == "#help":
        return "📖 可用指令：\n#clear - 清除上下文\n#help - 查看帮助\n#about - 关于本服务"

    if cmd == "#about":
        bot_name = bot.name if bot else "AI助手"
        return f"您好，我是 {bot_name}，基于 AI 驱动的智能客服。"

    return None
