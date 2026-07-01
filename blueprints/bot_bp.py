"""
Bot 管理模块 - 对应原项目的 bot CRUD + Web 聊天
"""
from __future__ import annotations
import json
from datetime import datetime, timezone
from flask import (Blueprint, request, jsonify, render_template,
                   Response, stream_with_context, current_app)
from flask_jwt_extended import jwt_required, get_jwt_identity
from flask_login import login_required, current_user
from models import (db, Bot, BotCustomerBinding, ChatHistory,
                    UserSession, SessionMessage)
from ai_client import AIClient, get_session, clear_session, SessionContext
from config import Config

bot_bp = Blueprint("bot", __name__)


# ============ API 接口 ============

@bot_bp.route("/api/bot/list")
@jwt_required()
def bot_list():
    """获取机器人列表"""
    user_id = int(get_jwt_identity())
    page = request.args.get("page", 1, type=int)
    per_page = request.args.get("per_page", 20, type=int)

    query = Bot.query.filter_by(user_id=user_id)
    bots = query.order_by(Bot.updated_at.desc()).offset(
        (page - 1) * per_page).limit(per_page).all()
    total = query.count()

    return jsonify({
        "code": 0,
        "data": {
            "list": [b.to_dict() for b in bots],
            "total": total,
            "page": page,
        }
    })


@bot_bp.route("/api/bot/create", methods=["POST"])
@jwt_required()
def bot_create():
    """创建机器人"""
    user_id = int(get_jwt_identity())
    data = request.get_json() or {}

    bot = Bot(
        user_id=user_id,
        name=data.get("name", "新机器人"),
        description=data.get("description", ""),
        system_prompt=data.get("system_prompt",
                               Config.DEFAULT_SYSTEM_PROMPT),
        welcome_msg=data.get("welcome_msg", "你好！我是AI助手，有什么可以帮你的？"),
        model_type=data.get("model_type", "openai"),
        model_name=data.get("model_name", Config.OPENAI_MODEL),
        temperature=data.get("temperature", Config.OPENAI_TEMPERATURE),
        is_public=data.get("is_public", False),
    )
    db.session.add(bot)
    db.session.commit()

    return jsonify({"code": 0, "data": bot.to_dict()})


@bot_bp.route("/api/bot/<int:bot_id>/detail")
@jwt_required()
def bot_detail(bot_id: int):
    """获取机器人详情"""
    user_id = int(get_jwt_identity())
    bot = Bot.query.filter_by(id=bot_id, user_id=user_id).first()
    if not bot:
        return jsonify({"code": 404, "msg": "机器人不存在"}), 404
    return jsonify({"code": 0, "data": bot.to_dict()})


@bot_bp.route("/api/bot/<int:bot_id>/update", methods=["POST"])
@jwt_required()
def bot_update(bot_id: int):
    """更新机器人配置"""
    user_id = int(get_jwt_identity())
    bot = Bot.query.filter_by(id=bot_id, user_id=user_id).first()
    if not bot:
        return jsonify({"code": 404, "msg": "机器人不存在"}), 404

    data = request.get_json() or {}
    allowed_fields = ["name", "description", "avatar", "system_prompt",
                      "welcome_msg", "model_type", "model_name",
                      "temperature", "is_public"]
    for field in allowed_fields:
        if field in data:
            setattr(bot, field, data[field])

    bot.updated_at = datetime.now(timezone.utc)
    db.session.commit()
    return jsonify({"code": 0, "data": bot.to_dict()})


@bot_bp.route("/api/bot/<int:bot_id>/delete", methods=["POST"])
@jwt_required()
def bot_delete(bot_id: int):
    """删除机器人"""
    user_id = int(get_jwt_identity())
    bot = Bot.query.filter_by(id=bot_id, user_id=user_id).first()
    if not bot:
        return jsonify({"code": 404, "msg": "机器人不存在"}), 404
    db.session.delete(bot)
    db.session.commit()
    return jsonify({"code": 0, "msg": "删除成功"})


