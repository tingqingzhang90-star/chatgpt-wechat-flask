import uuid
from datetime import datetime, timezone
from extensions import db
from flask_login import UserMixin
from werkzeug.security import generate_password_hash, check_password_hash


class User(db.Model, UserMixin):
    __tablename__ = "user"

    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    email = db.Column(db.String(120), unique=True, nullable=False, index=True)
    password_hash = db.Column(db.String(256), nullable=False)
    is_admin = db.Column(db.Boolean, default=False)
    created_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc))

    bots = db.relationship("Bot", back_populates="owner", lazy="dynamic")

    def set_password(self, password: str):
        """bcrypt 加密密码"""
        self.password_hash = generate_password_hash(password)

    def check_password(self, password: str) -> bool:
        return check_password_hash(self.password_hash, password)

    def __repr__(self):
        return f"<User {self.email}>"


class Bot(db.Model):
    """机器人 - 对应原项目的 bots 表"""
    __tablename__ = "bot"

    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False, index=True)
    name = db.Column(db.String(100), nullable=False)
    avatar = db.Column(db.String(500), default="")
    description = db.Column(db.Text, default="")
    model_type = db.Column(db.String(50), default="openai")  # openai / deepseek
    model_name = db.Column(db.String(100), default="gpt-3.5-turbo")
    temperature = db.Column(db.Float, default=0.8)
    system_prompt = db.Column(db.Text, default="")
    welcome_msg = db.Column(db.Text, default="")
    is_public = db.Column(db.Boolean, default=False)  # 是否在发现页展示
    created_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc))
    updated_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc),
                           onupdate=lambda: datetime.now(timezone.utc))

    owner = db.relationship("User", back_populates="bots")
    customer_bindings = db.relationship("BotCustomerBinding", back_populates="bot",
                                        lazy="dynamic", cascade="all, delete-orphan")
    chat_history = db.relationship("ChatHistory", back_populates="bot",
                                   lazy="dynamic", cascade="all, delete-orphan")

    def to_dict(self):
        return {
            "id": self.id,
            "name": self.name,
            "avatar": self.avatar,
            "description": self.description,
            "model_type": self.model_type,
            "model_name": self.model_name,
            "temperature": self.temperature,
            "system_prompt": self.system_prompt,
            "welcome_msg": self.welcome_msg,
            "is_public": self.is_public,
            "created_at": self.created_at.isoformat() if self.created_at else None,
            "bindings": [b.to_dict() for b in self.customer_bindings.all()],
        }

    def __repr__(self):
        return f"<Bot {self.name}>"


class BotCustomerBinding(db.Model):
    """机器人与客服账号绑定 - 对应原项目的 bots_with_custom 表"""
    __tablename__ = "bot_customer_binding"

    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    bot_id = db.Column(db.Integer, db.ForeignKey("bot.id"), nullable=False, index=True)
    open_kfid = db.Column(db.String(200), nullable=False, index=True)
    created_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc))

    bot = db.relationship("Bot", back_populates="customer_bindings")

    def to_dict(self):
        return {"id": self.id, "bot_id": self.bot_id, "open_kfid": self.open_kfid}

    def __repr__(self):
        return f"<Binding bot={self.bot_id} kf={self.open_kfid}>"


class ChatHistory(db.Model):
    """聊天记录 - 对应原项目的 chat 表"""
    __tablename__ = "chat_history"

    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    bot_id = db.Column(db.Integer, db.ForeignKey("bot.id"), nullable=True, index=True)
    user_identity = db.Column(db.String(200), nullable=False, index=True)  # 微信用户名或Web用户ID
    message_id = db.Column(db.String(100), default="")  # 企业微信消息ID，用于去重
    role = db.Column(db.String(20), nullable=False)  # user / assistant / system
    content = db.Column(db.Text, nullable=False)
    model_name = db.Column(db.String(100), default="")
    token_used = db.Column(db.Integer, default=0)
    created_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc))

    bot = db.relationship("Bot", back_populates="chat_history")

    def to_dict(self):
        return {
            "id": self.id,
            "bot_id": self.bot_id,
            "user_identity": self.user_identity,
            "role": self.role,
            "content": self.content,
            "model_name": self.model_name,
            "created_at": self.created_at.isoformat() if self.created_at else None,
        }

    def __repr__(self):
        return f"<Chat {self.role} by {self.user_identity}>"


class UserSession(db.Model):
    """用户会话上下文 - 对应原项目的 Redis 会话管理"""
    __tablename__ = "user_session"

    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    session_key = db.Column(db.String(100), unique=True, nullable=False, index=True,
                            default=lambda: str(uuid.uuid4()))
    user_identity = db.Column(db.String(200), nullable=False, index=True)
    bot_id = db.Column(db.Integer, db.ForeignKey("bot.id"), nullable=True)
    is_active = db.Column(db.Boolean, default=True)  # 当前活跃会话
    created_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc))
    last_used_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc))

    messages = db.relationship("SessionMessage", back_populates="session",
                               lazy="dynamic", cascade="all, delete-orphan",
                               order_by="SessionMessage.created_at")

    def __repr__(self):
        return f"<Session {self.session_key[:8]}...>"


