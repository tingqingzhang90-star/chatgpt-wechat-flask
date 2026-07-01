"""
管理员蓝图 - 系统配置 + 客服账号管理
"""
import logging
from flask import (Blueprint, request, jsonify, render_template, current_app)
from flask_jwt_extended import jwt_required, get_jwt_identity
from flask_login import login_required
from models import db, BotCustomerBinding, SystemConfig
from config import set_config_cache, clear_config_cache

logger = logging.getLogger(__name__)

admin_bp = Blueprint("admin", __name__, url_prefix="/admin")


# ===================== 系统配置 API =====================

@admin_bp.route("/settings")
@login_required
def settings_page():
    """系统配置页面"""
    configs = SystemConfig.get_all()
    return render_template("admin_settings.html", configs=configs)


@admin_bp.route("/api/admin/config")
@jwt_required()
def get_config():
    """获取所有系统配置"""
    configs = SystemConfig.get_all()
    return jsonify({"code": 0, "data": configs})


@admin_bp.route("/api/admin/config", methods=["POST"])
@jwt_required()
def update_config():
    """更新系统配置（支持批量更新）"""
    data = request.get_json() or {}
    if not data:
        return jsonify({"code": 400, "msg": "参数不能为空"}), 400

    updated_keys = []
    for key, value in data.items():
        if key in SystemConfig.DEFAULT_KEYS:
            SystemConfig.set_value(key, str(value))
            updated_keys.append(key)

    # 清除缓存，强制下次读取从数据库获取最新值
    clear_config_cache()

    logger.info(f"系统配置已更新: {updated_keys}")
    return jsonify({"code": 0, "msg": "配置已更新", "data": {"updated": updated_keys}})


@admin_bp.route("/api/admin/config/<key>", methods=["DELETE"])
@jwt_required()
def reset_config(key: str):
    """重置某个配置项为默认值"""
    default_val = SystemConfig.DEFAULT_KEYS.get(key, ("", ""))[0]
    SystemConfig.set_value(key, default_val)
    set_config_cache(key, default_val)
    return jsonify({"code": 0, "msg": f"配置 {key} 已重置"})


# ===================== 客服账号管理 API =====================

@admin_bp.route("/customers")
@login_required
def customers_page():
    """客服账号管理页面"""
    return render_template("admin_customers.html")


@admin_bp.route("/api/admin/customers")
@jwt_required()
def list_customers():
    """获取已绑定的客服账号列表"""
    bindings = BotCustomerBinding.query.all()
    result = []
    for b in bindings:
        result.append({
            "id": b.id,
            "bot_id": b.bot_id,
            "open_kfid": b.open_kfid,
            "bot_name": b.bot.name if b.bot else "",
            "created_at": b.created_at.isoformat() if b.created_at else None,
        })
    return jsonify({"code": 0, "data": {"list": result, "total": len(result)}})


@admin_bp.route("/api/admin/customers/fetch", methods=["POST"])
@jwt_required()
def fetch_wecom_customers():
    """从企业微信 API 拉取客服账号列表"""
    try:
        from wecom import get_wecom_client
        client = get_wecom_client()
        if not client:
            return jsonify({"code": 500, "msg": "请先完成企业微信配置"}), 500

        customers = client.get_customer_list()
        return jsonify({"code": 0, "data": {"list": customers, "total": len(customers)}})
    except Exception as e:
        logger.error(f"获取客服列表失败: {e}")
        return jsonify({"code": 500, "msg": str(e)}), 500


@admin_bp.route("/api/admin/customers/<open_kfid>/messages/pull", methods=["POST"])
@jwt_required()
def pull_customer_messages(open_kfid: str):
    """手动拉取指定客服的未读消息"""
    try:
        from wecom import get_wecom_client
        client = get_wecom_client()
        if not client:
            return jsonify({"code": 500, "msg": "请先完成企业微信配置"}), 500

        messages = client.sync_customer_messages(open_kfid)
        return jsonify({"code": 0, "data": {"messages": messages, "count": len(messages)}})
    except Exception as e:
        logger.error(f"拉取消息失败: {e}")
        return jsonify({"code": 500, "msg": str(e)}), 500


# ===================== 客服消息回调 API =====================

@admin_bp.route("/api/admin/customers/<open_kfid>/reply", methods=["POST"])
@jwt_required()
def reply_customer_message(open_kfid: str):
    """手动回复客服消息"""
    data = request.get_json() or {}
    customer_id = data.get("customer_id", "")
    content = data.get("content", "")

    if not customer_id or not content:
        return jsonify({"code": 400, "msg": "参数不完整"}), 400

    try:
        from wecom import get_wecom_client
        client = get_wecom_client()
        if not client:
            return jsonify({"code": 500, "msg": "请先完成企业微信配置"}), 500

        success = client.send_customer_text_message(open_kfid, customer_id, content)
        if success:
            return jsonify({"code": 0, "msg": "发送成功"})
        return jsonify({"code": 500, "msg": "发送失败"}), 500
    except Exception as e:
        logger.error(f"发送客服消息失败: {e}")
        return jsonify({"code": 500, "msg": str(e)}), 500