@bot_bp.route("/api/bot/<int:bot_id>/customer/bind", methods=["POST"])
@jwt_required()
def bot_customer_bind(bot_id: int):
    """绑定客服账号 - 对应原项目 botcustomerupdatelogic"""
    user_id = int(get_jwt_identity())
    bot = Bot.query.filter_by(id=bot_id, user_id=user_id).first()
    if not bot:
        return jsonify({"code": 404, "msg": "机器人不存在"}), 404

    data = request.get_json() or {}
    open_kfid = data.get("open_kfid", "").strip()
    if not open_kfid:
        return jsonify({"code": 400, "msg": "客服账号不能为空"}), 400

    # 先删除该客服的旧绑定
    BotCustomerBinding.query.filter_by(open_kfid=open_kfid).delete()
    # 添加新绑定
    binding = BotCustomerBinding(bot_id=bot_id, open_kfid=open_kfid)
    db.session.add(binding)
    db.session.commit()

    return jsonify({"code": 0, "msg": "绑定成功"})


@bot_bp.route("/api/bot/<int:bot_id>/customer/unbind", methods=["POST"])
@jwt_required()
def bot_customer_unbind(bot_id: int):
    """解绑客服账号"""
    user_id = int(get_jwt_identity())
    bot = Bot.query.filter_by(id=bot_id, user_id=user_id).first()
    if not bot:
        return jsonify({"code": 404, "msg": "机器人不存在"}), 404

    data = request.get_json() or {}
    open_kfid = data.get("open_kfid", "").strip()
    BotCustomerBinding.query.filter_by(bot_id=bot_id, open_kfid=open_kfid).delete()
    db.session.commit()
    return jsonify({"code": 0, "msg": "解绑成功"})


@bot_bp.route("/api/bot/explore/list")
def bot_explore():
    """公开 Bot 发现页"""
    page = request.args.get("page", 1, type=int)
    bots = Bot.query.filter_by(is_public=True).order_by(
        Bot.updated_at.desc()).limit(50).all()
    return jsonify({
        "code": 0,
        "data": {"list": [b.to_dict() for b in bots]}
    })


@bot_bp.route("/api/bot/<int:bot_id>/chat", methods=["POST"])
@jwt_required()
def bot_chat(bot_id: int):
    """Web 端 Bot 聊天（SSE 流式返回）"""
    user_id = int(get_jwt_identity())
    bot = Bot.query.get(bot_id)
    if not bot:
        return jsonify({"code": 404, "msg": "机器人不存在"}), 404

    data = request.get_json() or {}
    message = data.get("message", "").strip()
    if not message:
        return jsonify({"code": 400, "msg": "消息不能为空"}), 400

    # 指令处理
    if message.startswith("#"):
        cmd_result = _handle_command(bot, message, str(user_id))
        if cmd_result is not None:
            return jsonify({"code": 0, "data": {"reply": cmd_result, "type": "text"}})

    # 保存用户消息
    chat_record = ChatHistory(
        bot_id=bot_id,
        user_identity=str(user_id),
        role="user",
        content=message,
    )
    db.session.add(chat_record)
    db.session.commit()

    # 获取会话上下文
    session = get_session(f"web:{user_id}:bot:{bot_id}", bot.system_prompt)
    session.add_message("user", message)

    # 流式响应
    client = AIClient(provider=bot.model_type, model=bot.model_name,
                      temperature=bot.temperature)

    def generate():
        full_reply = ""
        try:
            for chunk in client.chat_stream(session.get_messages()):
                full_reply += chunk
                yield f"data: {json.dumps({'chunk': chunk})}\n\n"
        except Exception as e:
            yield f"data: {json.dumps({'error': str(e)})}\n\n"
        finally:
            session.add_message("assistant", full_reply)
            # 保存回复
            assistant_record = ChatHistory(
                bot_id=bot_id,
                user_identity=str(user_id),
                role="assistant",
                content=full_reply,
            )
            db.session.add(assistant_record)
            db.session.commit()
            yield "data: [DONE]\n\n"

    return Response(
        stream_with_context(generate()),
        content_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        }
    )


