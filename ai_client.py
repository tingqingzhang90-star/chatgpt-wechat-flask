"""
AI 客户端模块 - 封装 OpenAI / DeepSeek 调用
对应原项目的 chat/common/openai/ 和 chat/common/deepseek/
"""
import json
import logging
from typing import Generator, Optional
from openai import OpenAI
from config import Config

logger = logging.getLogger(__name__)


class AIClient:
    """统一的 AI 模型客户端"""

    def __init__(self, provider: str = None, model: str = None,
                 temperature: float = None):
        self.provider = provider or Config.AI_PROVIDER
        self.temperature = temperature if temperature is not None else Config.OPENAI_TEMPERATURE

        if self.provider == "deepseek":
            self.model = model or Config.DEEPSEEK_MODEL
            self.api_key = Config.DEEPSEEK_API_KEY
            self.base_url = Config.DEEPSEEK_BASE_URL
        elif self.provider == "qwen":
            self.model = model or Config.QWEN_MODEL
            self.api_key = Config.QWEN_API_KEY
            self.base_url = Config.QWEN_BASE_URL
        else:
            self.model = model or Config.OPENAI_MODEL
            self.api_key = Config.OPENAI_API_KEY
            self.base_url = Config.OPENAI_BASE_URL

        if not self.api_key:
            raise ValueError(
                f"AI API Key 未配置 (provider={self.provider})，"
                f"请在 Web 后台「系统设置」页面配置对应的 API Key"
            )

        # 创建 OpenAI 兼容客户端，设置 60 秒超时
        import httpx
        kwargs = {
            "api_key": self.api_key,
            "base_url": self.base_url,
            "timeout": httpx.Timeout(60.0, connect=10.0),
            "max_retries": 1,  # 客服消息场景只重试一次
        }
        if Config.HTTP_PROXY:
            kwargs["http_client"] = httpx.Client(proxy=Config.HTTP_PROXY, timeout=60.0)

        self.client = OpenAI(**kwargs)

    def chat(self, messages: list, max_tokens: int = None,
             stream_callback=None) -> str:
        """非流式聊天（带 provider 自动回退）"""
        try:
            response = self.client.chat.completions.create(
                model=self.model,
                messages=messages,
                max_tokens=max_tokens or Config.OPENAI_MAX_TOKEN,
                temperature=self.temperature,
                stream=False,
            )
            return response.choices[0].message.content or ""
        except Exception as e:
            err_msg = str(e)
            logger.error(f"AI chat error: {err_msg}")
            # openai 超时/失败 → 自动回退到 qwen（如果配置了）
            if self.provider == "openai" and Config.QWEN_API_KEY:
                logger.warning(
                    f"openai 调用失败 ({err_msg[:80]})，自动回退到 qwen"
                )
                try:
                    fallback = OpenAI(
                        api_key=Config.QWEN_API_KEY,
                        base_url=Config.QWEN_BASE_URL,
                        timeout=httpx.Timeout(60.0, connect=10.0),
                        max_retries=0,
                    )
                    response = fallback.chat.completions.create(
                        model=Config.QWEN_MODEL,
                        messages=messages,
                        max_tokens=max_tokens or Config.OPENAI_MAX_TOKEN,
                        temperature=self.temperature,
                        stream=False,
                    )
                    return response.choices[0].message.content or ""
                except Exception as e2:
                    logger.error(f"qwen 回退也失败: {e2}")
            return f"[AI服务暂时不可用: {err_msg}]"

    def chat_stream(self, messages: list, max_tokens: int = None
                    ) -> Generator[str, None, None]:
        """流式聊天，返回 generator"""
        try:
            stream = self.client.chat.completions.create(
                model=self.model,
                messages=messages,
                max_tokens=max_tokens or Config.OPENAI_MAX_TOKEN,
                temperature=self.temperature,
                stream=True,
            )
            for chunk in stream:
                if chunk.choices[0].delta.content:
                    yield chunk.choices[0].delta.content
        except Exception as e:
            logger.error(f"AI stream error: {e}")
            yield f"[AI服务暂时不可用: {str(e)}]"


class SessionContext:
    """会话上下文管理 - 对应原项目 UserContext"""

    def __init__(self, user_identity: str, system_prompt: str = ""):
        self.user_identity = user_identity
        self.system_prompt = system_prompt or Config.DEFAULT_SYSTEM_PROMPT
        self.messages: list = []  # [{"role": "system/user/assistant", "content": "..."}]
        self.is_active = True

    def add_message(self, role: str, content: str):
        self.messages.append({"role": role, "content": content})

    def get_messages(self) -> list:
        """获取完整消息列表（含 system prompt）"""
        full = [{"role": "system", "content": self.system_prompt}]
        full.extend(self.messages)
        return full

    def clear(self):
        """清除上下文"""
        self.messages.clear()

    def trim_to_token_limit(self, max_messages: int = 20):
        """裁剪到最近的 N 条消息"""
        if len(self.messages) > max_messages * 2:
            self.messages = self.messages[-(max_messages * 2):]


# 全局内存会话存储（MVP 简化版，生产环境应使用 Redis）
_sessions: dict = {}  # key: user_identity -> SessionContext


def get_session(user_identity: str, system_prompt: str = "",
                force_new: bool = False) -> SessionContext:
    """获取或创建用户会话

    :param force_new: True=强制创建新 session（新 system_prompt 生效），
                       用于 KB 命中场景，避免旧 prompt 被复用
    """
    key = f"session:{user_identity}"
    if force_new:
        session = SessionContext(user_identity, system_prompt)
        _sessions[key] = session
        return session
    session = _sessions.get(key)
    if session is None or not session.is_active:
        session = SessionContext(user_identity, system_prompt)
        _sessions[key] = session
    return session


def clear_session(user_identity: str):
    """清除用户会话，支持前缀通配（以 : 结尾时清除所有匹配前缀的会话）"""
    if user_identity.endswith(":"):
        keys_to_delete = [k for k in _sessions
                          if k.startswith("session:" + user_identity)]
        for k in keys_to_delete:
            del _sessions[k]
    else:
        key = f"session:{user_identity}"
        if key in _sessions:
            del _sessions[key]


def clear_all_sessions(user_identity_prefix: str = ""):
    """清除所有匹配的会话"""
    keys_to_delete = [k for k in _sessions if k.startswith(user_identity_prefix)]
    for k in keys_to_delete:
        del _sessions[k]
