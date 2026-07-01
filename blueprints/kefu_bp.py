"""
网页客服端蓝图 - 客服人员在网页上查看客户消息并回复
核心设计：会话状态始终保持在1(智能助手)，客服通过KF API回复，无需状态转换
"""
import logging
import time
import json
from flask import (Blueprint, request, jsonify, render_template,
                   Response, current_app)
from flask_jwt_extended import jwt_required, get_jwt_identity
from flask_login import login_required
from models import db, KfMessage, BotCustomerBinding, Bot
from sqlalchemy import func, desc

logger = logging.getLogger(__name__)

kefu_bp = Blueprint("kefu", __name__)

# ── 客服接管会话管理（内存，进程级）──
# 当客服接管后，AI不再自动回复该会话
_agent_handling_sessions: dict = {}  # "open_kfid:customer_id" -> {"agent": email, "since": timestamp}


def _session_key(open_kfid: str, customer_id: str) -> str:
    return f"{open_kfid}:{customer_id}"


def is_agent_handling(open_kfid: str, customer_id: str) -> bool:
    """判断该会话是否被客服接管"""
    return _session_key(open_kfid, customer_id) in _agent_handling_sessions


def set_agent_handling(open_kfid: str, customer_id: str, agent_email: str):
    """客服接管会话"""
    _agent_handling_sessions[_session_key(open_kfid, customer_id)] = {
        "agent": agent_email,
        "since": time.time(),
    }


def clear_agent_handling(open_kfid: str, customer_id: str):
    """释放会话（交回AI）"""
    _agent_handling_sessions.pop(_session_key(open_kfid, customer_id), None)


# ── 转人工通知队列（内存，进程级）──
# AI意图识别到转人工时，推入此队列，网页客服端轮询获取并接听
# 会话状态保持1(智能助手)，客服接听后通过send_msg回复（与AI回复同路径）
_transfer_notifications: dict = {}  # "open_kfid:customer_id" -> notification dict
_TRANSFER_TIMEOUT = 120  # 转人工通知超时秒数


def add_transfer_notification(open_kfid: str, customer_id: str,
                               bot_name: str = "", reason: str = "",
                               customer_msg: str = ""):
    """添加转人工通知到队列（AI识别到转人工意图时调用）"""
    key = _session_key(open_kfid, customer_id)
    _transfer_notifications[key] = {
        "open_kfid": open_kfid,
        "customer_id": customer_id,
        "bot_name": bot_name,
        "reason": reason or "用户请求转人工",
        "customer_msg": customer_msg,
        "created_at": time.time(),
        "status": "pending",  # pending / accepted / timeout / dismissed
        "assigned_to": "",
        "accepted_at": None,
    }
    logger.info(f"转人工通知已入队: customer={customer_id}, bot={bot_name}, reason={reason}")


def remove_transfer_notification(open_kfid: str, customer_id: str):
    """移除转人工通知"""
    _transfer_notifications.pop(_session_key(open_kfid, customer_id), None)


def get_pending_notifications() -> list:
    """获取所有待处理的转人工通知（同时清理超时通知）"""
    now = time.time()
    result = []
    for key, n in list(_transfer_notifications.items()):
        if n["status"] != "pending":
            continue
        elapsed = now - n["created_at"]
        if elapsed > _TRANSFER_TIMEOUT:
            n["status"] = "timeout"
            # 通知客户当前繁忙，并恢复AI回复
            try:
                from wecom import get_wecom_client, clear_human_transfer
                client = get_wecom_client()
                if client:
                    client.send_customer_text_message(
                        n["open_kfid"], n["customer_id"],
                        "当前客服繁忙，暂时无人接听。已为您切回AI助手，"
                        "如仍需人工服务请回复 #human。",
                    )
                clear_human_transfer(n["open_kfid"], n["customer_id"])
                logger.info(f"转人工通知超时，已恢复AI: customer={n['customer_id']}")
            except Exception as e:
                logger.error(f"转人工通知超时处理失败: {e}")
            continue
        n["elapsed"] = int(elapsed)
        result.append(dict(n))
    return result


# ===================== 页面路由 =====================

@kefu_bp.route("/kefu")
@login_required
def kefu_page():
    """网页客服端主页"""
    return render_template("kefu.html")


# ===================== 会话列表 API =====================

