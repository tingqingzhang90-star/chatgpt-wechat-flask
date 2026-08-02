"""
Bot 管理模块 - 对应原项目的 bot CRUD + Web 聊天
"""
from __future__ import annotations
import json
import logging
import time
from datetime import datetime, timezone
from flask import (Blueprint, request, jsonify, render_template,
                   Response, stream_with_context, current_app)
from flask_jwt_extended import jwt_required, get_jwt_identity
from flask_login import login_required, current_user
from models import (db, Bot, BotCustomerBinding, ChatHistory,
                    UserSession, SessionMessage, KnowledgeBase)
from ai_client import AIClient, get_session, clear_session, SessionContext
from config import Config

bot_bp = Blueprint("bot", __name__)
logger = logging.getLogger(__name__)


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
                      "temperature", "is_public",
                      "enable_human_transfer", "human_transfer_keywords",
                      "human_servicer_userid",
                      "enable_knowledge_base", "knowledge_top_k",
                      "intent_rules_text", "enable_ai_intent"]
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

    # ── 1. 意图识别（规则 + 可选 AI）──
    from intent_detector import (
        detect_intent_with_ai, get_greeting_reply, get_out_of_scope_reply,
        INTENT_GREETING, INTENT_KB_QUERY,
        INTENT_CHITCHAT, INTENT_OUT_OF_SCOPE, INTENT_TRANSFER_HUMAN,
        INTENT_GUIDE_TRANSFER,
    )
    from transfer_state import is_taken_over, simulate_servicer_reply

    # ── 1.0 接管模式：会话处于模拟人工接管中时，用户消息走"模拟客服"分支 ──
    if is_taken_over(bot_id, user_id):
        # 保存用户消息
        db.session.add(ChatHistory(
            bot_id=bot_id, user_identity=str(user_id),
            role="user", content=message,
        ))
        # 模拟客服回复
        reply = simulate_servicer_reply(message, bot)
        db.session.add(ChatHistory(
            bot_id=bot_id, user_identity=str(user_id),
            role="assistant", content=reply,
        ))
        db.session.commit()
        return jsonify({
            "code": 0,
            "data": {
                "reply": reply,
                "type": "human_servicer",
                "kb_hit": 0,
            }
        })

    intent = detect_intent_with_ai(message, bot)
    logger.info(f"[Web Chat] 意图: {intent}, message={message[:30]}")

    # 问候语直接返回
    if intent == INTENT_GREETING:
        greeting = get_greeting_reply(message, bot)
        return jsonify({"code": 0, "data": {"reply": greeting, "type": "text"}})

    # 超范围直接返回
    if intent == INTENT_OUT_OF_SCOPE:
        return jsonify({"code": 0,
                        "data": {"reply": get_out_of_scope_reply(), "type": "text"}})

    # ── 1b. 转人工（Web 端模拟模式）──
    #   Web 端没有真实企微通道，这里仅做"模拟接管"：
    #   - 返回结构化 type=transfer_human 让前端渲染专属卡片
    #   - 写一份模拟客服欢迎语
    #   - 后端维护一个 session 状态：接管中 → 后续消息不走 AI
    if intent == INTENT_TRANSFER_HUMAN:
        from transfer_state import take_over, get_servicer_name
        take_over(bot_id, user_id)
        servicer_name = get_servicer_name(bot)
        welcome = (
            f"✅ 已为您转接【{servicer_name}】\n\n"
            f"模拟人工客服模式已开启（仅 Web 测试有效）。\n"
            f"您可以点击下方「接管会话」进入接管模式，"
            f"或直接继续发消息由 AI 回答。\n\n"
            f"💡 切回 AI 请点击「切回 AI」按钮"
        )
        logger.info(f"[Web Chat] 转人工触发: bot={bot_id}, user={user_id}")
        return jsonify({
            "code": 0,
            "data": {
                "reply": welcome,
                "type": "transfer_human",
                "servicer_name": servicer_name,
                "kb_hit": 0,
            }
        })

    # ── 1c. 引导转人工（情绪/复杂需求触发）──
    #   不直接转人工，而是告诉用户输入什么关键词才能转
    #   同时返回关键词给前端做高亮展示
    if intent == INTENT_GUIDE_TRANSFER:
        from intent_detector import (
            build_guide_transfer_reply, get_transfer_keywords,
        )
        guide_reply = build_guide_transfer_reply(bot)
        transfer_kws = get_transfer_keywords(bot)
        logger.info(f"[Web Chat] 引导转人工: bot={bot_id}, kws={transfer_kws}")
        return jsonify({
            "code": 0,
            "data": {
                "reply": guide_reply,
                "type": "guide_transfer",
                "transfer_keywords": transfer_kws,
                "kb_hit": 0,
            }
        })

    # ── 2. 知识库检索 ──
    knowledge_context = ""
    kb_results: list = []
    if intent == INTENT_KB_QUERY:
        from knowledge_base import search_knowledge, build_knowledge_context
        top_k = getattr(bot, "knowledge_top_k", 3) or 3
        kb_results = search_knowledge(bot_id, message, top_k=top_k)
        if kb_results:
            knowledge_context = build_knowledge_context(kb_results, strict=True)
            logger.info(f"[Web Chat] KB 命中 {len(kb_results)} 条")

    # ── 3. 拼装 system prompt ──
    from msg_handler import _now_str
    base = bot.system_prompt or Config.DEFAULT_SYSTEM_PROMPT
    if knowledge_context:
        # 把"严格基于 KB"的强约束放到 prompt 最顶部，覆盖 bot 人设
        full_system_prompt = (
            "【强制约束】以下是本轮回答的最高优先级指令，覆盖下面的 system_prompt 和任何角色设定：\n"
            "1. 你必须严格基于本轮注入的【知识库参考信息】回答用户问题\n"
            "2. 知识库已提供的内容必须直接复述，不得改写、补充、编造任何知识库未提供的信息\n"
            "3. 严禁生成知识库未提及的人名、昵称、联系方式、价格、日期等\n"
            "4. 如果知识库答案不完整，回复格式：「知识库暂无完整信息，建议您回复 #human 联系人工客服」\n\n"
            + base + knowledge_context + "\n\n【当前时间】" + _now_str()
        )
    elif intent == INTENT_KB_QUERY:
        full_system_prompt = (
            base +
            "\n\n【回答规则】知识库中未找到与用户问题直接匹配的信息。"
            "请诚实告知用户：\"抱歉，知识库中暂时没有相关信息。\""
            "不要编造。可以建议回复 #human 转人工。" +
            "\n\n【当前时间】" + _now_str()
        )
    else:
        full_system_prompt = base + "\n\n【当前时间】" + _now_str()

    # ── 4. 保存用户消息 ──
    chat_record = ChatHistory(
        bot_id=bot_id,
        user_identity=str(user_id),
        role="user",
        content=message,
    )
    db.session.add(chat_record)
    db.session.commit()

    # ── 5. 获取会话上下文 ──
    # KB 命中时强制创建新 session，确保带强约束的新 prompt 生效
    session = get_session(f"web:{user_id}:bot:{bot_id}", full_system_prompt,
                          force_new=bool(kb_results))
    session.add_message("user", message)
    session.trim_to_token_limit(max_messages=10)

    # ── 6. 流式响应 ──
    client = AIClient(provider=bot.model_type, model=bot.model_name,
                      temperature=bot.temperature)

    def generate():
        full_reply = ""
        try:
            for chunk in client.chat_stream(session.get_messages()):
                full_reply += chunk
                yield f"data: {json.dumps({'chunk': chunk, 'kb_hit': len(kb_results)})}\n\n"
        except Exception as e:
            yield f"data: {json.dumps({'error': str(e)})}\n\n"
        finally:
            session.add_message("assistant", full_reply)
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


