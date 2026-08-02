"""
主应用入口 - ChatGPT-WeChat Flask 版本
对应原项目的 service/chat/api/chat.go
"""
import logging
import sys
from flask import Flask, jsonify
from config import Config
from extensions import db, jwt, login_manager, cors
from models import User

logging.basicConfig(
    level=getattr(logging, Config.LOG_LEVEL),
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    handlers=[logging.StreamHandler(sys.stdout)]
)
logger = logging.getLogger(__name__)


def create_app():
    app = Flask(__name__)
    app.config.from_object(Config)

    # 初始化扩展
    db.init_app(app)
    jwt.init_app(app)
    login_manager.init_app(app)
    cors.init_app(app)
    login_manager.login_view = "auth.login"

    @login_manager.user_loader
    def load_user(user_id):
        return User.query.get(int(user_id))

    # 注册蓝图
    from blueprints.auth_bp import auth_bp
    from blueprints.bot_bp import bot_bp
    from blueprints.admin_bp import admin_bp
    from blueprints.kefu_bp import kefu_bp
    from wecom import wecom_bp

    app.register_blueprint(auth_bp, url_prefix="/auth")
    app.register_blueprint(bot_bp)
    app.register_blueprint(wecom_bp)
    app.register_blueprint(admin_bp)
    app.register_blueprint(kefu_bp)

    # 创建数据库表 + 初始化模板
    with app.app_context():
        db.create_all()
        _migrate_schema()
        _init_prompt_templates()

    # ── Jinja2 过滤器：统一渲染北京时间 ──
    from datetime import timezone, timedelta
    _BJ_TZ = timezone(timedelta(hours=8))

    @app.template_filter("bjtime")
    def _bjtime_filter(dt, fmt="%m-%d %H:%M"):
        """把 datetime 强制转成北京时间 (UTC+8) 再格式化。
        处理 ORM 读出 naive datetime（SQLite 不带 tzinfo，但写入时是 UTC）的场景。
        """
        if dt is None:
            return ""
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(_BJ_TZ).strftime(fmt)

    # 启动超时会话检查后台线程
    from wecom import start_session_timeout_checker
    start_session_timeout_checker(app)

    return app


def _migrate_schema():
    """简单的数据库迁移：检查并添加缺失的列（SQLite 不支持 ALTER TABLE IF NOT EXISTS）"""
    from sqlalchemy import inspect, text
    inspector = inspect(db.engine)

    # Bot 表新增字段
    bot_columns = {c["name"] for c in inspector.get_columns("bot")}
    new_bot_cols = {
        "enable_human_transfer": "BOOLEAN DEFAULT 0",
        "human_transfer_keywords": "TEXT DEFAULT ''",
        "human_servicer_userid": "VARCHAR(200) DEFAULT ''",
        "enable_knowledge_base": "BOOLEAN DEFAULT 0",
        "knowledge_top_k": "INTEGER DEFAULT 3",
        "intent_rules_text": "TEXT DEFAULT ''",
        "enable_ai_intent": "BOOLEAN DEFAULT 0",
    }
    for col, col_def in new_bot_cols.items():
        if col not in bot_columns:
            try:
                db.session.execute(text(f"ALTER TABLE bot ADD COLUMN {col} {col_def}"))
                logger.info(f"已添加列: bot.{col}")
            except Exception as e:
                logger.warning(f"添加列 bot.{col} 失败: {e}")
    db.session.commit()


def _init_prompt_templates():
    """初始化预定义 Prompt 模板"""
    from models import PromptTemplate
    if PromptTemplate.query.first():
        return

    templates = [
        PromptTemplate(category="通用", title="通用AI助手",
                       content="你是一个有帮助的AI助手，请用简洁清晰的语言回答用户的问题。"),
        PromptTemplate(category="编程", title="编程助手",
                       content="你是一个经验丰富的软件工程师。请提供清晰、可运行的代码示例，并解释关键设计决策。"),
        PromptTemplate(category="客服", title="客服代表",
                       content="你是一名专业的客服代表。请礼貌、耐心地回答用户问题，遇到无法解决的问题时提供替代方案。"),
        PromptTemplate(category="翻译", title="多语言翻译",
                       content="你是一个专业的翻译。请将用户的输入翻译为对应的目标语言，保持原意的同时使表达自然流畅。"),
        PromptTemplate(category="写作", title="文案写作",
                       content="你是一名专业的文案写手。请根据用户需求创作高质量的文字内容，注意风格、语气和目标受众。"),
        PromptTemplate(category="教育", title="学习导师",
                       content="你是一位耐心的教育导师。请用通俗易懂的方式解释复杂概念，鼓励用户思考而不是直接给出答案。"),
    ]
    db.session.add_all(templates)
    db.session.commit()
    logger.info("已初始化 Prompt 模板")


app = create_app()


@app.errorhandler(404)
def not_found(e):
    return jsonify({"code": 404, "msg": "页面不存在"}), 404


@app.errorhandler(500)
def internal_error(e):
    logger.error(f"Internal error: {e}")
    return jsonify({"code": 500, "msg": "服务器内部错误"}), 500


if __name__ == "__main__":
    port = Config.WECOM_CALLBACK_PORT
    logger.info(f"启动服务: http://0.0.0.0:{port}")
    app.run(host="0.0.0.0", port=port, debug=True, threaded=True)