class SessionMessage(db.Model):
    """会话消息 - 存储在数据库中的上下文消息"""
    __tablename__ = "session_message"

    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    session_id = db.Column(db.Integer, db.ForeignKey("user_session.id"),
                           nullable=False, index=True)
    role = db.Column(db.String(20), nullable=False)
    content = db.Column(db.Text, nullable=False)
    created_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc))

    session = db.relationship("UserSession", back_populates="messages")

    def to_dict(self):
        return {"role": self.role, "content": self.content}

    def __repr__(self):
        return f"<Msg {self.role}>"


class PromptTemplate(db.Model):
    """预定义 Prompt 模板"""
    __tablename__ = "prompt_template"

    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    category = db.Column(db.String(100), default="通用")
    title = db.Column(db.String(200), nullable=False)
    content = db.Column(db.Text, nullable=False)
    created_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc))

    def to_dict(self):
        return {
            "id": self.id,
            "category": self.category,
            "title": self.title,
            "content": self.content,
        }


class SystemConfig(db.Model):
    """系统配置键值存储 - 支持运行时动态修改企业微信等配置"""
    __tablename__ = "system_config"

    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    key = db.Column(db.String(100), unique=True, nullable=False, index=True)
    value = db.Column(db.Text, default="")
    description = db.Column(db.String(500), default="")
    updated_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc),
                           onupdate=lambda: datetime.now(timezone.utc))

    # 默认配置项
    DEFAULT_KEYS = {
        "wecom_corp_id":        ("", "企业微信 CorpID"),
        "wecom_token":          ("", "回调验证 Token"),
        "wecom_encoding_aes_key": ("", "消息加解密 AES Key（43位）"),
        "wecom_agent_id":       ("", "应用 AgentID"),
        "wecom_agent_secret":   ("", "应用 Secret"),
        "wecom_callback_port":  ("8887", "Flask 服务监听端口（非回调URL端口）"),
        "ai_provider":          ("openai", "AI 提供商 (openai/deepseek/qwen)"),
        "openai_api_key":       ("", "OpenAI API Key"),
        "openai_base_url":      ("https://api.openai.com/v1", "OpenAI API 地址"),
        "openai_model":         ("gpt-3.5-turbo", "OpenAI 模型名"),
        "openai_max_token":     ("2000", "最大 Token 数"),
        "openai_temperature":   ("0.8", "Temperature"),
        "deepseek_api_key":     ("", "DeepSeek API Key"),
        "deepseek_base_url":    ("https://api.deepseek.com/v1", "DeepSeek API 地址"),
        "deepseek_model":       ("deepseek-chat", "DeepSeek 模型名"),
        "qwen_api_key":         ("", "Qwen API Key (阿里云 DashScope)"),
        "qwen_base_url":        ("https://dashscope.aliyuncs.com/compatible-mode/v1", "Qwen API 地址"),
        "qwen_model":           ("qwen-plus", "Qwen 模型名"),
        "http_proxy":           ("", "HTTP 代理地址"),
        "https_proxy":          ("", "HTTPS 代理地址"),
    }

    @classmethod
    def get_value(cls, key: str, default: str = "") -> str:
        """获取配置值（env > db > default），给业务代码使用"""
        env_key = key.upper()
        env_val = __import__("os").getenv(env_key)
        if env_val:
            return env_val
        return cls.get_db_value(key, default)

    @classmethod
    def get_db_value(cls, key: str, default: str = "") -> str:
        """直接从数据库读取（绕过环境变量），给管理后台使用"""
        entry = cls.query.filter_by(key=key).first()
        if entry:
            return entry.value
        return cls.DEFAULT_KEYS.get(key, ("", ""))[0] or default

    @classmethod
    def set_value(cls, key: str, value: str, description: str = ""):
        """设置配置值"""
        entry = cls.query.filter_by(key=key).first()
        if entry:
            entry.value = value
            if description:
                entry.description = description
            entry.updated_at = datetime.now(timezone.utc)
        else:
            entry = cls(key=key, value=value,
                       description=description or cls.DEFAULT_KEYS.get(key, ("", ""))[1])
            db.session.add(entry)
        db.session.commit()

    @classmethod
    def get_all(cls) -> dict:
        """获取所有配置（直接从数据库读取，不受 .env 占位值干扰）"""
        result = {}
        for key, (default_val, desc) in cls.DEFAULT_KEYS.items():
            result[key] = {
                "key": key,
                "value": cls.get_db_value(key, default_val),
                "description": desc,
            }
        return result

    def to_dict(self):
        return {"key": self.key, "value": self.value, "description": self.description}