@bot_bp.route("/api/bot/<int:bot_id>/chat/history")
@jwt_required()
def bot_chat_history(bot_id: int):
    """获取聊天历史"""
    user_id = int(get_jwt_identity())
    page = request.args.get("page", 1, type=int)
    per_page = request.args.get("per_page", 50, type=int)

    query = ChatHistory.query.filter_by(
        bot_id=bot_id, user_identity=str(user_id)
    ).order_by(ChatHistory.created_at.asc())

    total = query.count()
    records = query.offset((page - 1) * per_page).limit(per_page).all()

    return jsonify({
        "code": 0,
        "data": {
            "list": [r.to_dict() for r in records],
            "total": total,
        }
    })


@bot_bp.route("/api/bot/<int:bot_id>/chat/history/clear", methods=["POST"])
@jwt_required()
def bot_chat_history_clear(bot_id: int):
    """清除聊天历史和上下文"""
    user_id = int(get_jwt_identity())
    ChatHistory.query.filter_by(
        bot_id=bot_id, user_identity=str(user_id)
    ).delete()
    db.session.commit()
    clear_session(f"web:{user_id}:bot:{bot_id}")
    return jsonify({"code": 0, "msg": "已清除"})


# ============ 指令处理 ============

def _handle_command(bot: Bot, message: str, user_id: str) -> str | None:
    """处理 # 开头的指令"""
    cmd = message.strip()

    if cmd == "#clear":
        clear_session(f"web:{user_id}:bot:{bot.id}")
        return "✅ 上下文已清除"

    if cmd == "#help":
        return _help_text()

    if cmd == "#about":
        return "AI ChatBot v1.0 | 基于 Python Flask 构建的企业微信AI客服系统"

    if cmd.startswith("#model:"):
        new_model = cmd[7:].strip()
        bot.model_name = new_model
        db.session.commit()
        return f"✅ 模型已切换为 {new_model}"

    if cmd.startswith("#prompt:"):
        new_prompt = cmd[8:].strip()
        bot.system_prompt = new_prompt
        db.session.commit()
        clear_session(f"web:{user_id}:bot:{bot.id}")
        return f"✅ System Prompt 已更新"

    if cmd.startswith("#temp:"):
        try:
            new_temp = float(cmd[6:].strip())
            bot.temperature = max(0, min(2, new_temp))
            db.session.commit()
            return f"✅ Temperature 已设置为 {bot.temperature}"
        except ValueError:
            return "❌ 无效的温度值 (0-2)"

    return None  # 非指令，走正常聊天流程


def _help_text() -> str:
    return """📖 可用指令：
#clear - 清除上下文
#help - 查看帮助
#about - 关于
#model:xxx - 切换模型
#prompt:xxx - 修改System Prompt
#temp:0.8 - 修改Temperature (0-2)"""


# ============ 页面路由 ============

@bot_bp.route("/")
@login_required
def dashboard():
    """后台首页"""
    bots = Bot.query.filter_by(user_id=current_user.id).order_by(
        Bot.updated_at.desc()).all()
    return render_template("dashboard.html", bots=bots,
                           app_config=current_app.config)


@bot_bp.route("/bots")
@login_required
def bots_page():
    """机器人管理页"""
    bots = Bot.query.filter_by(user_id=current_user.id).order_by(
        Bot.updated_at.desc()).all()
    return render_template("bots.html", bots=bots)


@bot_bp.route("/bot/<int:bot_id>")
@login_required
def bot_page(bot_id: int):
    """机器人详情/编辑页"""
    bot = Bot.query.filter_by(id=bot_id, user_id=current_user.id).first()
    if not bot:
        return "机器人不存在", 404
    return render_template("bot_detail.html", bot=bot)


@bot_bp.route("/bot/<int:bot_id>/chat")
@login_required
def bot_chat_page(bot_id: int):
    """Web 聊天页"""
    bot = Bot.query.get(bot_id)
    if not bot:
        return "机器人不存在", 404
    return render_template("chat.html", bot=bot)
