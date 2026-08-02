import uuid
from datetime import datetime, timezone, timedelta
from extensions import db
from flask_login import UserMixin
from werkzeug.security import generate_password_hash, check_password_hash


# ── 时区辅助 ──
# 系统中所有时间字段统一以 UTC 写入数据库，序列化给前端时一律转成北京时间 (UTC+8)
# 原因：SQLite/MySQL 的 DateTime 列不携带 tzinfo，naive datetime 被前端 JS 当作本地时间解析会偏差 8 小时
BJ_TZ = timezone(timedelta(hours=8))
TZ_BEIJING_LABEL = "+08:00"


def to_bj_iso(dt):
    """把任意 datetime 转成带 '+08:00' 后缀的 ISO 字符串，供前端 JS 正确解析。

    - dt 为 None      -> None
    - dt 有 tzinfo    -> 转到北京时间后格式化（带 +08:00）
    - dt 是 naive     -> 当作 UTC 补救（兼容 SQLite 存出来没 tzinfo 的场景），再转北京时间
    """
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(BJ_TZ).isoformat()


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
    # ── 转人工配置 ──
    enable_human_transfer = db.Column(db.Boolean, default=False)  # 是否启用转人工
    human_transfer_keywords = db.Column(db.Text, default="转人工,人工客服,找人工,转客服")  # 触发关键词(逗号分隔)
    human_servicer_userid = db.Column(db.String(200), default="")  # 接待人员userid(逗号分隔，空则进待接入池)
    # ── 知识库配置 ──
    enable_knowledge_base = db.Column(db.Boolean, default=False)  # 是否启用知识库检索
    knowledge_top_k = db.Column(db.Integer, default=3)  # 检索返回条数
    # ── 意图识别配置 ──
    intent_rules_text = db.Column(db.Text, default="")  # 自定义意图规则，格式：意图名:关键词1,关键词2
    enable_ai_intent = db.Column(db.Boolean, default=False)  # 启用 AI 辅助意图识别（kb_query/chitchat/out_of_scope 细化）
    created_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc))
    updated_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc),
                           onupdate=lambda: datetime.now(timezone.utc))

    owner = db.relationship("User", back_populates="bots")
    customer_bindings = db.relationship("BotCustomerBinding", back_populates="bot",
                                        lazy="dynamic", cascade="all, delete-orphan")
    chat_history = db.relationship("ChatHistory", back_populates="bot",
                                   lazy="dynamic", cascade="all, delete-orphan")
    knowledge_entries = db.relationship("KnowledgeBase", back_populates="bot",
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
            "enable_human_transfer": self.enable_human_transfer,
            "human_transfer_keywords": self.human_transfer_keywords,
            "human_servicer_userid": self.human_servicer_userid,
            "enable_knowledge_base": self.enable_knowledge_base,
            "knowledge_top_k": self.knowledge_top_k,
            "intent_rules_text": self.intent_rules_text,
            "enable_ai_intent": getattr(self, "enable_ai_intent", False),
            "created_at": to_bj_iso(self.created_at),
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
            "created_at": to_bj_iso(self.created_at),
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


class KnowledgeBase(db.Model):
    """知识库条目 - 每个Bot可配置多条QA，用于检索增强生成(RAG)
    简化版：关键词匹配 + 可选AI语义检索
    """
    __tablename__ = "knowledge_base"

    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    bot_id = db.Column(db.Integer, db.ForeignKey("bot.id"), nullable=False, index=True)
    title = db.Column(db.String(500), default="")  # 标题/问题
    question = db.Column(db.Text, nullable=False)  # 问题文本(用于匹配)
    answer = db.Column(db.Text, nullable=False)    # 答案文本(注入到回复)
    keywords = db.Column(db.Text, default="")      # 关键词(逗号分隔，辅助匹配)
    is_active = db.Column(db.Boolean, default=True)
    created_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc))
    updated_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc),
                           onupdate=lambda: datetime.now(timezone.utc))

    bot = db.relationship("Bot", back_populates="knowledge_entries")

    def to_dict(self):
        return {
            "id": self.id,
            "bot_id": self.bot_id,
            "title": self.title,
            "question": self.question,
            "answer": self.answer,
            "keywords": self.keywords,
            "is_active": self.is_active,
            "created_at": to_bj_iso(self.created_at),
        }

    def __repr__(self):
        return f"<KB #{self.id} bot={self.bot_id}>"


class KfMessage(db.Model):
    """客服对话消息 - 存储企业微信客服与客户的聊天记录
    用于网页客服端展示和回复
    """
    __tablename__ = "kf_message"

    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    open_kfid = db.Column(db.String(200), nullable=False, index=True)  # 客服账号ID
    customer_id = db.Column(db.String(200), nullable=False, index=True)  # 外部联系人ID
    msgid = db.Column(db.String(100), default="", index=True)  # 企微消息ID，用于去重
    direction = db.Column(db.String(10), nullable=False)  # "in"(客户发来) / "out"(回复客户)
    msgtype = db.Column(db.String(20), default="text")  # text/image/voice/video/file/emoji/link/location
    content = db.Column(db.Text, default="")  # 文本内容或描述
    media_id = db.Column(db.String(200), default="")  # 媒体文件ID(图片/语音/视频/文件)
    extra_json = db.Column(db.Text, default="")  # 额外信息JSON(如位置坐标、链接信息等)
    is_ai_reply = db.Column(db.Boolean, default=False)  # 是否AI自动回复
    created_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc), index=True)

    def to_dict(self):
        import json
        extra = {}
        if self.extra_json:
            try:
                extra = json.loads(self.extra_json)
            except Exception:
                extra = {}
        return {
            "id": self.id,
            "open_kfid": self.open_kfid,
            "customer_id": self.customer_id,
            "msgid": self.msgid,
            "direction": self.direction,
            "msgtype": self.msgtype,
            "content": self.content,
            "media_id": self.media_id,
            "extra": extra,
            "is_ai_reply": self.is_ai_reply,
            "created_at": to_bj_iso(self.created_at),
        }

    def __repr__(self):
        return f"<KfMsg {self.direction} {self.msgtype} customer={self.customer_id[:20]}>"