@kefu_bp.route("/api/kefu/sessions")
@jwt_required()
def list_sessions():
    """获取活跃会话列表（按最后消息时间排序）
    返回每个customer_id的最新消息摘要
    """
    # 子查询：每个 customer_id 的最大 id
    subq = (db.session.query(
        KfMessage.customer_id,
        KfMessage.open_kfid,
        func.max(KfMessage.id).label("max_id")
    ).group_by(KfMessage.customer_id, KfMessage.open_kfid).subquery())

    # 关联查询获取最新消息
    latest_msgs = (db.session.query(KfMessage)
                   .join(subq, KfMessage.id == subq.c.max_id)
                   .order_by(desc(KfMessage.created_at))
                   .limit(200)
                   .all())

    # 统计每个会话的未读数（direction=in 且 id > 上次已读）
    sessions = []
    for msg in latest_msgs:
        # 未读数 = 该会话中 direction=in 的消息总数（简化：全算未读，前端根据时间判断）
        unread_count = (db.session.query(func.count(KfMessage.id))
                        .filter(KfMessage.open_kfid == msg.open_kfid,
                                KfMessage.customer_id == msg.customer_id,
                                KfMessage.direction == "in")
                        .scalar() or 0)

        # 查找绑定的Bot
        binding = BotCustomerBinding.query.filter_by(open_kfid=msg.open_kfid).first()
        bot_name = binding.bot.name if binding and binding.bot else "未绑定"

        key = _session_key(msg.open_kfid, msg.customer_id)
        handling = _agent_handling_sessions.get(key)
        notification = _transfer_notifications.get(key)

        # 内容摘要
        summary = msg.content[:50] if msg.content else f"[{msg.msgtype}]"

        sessions.append({
            "open_kfid": msg.open_kfid,
            "customer_id": msg.customer_id,
            "bot_name": bot_name,
            "last_msgtype": msg.msgtype,
            "last_content": summary,
            "last_time": msg.created_at.isoformat() if msg.created_at else None,
            "unread_count": unread_count,
            "is_handling": key in _agent_handling_sessions,
            "handling_agent": handling.get("agent", "") if handling else "",
            "transfer_pending": bool(notification and notification["status"] == "pending"),
            "transfer_reason": notification.get("reason", "") if notification and notification["status"] == "pending" else "",
        })

    return jsonify({"code": 0, "data": {"sessions": sessions, "total": len(sessions)}})


# ===================== 消息历史 API =====================

@kefu_bp.route("/api/kefu/messages")
@jwt_required()
def get_messages():
    """获取指定客户的消息历史
    GET /api/kefu/messages?open_kfid=xxx&customer_id=xxx&limit=50&before_id=0
    """
    open_kfid = request.args.get("open_kfid", "")
    customer_id = request.args.get("customer_id", "")
    limit = min(int(request.args.get("limit", "50")), 200)
    before_id = int(request.args.get("before_id", "0"))

    if not open_kfid or not customer_id:
        return jsonify({"code": 400, "msg": "参数不完整"}), 400

    query = (KfMessage.query
             .filter_by(open_kfid=open_kfid, customer_id=customer_id)
             .order_by(desc(KfMessage.id)))

    if before_id > 0:
        query = query.filter(KfMessage.id < before_id)

    messages = query.limit(limit).all()
    messages.reverse()  # 时间正序展示

    return jsonify({
        "code": 0,
        "data": {
            "messages": [m.to_dict() for m in messages],
            "has_more": len(messages) >= limit,
        }
    })


# ===================== 发送回复 API =====================

@kefu_bp.route("/api/kefu/send", methods=["POST"])
@jwt_required()
def send_reply():
    """客服发送回复消息给客户
    POST /api/kefu/send
    Body: {"open_kfid": "xxx", "customer_id": "xxx", "content": "xxx"}
    """
    agent_email = get_jwt_identity()
    data = request.get_json() or {}
    open_kfid = data.get("open_kfid", "")
    customer_id = data.get("customer_id", "")
    content = (data.get("content", "") or "").strip()

    if not open_kfid or not customer_id or not content:
        return jsonify({"code": 400, "msg": "参数不完整"}), 400

    from wecom import get_wecom_client
    client = get_wecom_client()
    if not client:
        return jsonify({"code": 500, "msg": "企业微信配置不完整"}), 500

    # 与AI回复路径完全一致：不跳过状态检查，由 send_msg API 内部
    # 调用 ensure_ai_service_state 处理（state=1时直接返回True不变更状态）
    success = client.send_customer_text_message(
        open_kfid, customer_id, content
    )

    if not success:
        return jsonify({"code": 500, "msg": "发送失败，请检查会话状态"}), 500

    # 存储到数据库
    msg = KfMessage(
        open_kfid=open_kfid,
        customer_id=customer_id,
        direction="out",
        msgtype="text",
        content=content,
        is_ai_reply=False,
    )
    db.session.add(msg)
    db.session.commit()

    logger.info(f"客服回复: agent={agent_email}, customer={customer_id}, content={content[:50]}")
    return jsonify({"code": 0, "data": msg.to_dict()})


