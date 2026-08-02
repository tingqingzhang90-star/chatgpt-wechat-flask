"""
Web 端『模拟人工接管』状态管理

设计要点：
1. 进程内 dict 存储（无需持久化，刷新页面/重启服务即重置）
2. 按 (bot_id, user_id) 维度维护状态
3. 提供三个能力：take_over / release / is_taken_over
4. get_servicer_name 优先取 bot 真人客服账号，否则用 bot.name 兜底
"""
from __future__ import annotations
import threading
from typing import Dict, Tuple


# key: (bot_id, user_id) -> {"servicer_name": str, "ts": float}
_taken_over: Dict[Tuple[int, int], dict] = {}
_lock = threading.RLock()


def _key(bot_id: int, user_id: int) -> Tuple[int, int]:
    return (int(bot_id), int(user_id))


def is_taken_over(bot_id: int, user_id: int) -> bool:
    """是否处于模拟人工接管中"""
    with _lock:
        return _key(bot_id, user_id) in _taken_over


def take_over(bot_id: int, user_id: int, servicer_name: str = "") -> None:
    """标记会话为『接管中』"""
    with _lock:
        _taken_over[_key(bot_id, user_id)] = {
            "servicer_name": servicer_name,
        }


def release(bot_id: int, user_id: int) -> bool:
    """释放接管状态，返回是否原本就处于接管中"""
    with _lock:
        return _taken_over.pop(_key(bot_id, user_id), None) is not None


def get_status(bot_id: int, user_id: int) -> dict | None:
    """获取接管状态信息；未接管返回 None"""
    with _lock:
        return _taken_over.get(_key(bot_id, user_id))


def get_servicer_name(bot) -> str:
    """
    从 Bot 配置里取接管客服名
    - 优先 human_servicer_userid（企微账号）
    - 否则用 bot.name
    - 都没有就用『客服小助手』
    """
    name = getattr(bot, "human_servicer_userid", "") or ""
    if name:
        return f"客服 {name}"
    bot_name = getattr(bot, "name", "") or "AI助手"
    return f"{bot_name} 客服"


def simulate_servicer_reply(message: str, bot) -> str:
    """
    模拟人工客服回复（接管模式下使用）

    为了不让 Web 测试显得『空』，提供一个简单的回应：
    - 复用 bot 的 system_prompt + system time
    - 让 AI 用『客服』身份回应（不查 KB）
    - 提示『切回 AI 请点击按钮』
    """
    # 这里故意用 AI 生成，模拟"真人"随机感
    from ai_client import AIClient
    from config import Config

    provider = getattr(bot, "model_type", None) or Config.AI_PROVIDER
    model = getattr(bot, "model_name", None) or Config.OPENAI_MODEL
    temperature = getattr(bot, "temperature", 0.7) or 0.7

    system = (
        "你是真人客服，正在用 IM 跟用户聊天。\n"
        "规则：\n"
        "1. 简短、口语化，1-2 句话为主\n"
        "2. 称呼用户『亲』或直接称呼\n"
        "3. 不要用『作为AI助手』『根据知识库』这种 AI 化表达\n"
        "4. 不要罗列条款，除非用户明确要求\n"
        "5. 不要说『还有什么可以帮您』这种官方结束语\n"
    )
    try:
        client = AIClient(provider=provider, model=model, temperature=temperature)
        msgs = [
            {"role": "system", "content": system},
            {"role": "user", "content": message[:500]},
        ]
        return client.chat(msgs, max_tokens=120).strip()
    except Exception:
        # 兜底：固定话术
        return "好的，您说，我在听～"