# ============ 模拟人工接管（Web 端调试用）============

@bot_bp.route("/api/bot/<int:bot_id>/chat/transfer", methods=["POST"])
@jwt_required()
def bot_chat_transfer(bot_id: int):
    """
    切换模拟人工接管状态
    body: {"action": "take_over" | "release" | "status"}
    """
    from transfer_state import (
        take_over, release, is_taken_over, get_status, get_servicer_name,
    )

    user_id = int(get_jwt_identity())
    bot = Bot.query.get(bot_id)
    if not bot:
        return jsonify({"code": 404, "msg": "机器人不存在"}), 404

    data = request.get_json() or {}
    action = (data.get("action") or "status").strip()
    servicer_name = get_servicer_name(bot)

    if action == "take_over":
        take_over(bot_id, user_id, servicer_name)
        return jsonify({
            "code": 0, "msg": "已进入模拟人工接管模式",
            "data": {
                "taken_over": True,
                "servicer_name": servicer_name,
            }
        })

    if action == "release":
        was_taken = release(bot_id, user_id)
        return jsonify({
            "code": 0, "msg": "已切回 AI 助手" if was_taken else "未处于接管状态",
            "data": {
                "taken_over": False,
                "servicer_name": servicer_name,
            }
        })

    # 默认查询状态
    status = get_status(bot_id, user_id)
    return jsonify({
        "code": 0,
        "data": {
            "taken_over": is_taken_over(bot_id, user_id),
            "servicer_name": servicer_name,
            "status": status,
        }
    })


