"""
配置管理 - 支持三层优先级：环境变量 > 数据库 > 默认值
可在 Web 后台实时修改并立即生效
"""
import os
from dotenv import load_dotenv

load_dotenv()

# ── 全局配置缓存 ──
_config_cache: dict = {}


def _get_db_config(key: str, default: str = "") -> str:
    """直接从数据库读取配置（绕过环境变量，避免 .env 占位值污染）"""
    try:
        from models import SystemConfig
        return SystemConfig.get_db_value(key, default)
    except Exception:
        return ""


def get_config(key: str, default: str = "") -> str:
    """
    获取配置值，优先级：环境变量 > 数据库 > 默认值
    环境变量仅在显式设置了非空值时才覆盖数据库
    """
    # 1. 环境变量（最高优先级，仅当显式设置且非空时生效）
    env_key = key.upper()
    env_val = os.getenv(env_key)
    if env_val:
        return env_val

    # 2. 数据库（已绕过 env，直接读DB）
    db_val = _get_db_config(key)
    if db_val:
        return db_val

    return default


def set_config_cache(key: str, value: str):
    """运行时更新配置缓存"""
    _config_cache[key] = value


def clear_config_cache():
    """清除配置缓存（强制重新从数据库读取）"""
    _config_cache.clear()


class _Config:
    # ── Flask 基础 ──
    SECRET_KEY = os.getenv("SECRET_KEY", "chatgpt-wechat-flask-secret-key-change-me")
    BASE_DIR = os.path.abspath(os.path.dirname(__file__))

    # ── 数据库 ──
    SQLALCHEMY_DATABASE_URI = os.getenv(
        "DATABASE_URL",
        f"sqlite:///{os.path.join(BASE_DIR, 'data', 'app.db')}"
    )
    SQLALCHEMY_TRACK_MODIFICATIONS = False

    # ── JWT ──
    JWT_SECRET_KEY = os.getenv("JWT_SECRET_KEY", "jwt-secret-change-me")
    JWT_ACCESS_TOKEN_EXPIRES = int(os.getenv("JWT_EXPIRE", "2592000"))

    # ── 日志 ──
    LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO")

    # ── 以下配置支持从数据库动态加载 ──
    # 通过 property 实现延迟求值，确保在 app context 内访问时才读取数据库

    @staticmethod
    def _cfg(key: str, default: str = "") -> str:
        return get_config(key, default)

    @property
    def WECOM_CORP_ID(self) -> str:
        return self._cfg("wecom_corp_id")

    @property
    def WECOM_TOKEN(self) -> str:
        return self._cfg("wecom_token")

    @property
    def WECOM_ENCODING_AES_KEY(self) -> str:
        return self._cfg("wecom_encoding_aes_key")

    @property
    def WECOM_AGENT_ID(self) -> int:
        return int(self._cfg("wecom_agent_id", "0"))

    @property
    def WECOM_AGENT_SECRET(self) -> str:
        return self._cfg("wecom_agent_secret")

    @property
    def WECOM_CALLBACK_PORT(self) -> int:
        return int(self._cfg("wecom_callback_port", "8887"))

    @property
    def AI_PROVIDER(self) -> str:
        return self._cfg("ai_provider", "openai")

    @property
    def OPENAI_API_KEY(self) -> str:
        return self._cfg("openai_api_key")

    @property
    def OPENAI_BASE_URL(self) -> str:
        return self._cfg("openai_base_url", "https://api.openai.com/v1")

    @property
    def OPENAI_MODEL(self) -> str:
        return self._cfg("openai_model", "gpt-3.5-turbo")

    @property
    def OPENAI_MAX_TOKEN(self) -> int:
        return int(self._cfg("openai_max_token", "2000"))

    @property
    def OPENAI_TEMPERATURE(self) -> float:
        return float(self._cfg("openai_temperature", "0.8"))

    @property
    def DEEPSEEK_API_KEY(self) -> str:
        return self._cfg("deepseek_api_key")

    @property
    def DEEPSEEK_BASE_URL(self) -> str:
        return self._cfg("deepseek_base_url", "https://api.deepseek.com/v1")

    @property
    def DEEPSEEK_MODEL(self) -> str:
        return self._cfg("deepseek_model", "deepseek-chat")

    @property
    def QWEN_API_KEY(self) -> str:
        return self._cfg("qwen_api_key")

    @property
    def QWEN_BASE_URL(self) -> str:
        return self._cfg("qwen_base_url",
                         "https://dashscope.aliyuncs.com/compatible-mode/v1")

    @property
    def QWEN_MODEL(self) -> str:
        return self._cfg("qwen_model", "qwen-plus")

    @property
    def DEFAULT_SYSTEM_PROMPT(self) -> str:
        return self._cfg("default_system_prompt",
                         "你是一个友好的AI助手，请用简洁、清晰的语言回答用户的问题。")

    @property
    def HTTP_PROXY(self) -> str:
        return self._cfg("http_proxy")

    @property
    def HTTPS_PROXY(self) -> str:
        return self._cfg("https_proxy")

    @property
    def SESSION_IDLE_TIMEOUT_MINUTES(self) -> int:
        """转人工会话空闲超时时间（分钟），超时后自动结束会话"""
        return int(self._cfg("session_idle_timeout_minutes", "30"))

    @property
    def SESSION_TIMEOUT_CHECK_SECONDS(self) -> int:
        """超时会话检查间隔（秒）"""
        return int(self._cfg("session_timeout_check_seconds", "60"))


# 导出单例实例，外部通过 Config.xxx 访问（作为实例，@property 能正确工作）
Config = _Config()