# ===================== 接管/释放 API =====================

@kefu_bp.route("/api/kefu/handle", methods=["POST"])
@jwt_required()
def take_over():
    """客服接管会话（接管后AI不自动回复，微信侧状态保持1不变）"""
    agent_email = get_jwt_identity()
    data = request.get_json() or {}
    open_kfid = data.get("open_kfid", "")
    customer_id = data.get("customer_id", "")

    if not open_kfid or not customer_id:
        return jsonify({"code": 400, "msg": "参数不完整"}), 400

    from wecom import clear_human_transfer

    # 接管只是设置内部标记，让AI不再自动回复，由客服手动回复。
    # 不触碰微信侧会话状态——客服发消息用同一个 send_msg API，
    # 和AI回复完全一致，状态检查由 send_msg API 内部处理。
    # 如果AI能回复成功(state=1)，客服接管后用同一API也能成功。

    # 1. 先设置接管标记（立即阻止AI自动回复，避免竞态：标记未设置时AI抢答）
    set_agent_handling(open_kfid, customer_id, agent_email)

    # 2. 清除旧的转人工标记（_human_transfer_sessions），避免旧机制干扰
    clear_human_transfer(open_kfid, customer_id)

    # 3. 清除转人工通知（如果是从通知进来的，通知已被处理）
    remove_transfer_notification(open_kfid, customer_id)

    logger.info(f"客服接管会话: agent={agent_email}, customer={customer_id}")
    return jsonify({"code": 0, "msg": "已接管会话，AI将不再自动回复"})


@kefu_bp.route("/api/kefu/release", methods=["POST"])
@jwt_required()
def release():
    """释放会话（交回AI自动回复）"""
    data = request.get_json() or {}
    open_kfid = data.get("open_kfid", "")
    customer_id = data.get("customer_id", "")

    if not open_kfid or not customer_id:
        return jsonify({"code": 400, "msg": "参数不完整"}), 400

    clear_agent_handling(open_kfid, customer_id)
    remove_transfer_notification(open_kfid, customer_id)
    logger.info(f"释放会话: customer={customer_id}")
    return jsonify({"code": 0, "msg": "已释放会话，AI将恢复自动回复"})


# ===================== 转人工通知 API =====================

@kefu_bp.route("/api/kefu/notifications")
@jwt_required()
def get_notifications():
    """轮询获取待处理的转人工通知（前端每3秒调用）
    返回 pending 状态的通知列表，同时清理超时通知
    """
    notifications = get_pending_notifications()
    return jsonify({
        "code": 0,
        "data": {"notifications": notifications, "total": len(notifications)},
    })


@kefu_bp.route("/api/kefu/notifications/accept", methods=["POST"])
@jwt_required()
def accept_notification():
    """客服接听转人工通知（自动接管会话）
    POST /api/kefu/notifications/accept
    Body: {"open_kfid": "xxx", "customer_id": "xxx"}
    """
    agent_email = get_jwt_identity()
    data = request.get_json() or {}
    open_kfid = data.get("open_kfid", "")
    customer_id = data.get("customer_id", "")

    if not open_kfid or not customer_id:
        return jsonify({"code": 400, "msg": "参数不完整"}), 400

    key = _session_key(open_kfid, customer_id)
    n = _transfer_notifications.get(key)
    if not n or n["status"] != "pending":
        return jsonify({"code": 409, "msg": "通知已被接听或不存在"}), 409

    # 标记通知为已接听
    n["status"] = "accepted"
    n["assigned_to"] = agent_email
    n["accepted_at"] = time.time()

    # 自动接管会话：设置接管标记 + 清除转人工标记
    set_agent_handling(open_kfid, customer_id, agent_email)
    from wecom import clear_human_transfer
    clear_human_transfer(open_kfid, customer_id)

    logger.info(f"客服接听转人工通知: agent={agent_email}, customer={customer_id}")
    return jsonify({"code": 0, "msg": "已接听", "data": dict(n)})