# ============ 意图识别测试 API ============

@bot_bp.route("/api/bot/<int:bot_id>/intent/test")
@jwt_required()
def intent_test(bot_id: int):
    """测试意图识别（供 Bot 详情页调试用）
    GET /api/bot/<id>/intent/test?query=xxx
    返回：
      - intent: 意图类型
      - source: rule / ai / cache
      - knowledge_hits: 知识库命中条数
      - knowledge_titles: 命中的标题列表
    """
    from intent_detector import detect_intent_with_ai
    from knowledge_base import search_knowledge

    user_id = int(get_jwt_identity())
    bot = Bot.query.filter_by(id=bot_id, user_id=user_id).first()
    if not bot:
        return jsonify({"code": 404, "msg": "机器人不存在"}), 404

    query = (request.args.get("query") or "").strip()
    if not query:
        return jsonify({"code": 400, "msg": "query 不能为空"}), 400

    # 1. 意图识别
    intent = detect_intent_with_ai(query, bot)
    enable_ai = bool(getattr(bot, "enable_ai_intent", False))
    source = "rule"  # 默认值
    if intent in ("kb_query", "chitchat", "out_of_scope"):
        source = "ai" if enable_ai else "rule"
    elif intent in ("greeting", "transfer_human"):
        source = "rule"
    else:
        source = "rule"

    # 2. 知识库检索（用于调试）
    top_k = getattr(bot, "knowledge_top_k", 3) or 3
    kb_results = search_knowledge(bot_id, query, top_k=top_k)

    return jsonify({
        "code": 0,
        "data": {
            "query": query,
            "intent": intent,
            "source": source,
            "enable_ai_intent": enable_ai,
            "knowledge_hits": len(kb_results),
            "knowledge_titles": [r["title"] for r in kb_results if r.get("title")],
            "knowledge_scores": [r["score"] for r in kb_results],
        }
    })


# ============ 知识库管理 API ============

@bot_bp.route("/api/bot/<int:bot_id>/knowledge/list")
@jwt_required()
def knowledge_list(bot_id: int):
    """获取知识库条目列表"""
    user_id = int(get_jwt_identity())
    bot = Bot.query.filter_by(id=bot_id, user_id=user_id).first()
    if not bot:
        return jsonify({"code": 404, "msg": "机器人不存在"}), 404

    entries = KnowledgeBase.query.filter_by(bot_id=bot_id).order_by(
        KnowledgeBase.updated_at.desc()).all()
    return jsonify({"code": 0, "data": {"list": [e.to_dict() for e in entries]}})


@bot_bp.route("/api/bot/<int:bot_id>/knowledge/create", methods=["POST"])
@jwt_required()
def knowledge_create(bot_id: int):
    """创建知识库条目"""
    user_id = int(get_jwt_identity())
    bot = Bot.query.filter_by(id=bot_id, user_id=user_id).first()
    if not bot:
        return jsonify({"code": 404, "msg": "机器人不存在"}), 404

    data = request.get_json() or {}
    question = (data.get("question") or "").strip()
    answer = (data.get("answer") or "").strip()
    if not question or not answer:
        return jsonify({"code": 400, "msg": "问题和答案不能为空"}), 400

    entry = KnowledgeBase(
        bot_id=bot_id,
        title=data.get("title", ""),
        question=question,
        answer=answer,
        keywords=data.get("keywords", ""),
        is_active=data.get("is_active", True),
    )
    db.session.add(entry)
    db.session.commit()
    return jsonify({"code": 0, "data": entry.to_dict()})


@bot_bp.route("/api/bot/<int:bot_id>/knowledge/<int:kb_id>/update", methods=["POST"])
@jwt_required()
def knowledge_update(bot_id: int, kb_id: int):
    """更新知识库条目"""
    user_id = int(get_jwt_identity())
    bot = Bot.query.filter_by(id=bot_id, user_id=user_id).first()
    if not bot:
        return jsonify({"code": 404, "msg": "机器人不存在"}), 404

    entry = KnowledgeBase.query.filter_by(id=kb_id, bot_id=bot_id).first()
    if not entry:
        return jsonify({"code": 404, "msg": "知识条目不存在"}), 404

    data = request.get_json() or {}
    for field in ["title", "question", "answer", "keywords", "is_active"]:
        if field in data:
            setattr(entry, field, data[field])
    db.session.commit()
    return jsonify({"code": 0, "data": entry.to_dict()})


