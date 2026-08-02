"""
知识库检索模块 - 轻量级 RAG

参考 Weixinchart.rag_service 实现，但适配 chatgpt-wechat-flask 的多 Bot 数据库结构。

检索策略（按调用顺序）：
  1. token 集合重叠率评分（比精确包含更宽松，能命中同义词/换说法）
     - 中文：2 字 gram
     - 英文：完整单词
  2. 标题/关键词加权
  3. Top-K 返回

可选增强：
  - AI 重排序：当候选较多时（>10），调用 AI 选最相关的 top_k 条
    默认关闭，避免不必要的 token 消耗

返回的 context 分为两种模式：
  - strict=True:  用硬 prompt 包裹，强制 AI 只基于片段回答
                   （默认行为，让 AI 把知识库当成事实源）
  - strict=False: 软提示，AI 可自由发挥
"""
from __future__ import annotations
import logging
import re
from typing import Optional

logger = logging.getLogger(__name__)


def _tokenize(text: str) -> set:
    """
    文本 token 化：
      - 英文/数字：完整单词（>=2 字符）
      - 中文：按 2 字 gram 切分（参考 Weixinchart）
    返回小写后的集合
    """
    text = (text or "").lower().strip()
    en_tokens = re.findall(r"[a-z0-9_]{2,}", text)
    zh_str = "".join(re.findall(r"[\u4e00-\u9fa5]", text))
    if len(zh_str) >= 2:
        zh_tokens = [zh_str[i:i + 2] for i in range(len(zh_str) - 1)]
    elif zh_str:
        zh_tokens = [zh_str]
    else:
        zh_tokens = []
    return set(en_tokens + zh_tokens)


def _score_token_overlap(question: str, text: str) -> float:
    """token 集合重叠率：|q ∩ c| / |q|^0.5
    参考 Weixinchart._score
    """
    q = _tokenize(question)
    c = _tokenize(text)
    if not q or not c:
        return 0.0
    return len(q & c) / (len(q) ** 0.5)


def _calc_match_score(entry, query_lower: str) -> float:
    """
    综合评分（融合 token 重叠率 + 关键字段加权）：
      - keywords 命中：权重 2.0
      - question 重叠率：权重 1.5
      - title 命中：    权重 1.0
      - 完整子串包含：  权重 3.0
    """
    score = 0.0

    # 1. keywords 精确包含（保留旧逻辑以兼容手工填的关键词）
    if entry.keywords:
        kws = [k.strip().lower() for k in entry.keywords.split(",") if k.strip()]
        for kw in kws:
            if kw and kw in query_lower:
                score += 2.0

    # 2. question 与查询的 token 重叠（核心，新逻辑）
    if entry.question:
        overlap = _score_token_overlap(query_lower, entry.question)
        score += overlap * 1.5

    # 3. title 匹配
    if entry.title:
        title_overlap = _score_token_overlap(query_lower, entry.title)
        score += title_overlap * 1.0
        if entry.title.lower() in query_lower:
            score += 1.5
        else:
            # 兜底：如果 query 的 token 有任何一个出现在 title 中，给一个保底分
            # 解决 "怎么退款" vs title "退款流程" 之类措辞差异导致的 0 命中
            q_tokens = _tokenize(query_lower)
            t_tokens = _tokenize(entry.title)
            if q_tokens & t_tokens:
                # 只要有一个公共 token，就给一个 0.2 的保底分
                # 再加 (公共数 / 查询 token 数) 的小幅加权
                intersect = len(q_tokens & t_tokens)
                score += 0.2 + 0.15 * (intersect / max(len(q_tokens), 1))

    # 4. 完整 question 包含查询（或反向包含）
    if entry.question:
        q_lower = entry.question.lower()
        if q_lower in query_lower or query_lower in q_lower:
            score += 3.0

    return score


def search_knowledge(bot_id: int, query: str, top_k: int = 3,
                     min_score: float = 0.3) -> list:
    """
    检索知识库，返回匹配的 QA 列表（按相关度降序）

    :param bot_id: Bot ID
    :param query:  用户查询文本
    :param top_k:  返回条数
    :param min_score: 最低相关度阈值，低于此分数的条目会被过滤掉
                       默认 0.3，过滤掉"几乎无关"的噪音
    :return: [{"id", "title", "question", "answer", "keywords", "score"}, ...]
    """
    if not query or not query.strip():
        return []

    try:
        from models import KnowledgeBase
        entries = KnowledgeBase.query.filter_by(
            bot_id=bot_id, is_active=True
        ).all()
    except Exception as e:
        logger.error(f"查询知识库失败: {e}")
        return []

    if not entries:
        return []

    query_lower = query.lower().strip()
    scored = []

    for entry in entries:
        s = _calc_match_score(entry, query_lower)
        if s >= min_score:
            scored.append({
                "id": entry.id,
                "title": entry.title or "",
                "question": entry.question,
                "answer": entry.answer,
                "keywords": entry.keywords or "",
                "score": round(s, 3),
            })

    # 按得分降序，取 top_k
    scored.sort(key=lambda x: x["score"], reverse=True)
    results = scored[:top_k]

    if results:
        logger.info(f"知识库检索: query={query[:30]}, "
                    f"命中{len(results)}/{len(scored or [])}条, "
                    f"top_score={results[0]['score']}")
    else:
        logger.info(f"知识库检索: query={query[:30]}, 无命中 (entries={len(entries)})")
    return results