@kefu_bp.route("/api/kefu/notifications/dismiss", methods=["POST"])
@jwt_required()
def dismiss_notification():
    """客服忽略转人工通知（交回AI自动回复）
    POST /api/kefu/notifications/dismiss
    Body: {"open_kfid": "xxx", "customer_id": "xxx"}
    """
    data = request.get_json() or {}
    open_kfid = data.get("open_kfid", "")
    customer_id = data.get("customer_id", "")

    if not open_kfid or not customer_id:
        return jsonify({"code": 400, "msg": "参数不完整"}), 400

    key = _session_key(open_kfid, customer_id)
    n = _transfer_notifications.get(key)
    if n:
        n["status"] = "dismissed"

    # 清除转人工标记，恢复AI自动回复
    from wecom import clear_human_transfer
    clear_human_transfer(open_kfid, customer_id)

    logger.info(f"客服忽略转人工通知，恢复AI: customer={customer_id}")
    return jsonify({"code": 0, "msg": "已忽略，AI已恢复自动回复"})


# ===================== 媒体代理 API =====================

def _check_media_auth():
    """媒体代理的鉴权：支持 query param token（因为img/audio标签无法设置header）"""
    from flask_jwt_extended import decode_token
    from flask import current_app
    token = request.args.get("token", "")
    if not token:
        return False
    try:
        decode_token(token, allow_expired=False)
        return True
    except Exception:
        return False


@kefu_bp.route("/api/kefu/media/<media_id>")
def proxy_media(media_id: str):
    """代理下载企微媒体文件（图片/语音/视频/文件）
    直接返回二进制数据，前端用 <img src="..."> 或 <audio src="..."> 引用
    通过 query param token 鉴权
    """
    if not _check_media_auth():
        return jsonify({"code": 401, "msg": "未授权"}), 401

    from wecom import get_wecom_client
    client = get_wecom_client()
    if not client:
        return jsonify({"code": 500, "msg": "企业微信配置不完整"}), 500

    file_data, content_type = client.download_media(media_id)
    if not file_data:
        return jsonify({"code": 404, "msg": "媒体文件下载失败或已过期"}), 404

    # 根据content_type设置响应头
    resp = Response(file_data, content_type=content_type or "application/octet-stream")
    resp.headers["Cache-Control"] = "public, max-age=3600"  # 缓存1小时
    return resp


@kefu_bp.route("/api/kefu/emoji/<md5>")
def proxy_emoji(md5: str):
    """代理下载企微自定义表情包"""
    if not _check_media_auth():
        return jsonify({"code": 401, "msg": "未授权"}), 401

    from wecom import get_wecom_client
    client = get_wecom_client()
    if not client:
        return jsonify({"code": 500, "msg": "企业微信配置不完整"}), 500

    file_data = client.download_emoji(md5)
    if not file_data:
        return jsonify({"code": 404, "msg": "表情下载失败"}), 404

    resp = Response(file_data, content_type="image/gif")
    resp.headers["Cache-Control"] = "public, max-age=86400"  # 缓存24小时
    return resp


# ===================== 轮询新消息 API =====================

@kefu_bp.route("/api/kefu/poll")
@jwt_required()
def poll_new_messages():
    """轮询获取新消息（前端定时调用）
    GET /api/kefu/poll?open_kfid=xxx&customer_id=xxx&after_id=0
    返回该会话中 id > after_id 的所有新消息
    """
    open_kfid = request.args.get("open_kfid", "")
    customer_id = request.args.get("customer_id", "")
    after_id = int(request.args.get("after_id", "0"))

    if not open_kfid or not customer_id:
        return jsonify({"code": 400, "msg": "参数不完整"}), 400

    messages = (KfMessage.query
                .filter_by(open_kfid=open_kfid, customer_id=customer_id)
                .filter(KfMessage.id > after_id)
                .order_by(KfMessage.id)
                .all())

    return jsonify({
        "code": 0,
        "data": {
            "messages": [m.to_dict() for m in messages],
            "latest_id": messages[-1].id if messages else after_id,
        }
    })