@bot_bp.route("/api/bot/<int:bot_id>/knowledge/<int:kb_id>/delete", methods=["POST"])
@jwt_required()
def knowledge_delete(bot_id: int, kb_id: int):
    """删除知识库条目"""
    user_id = int(get_jwt_identity())
    bot = Bot.query.filter_by(id=bot_id, user_id=user_id).first()
    if not bot:
        return jsonify({"code": 404, "msg": "机器人不存在"}), 404

    entry = KnowledgeBase.query.filter_by(id=kb_id, bot_id=bot_id).first()
    if not entry:
        return jsonify({"code": 404, "msg": "知识条目不存在"}), 404

    db.session.delete(entry)
    db.session.commit()
    return jsonify({"code": 0, "msg": "删除成功"})


@bot_bp.route("/api/bot/<int:bot_id>/knowledge/search")
@jwt_required()
def knowledge_search(bot_id: int):
    """测试知识库检索"""
    user_id = int(get_jwt_identity())
    bot = Bot.query.filter_by(id=bot_id, user_id=user_id).first()
    if not bot:
        return jsonify({"code": 404, "msg": "机器人不存在"}), 404

    query = request.args.get("q", "")
    if not query:
        return jsonify({"code": 400, "msg": "查询词不能为空"}), 400

    from knowledge_base import search_knowledge
    results = search_knowledge(bot_id, query, top_k=5)
    return jsonify({"code": 0, "data": {"results": results, "count": len(results)}})


@bot_bp.route("/api/bot/<int:bot_id>/knowledge/import", methods=["POST"])
@jwt_required()
def knowledge_import(bot_id: int):
    """批量导入知识库（支持多文件上传: csv/json/txt/md/xlsx）"""
    user_id = int(get_jwt_identity())
    bot = Bot.query.filter_by(id=bot_id, user_id=user_id).first()
    if not bot:
        return jsonify({"code": 404, "msg": "机器人不存在"}), 404

    files = request.files.getlist("files")
    if not files:
        return jsonify({"code": 400, "msg": "请至少上传一个文件"}), 400

    from kb_importer import parse_file

    total_imported = 0
    total_skipped = 0
    file_results = []

    for f in files:
        filename = f.filename or "unknown"
        file_data = f.read()
        try:
            items = parse_file(filename, file_data)
        except ValueError as e:
            file_results.append({"filename": filename, "status": "error", "msg": str(e)})
            continue
        except Exception as e:
            file_results.append({"filename": filename, "status": "error",
                                  "msg": f"解析失败: {e}"})
            continue

        count = 0
        for item in items:
            entry = KnowledgeBase(
                bot_id=bot_id,
                title=item["title"],
                question=item["question"],
                answer=item["answer"],
                keywords=item["keywords"],
                is_active=True,
            )
            db.session.add(entry)
            count += 1

        db.session.commit()
        total_imported += count
        total_skipped += len(items) - count  # 理论上 cleaned 已过滤，这里应为0
        file_results.append({
            "filename": filename,
            "status": "success",
            "imported": count,
            "total": len(items),
        })

    logger.info(f"知识库批量导入: bot={bot_id}, 导入{total_imported}条, "
                 f"文件数={len(files)}")
    return jsonify({
        "code": 0,
        "msg": f"导入完成: 成功{total_imported}条",
        "data": {
            "total_imported": total_imported,
            "total_skipped": total_skipped,
            "file_results": file_results,
        }
    })


@bot_bp.route("/api/bot/<int:bot_id>/knowledge/template")
def knowledge_template(bot_id: int):
    """下载知识库导入模板 (csv/txt)

    注意：此接口允许匿名访问（通过临时 download_token 鉴权），
    因为 <a href> 浏览器导航无法附带 Authorization Header。
    鉴权逻辑在 knowledge_template_token() 中完成。
    """
    from kb_importer import get_template_csv, get_template_txt
    from flask import Response

    # 验证临时 token
    token = request.args.get("token", "")
    if not _verify_download_token(bot_id, token):
        return jsonify({"code": 401, "msg": "Unauthorized"}), 401

    bot = Bot.query.get(bot_id)
    if not bot:
        return jsonify({"code": 404, "msg": "机器人不存在"}), 404

    fmt = request.args.get("format", "csv").lower()

    if fmt == "txt":
        content = get_template_txt()
        return Response(
            content,
            mimetype="text/plain",
            headers={"Content-Disposition": "attachment; filename=knowledge_template.txt"}
        )
    else:
        content = get_template_csv()
        return Response(
            content,
            mimetype="text/csv",
            headers={"Content-Disposition": "attachment; filename=knowledge_template.csv"}
        )