def build_knowledge_context(knowledge_results: list, strict: bool = True) -> str:
    """
    将检索结果拼成 system prompt 片段

    :param knowledge_results: search_knowledge 返回的列表
    :param strict: True=硬约束（默认），AI 必须基于片段回答；
                   False=软提示，AI 可自由发挥
    """
    if not knowledge_results:
        return ""

    lines = ["\n\n【知识库参考信息】"]
    for i, item in enumerate(knowledge_results, 1):
        lines.append(f"\n--- 参考{i}（相关度:{item['score']}）---")
        if item.get("title"):
            lines.append(f"标题: {item['title']}")
        lines.append(f"问题: {item['question']}")
        lines.append(f"参考答案: {item['answer']}")

    if strict:
        # 硬约束 prompt —— 这是 Weixinchart 没做但 chatgpt-wechat-flask 必须有的
        lines.append("\n--- 回答规则（必须遵守）---")
        lines.append("1. 必须严格基于上述知识库参考信息回答用户问题")
        lines.append("2. 知识库已覆盖的内容必须直接给出，不要犹豫或泛泛而谈")
        lines.append("3. 如果多条参考信息都相关，请综合后回答")
        lines.append("4. 严禁编造：知识库中未明确提供的人名、昵称、电话、微信、地址、")
        lines.append("   邮箱、网址、价格、日期、流程步骤等任何具体信息，一律不得自行补充")
        lines.append("5. 如果知识库信息不足以完整回答，回复格式为：")
        lines.append("   「知识库暂无此信息，建议您联系人工客服（回复 #human）获取帮助」")
        lines.append("6. 可以补充常识（如法律常识、通用礼仪），但必须明确标注「补充：...」")
    else:
        lines.append("\n请参考以上知识库信息回答用户问题。")

    return "\n".join(lines)


def ai_rerank(query: str, candidates: list, top_k: int = 3,
              model_type: str = "", model_name: str = "") -> list:
    """
    【可选】AI 重排序：当候选条目较多时，让 AI 选出最相关的 top_k 条
    仅在 search_knowledge 返回的候选数 > top_k 且有明显歧义时使用

    返回重排序后的列表（元素结构与 search_knowledge 返回的一致）
    """
    if len(candidates) <= top_k:
        return candidates[:top_k]

    # 构造精简 prompt，只传 id + question + answer，让 AI 返回 top_k 个 id
    items_text = "\n".join(
        f"[{c['id']}] 问题: {c['question']}\n    答案: {c['answer'][:80]}"
        for c in candidates
    )

    user_prompt = (
        f"用户问题: {query}\n\n"
        f"候选知识条目:\n{items_text}\n\n"
        f"请选出最相关的 {top_k} 条，只返回 id 列表（JSON 数组），如 [1,3,5]"
    )

    system_prompt = (
        "你是相关度评估助手。请根据用户问题，从候选知识条目中选出最相关的若干条。"
        "只返回 JSON 数组，例如 [1,3]。不要任何解释。"
    )

    try:
        from ai_client import AIClient
        from config import Config
        client = AIClient(
            provider=model_type or Config.AI_PROVIDER,
            model=model_name or Config.OPENAI_MODEL,
            temperature=0.0,
        )
        result = client.chat(
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            max_tokens=100,
        ).strip()

        # 解析 JSON
        import json
        # 兼容 AI 偶尔包在 markdown 代码块
        result = result.strip("`").strip()
        if result.startswith("json"):
            result = result[4:].strip()
        ids = json.loads(result)
        if not isinstance(ids, list):
            raise ValueError("AI 返回非列表")

        id_to_item = {c["id"]: c for c in candidates}
        reranked = [id_to_item[i] for i in ids if i in id_to_item]
        # 补齐数量
        if len(reranked) < top_k:
            for c in candidates:
                if c["id"] not in {r["id"] for r in reranked}:
                    reranked.append(c)
                if len(reranked) >= top_k:
                    break
        logger.info(f"AI 重排序: 候选{len(candidates)} → 选中{len(reranked)}")
        return reranked[:top_k]

    except Exception as e:
        logger.warning(f"AI 重排序失败，回退到原始顺序: {e}")
        return candidates[:top_k]