"""
认证模块 - 对应原项目的 userloginlogic / userregisterlogic
"""
from flask import Blueprint, request, jsonify, render_template, redirect, url_for
from flask_jwt_extended import create_access_token, jwt_required, get_jwt_identity
from flask_login import login_user, logout_user, login_required, current_user
from models import User
from extensions import db

auth_bp = Blueprint("auth", __name__)


@auth_bp.route("/login", methods=["GET", "POST"])
def login():
    """登录页面"""
    if request.method == "GET":
        return render_template("login.html")

    data = request.get_json() or {}
    email = data.get("email", "").strip()
    password = data.get("password", "")

    if not email or not password:
        return jsonify({"code": 400, "msg": "邮箱和密码不能为空"}), 400

    user = User.query.filter_by(email=email).first()
    if not user or not user.check_password(password):
        return jsonify({"code": 401, "msg": "邮箱或密码错误"}), 401

    # 生成 JWT
    access_token = create_access_token(identity=str(user.id))
    login_user(user, remember=data.get("remember", False))

    return jsonify({
        "code": 0,
        "msg": "登录成功",
        "data": {
            "access_token": access_token,
            "user": {"id": user.id, "email": user.email, "is_admin": user.is_admin},
        }
    })


@auth_bp.route("/register", methods=["GET", "POST"])
def register():
    """注册页面"""
    if request.method == "GET":
        return render_template("register.html")

    data = request.get_json() or {}
    email = data.get("email", "").strip()
    password = data.get("password", "")

    if not email or not password:
        return jsonify({"code": 400, "msg": "邮箱和密码不能为空"}), 400
    if len(password) < 6:
        return jsonify({"code": 400, "msg": "密码至少6位"}), 400

    if User.query.filter_by(email=email).first():
        return jsonify({"code": 409, "msg": "邮箱已被注册"}), 409

    user = User(email=email)
    user.set_password(password)

    # 第一个用户设为管理员（对应原项目逻辑）
    if User.query.count() == 0:
        user.is_admin = True

    db.session.add(user)
    db.session.commit()

    return jsonify({
        "code": 0,
        "msg": "注册成功",
        "data": {"id": user.id, "email": user.email}
    })


@auth_bp.route("/logout")
@login_required
def logout():
    logout_user()
    return redirect(url_for("auth.login"))


@auth_bp.route("/api/user/detail")
@jwt_required()
def user_detail():
    """获取当前用户信息"""
    user_id = get_jwt_identity()
    user = User.query.get(int(user_id))
    if not user:
        return jsonify({"code": 404, "msg": "用户不存在"}), 404
    return jsonify({
        "code": 0,
        "data": {
            "id": user.id,
            "email": user.email,
            "is_admin": user.is_admin,
            "created_at": user.created_at.isoformat() if user.created_at else None,
        }
    })