# 临时下载 token 存储（内存，进程级）
# 格式: {token: {"bot_id": int, "expire": timestamp}}
_download_tokens: dict = {}
_DOWNLOAD_TOKEN_TTL = 300  # 5 分钟


def _generate_download_token(bot_id: int) -> str:
    """生成临时下载 token（短时有效，仅用于模板/媒体代理等浏览器无法设 header 的场景）"""
    import secrets
    token = secrets.token_urlsafe(32)
    _download_tokens[token] = {
        "bot_id": bot_id,
        "expire": time.time() + _DOWNLOAD_TOKEN_TTL,
    }
    # 清理过期
    now = time.time()
    expired = [k for k, v in _download_tokens.items() if v["expire"] <= now]
    for k in expired:
        _download_tokens.pop(k, None)
    return token


def _verify_download_token(bot_id: int, token: str) -> bool:
    """校验临时下载 token"""
    if not token:
        return False
    item = _download_tokens.get(token)
    if not item:
        return False
    if item["expire"] < time.time():
        _download_tokens.pop(token, None)
        return False
    if item["bot_id"] != bot_id:
        return False
    return True


@bot_bp.route("/api/bot/<int:bot_id>/knowledge/template-url")
@jwt_required()
def knowledge_template_token(bot_id: int):
    """生成模板下载的临时 URL（前端 JS 调用获取后跳转）

    GET /api/bot/<id>/knowledge/template-url?format=csv
    返回: {"code":0, "data":{"url":"/api/bot/<id>/knowledge/template?token=xxx&format=csv"}}
    """
    user_id = int(get_jwt_identity())
    bot = Bot.query.filter_by(id=bot_id, user_id=user_id).first()
    if not bot:
        return jsonify({"code": 404, "msg": "机器人不存在"}), 404

    fmt = request.args.get("format", "csv").lower()
    token = _generate_download_token(bot_id)
    url = f"/api/bot/{bot_id}/knowledge/template?token={token}&format={fmt}"
    return jsonify({"code": 0, "data": {"url": url, "expires_in": _DOWNLOAD_TOKEN_TTL}})


@bot_bp.route("/api/bot/<int:bot_id>/knowledge/clear", methods=["POST"])
@jwt_required()
def knowledge_clear(bot_id: int):
    """清空知识库（删除该Bot下所有条目）"""
    user_id = int(get_jwt_identity())
    bot = Bot.query.filter_by(id=bot_id, user_id=user_id).first()
    if not bot:
        return jsonify({"code": 404, "msg": "机器人不存在"}), 404

    count = KnowledgeBase.query.filter_by(bot_id=bot_id).delete()
    db.session.commit()
    logger.info(f"清空知识库: bot={bot_id}, 删除{count}条")
    return jsonify({"code": 0, "msg": f"已清空 {count} 条知识"})


# ============ 仪表盘统计 API ============

@bot_bp.route("/api/bot/dashboard-stats")
@login_required
def dashboard_stats():
    """仪表盘统计数据 - 供 dashboard.html 前端 JS 调用"""
    from models import KfMessage, SystemConfig
    from datetime import date

    # 今日对话数：统计今日不重复客户数（从客服消息表）
    today_start = datetime.now().replace(
        hour=0, minute=0, second=0, microsecond=0)
    today_customers = db.session.query(
        db.func.count(db.func.distinct(KfMessage.customer_id))
    ).filter(
        KfMessage.direction == "in",
        KfMessage.created_at >= today_start
    ).scalar() or 0

    # 当前模型
    current_model = SystemConfig.get_db_value("openai_model", "-")

    # 服务状态：简单检查企微配置是否完整
    corp_id = SystemConfig.get_db_value("wecom_corp_id", "")
    agent_id = SystemConfig.get_db_value("wecom_agent_id", "")
    service_status = "运行中" if (corp_id and agent_id) else "未配置"

    # 额外统计
    today_msg_count = KfMessage.query.filter(
        KfMessage.created_at >= today_start,
        KfMessage.direction == "in"
    ).count()

    return jsonify({
        "code": 0,
        "data": {
            "today_conversations": today_customers,   # 今日对话数（去重客户）
            "today_messages": today_msg_count,         # 今日消息数
            "current_model": current_model,            # 当前AI模型
            "service_status": service_status,          # 服务状态
        }
    })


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


@bot_bp.route("/bot/<int:bot_id>/knowledge")
@login_required
def bot_knowledge_page(bot_id: int):
    """知识库管理页"""
    bot = Bot.query.filter_by(id=bot_id, user_id=current_user.id).first()
    if not bot:
        return "机器人不存在", 404
    return render_template("knowledge.html", bot=bot)
