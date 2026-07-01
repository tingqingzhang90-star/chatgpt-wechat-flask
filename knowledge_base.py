"""
知识库检索模块
对Bot绑定的知识库条目进行检索，将匹配的QA注入system prompt
实现检索增强生成(RAG)的简化版：

检索策略：
  1. 关键词匹配：用户消息包含知识库的keywords/question关键词
  2. 评分排序：匹配关键词数量越多得分越高
  3. Top-K返回：取前K条注入system prompt

可选增强（未实现，留作扩展）：
  - AI语义相似度检索（需embedding模型）
  - 向量数据库（如Milvus/Chroma）
"""
from __future__ import annotations
import logging
import re

logger = logging.getLogger(__name__)


def search_knowledge(bot_id: int, query: str, top_k: int = 3) -> list:
    """
    检索知识库，返回匹配的QA列表

    :param bot_id: Bot ID
    :param query: 用户查询文本
    :param top_k: 返回条数
    :return: [{"question": "...", "answer": "...", "score": 1.0}, ...]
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

    query_lower = query.lower()
    scored = []

    for entry in entries:
        score = _calc_match_score(entry, query_lower)
        if score > 0:
            scored.append({
                "question": entry.question,
                "answer": entry.answer,
                "title": entry.title or "",
                "score": score,
            })

    # 按得分降序，取top_k
    scored.sort(key=lambda x: x["score"], reverse=True)
    results = scored[:top_k]

    if results:
        logger.info(f"知识库检索: query={query[:30]}, 命中{len(results)}条, "
                     f"top_score={results[0]['score']}")
    return results


def _calc_match_score(entry, query_lower: str) -> float:
    """计算知识库条目与查询的匹配得分"""
    score = 0.0

    # 1. keywords 精确匹配（权重2.0）
    if entry.keywords:
        kws = [k.strip().lower() for k in entry.keywords.split(",") if k.strip()]
        for kw in kws:
            if kw and kw in query_lower:
                score += 2.0

    # 2. question 关键词匹配（权重1.5）
    if entry.question:
        q_lower = entry.question.lower()
        # 提取question中的实词（2字以上的中文词或英文单词）
        q_words = re.findall(r"[\u4e00-\u9fa5]{2,}|[a-zA-Z]{3,}", q_lower)
        for w in q_words:
            if w in query_lower:
                score += 1.5
        # 完整question包含查询或查询包含question
        if q_lower in query_lower or query_lower in q_lower:
            score += 3.0

    # 3. title 匹配（权重1.0）
    if entry.title:
        t_lower = entry.title.lower()
        if t_lower in query_lower:
            score += 1.0

    return score


def build_knowledge_context(knowledge_results: list) -> str:
    """
    将检索到的知识库结果构建为system prompt片段

    :param knowledge_results: search_knowledge 返回的列表
    :return: 注入到system prompt的知识库上下文文本
    """
    if not knowledge_results:
        return ""

    lines = ["\n\n【以下是与用户问题相关的知识库信息，请参考回答】"]
    for i, item in enumerate(knowledge_results, 1):
        lines.append(f"\n--- 知识条目{i} ---")
        if item.get("title"):
            lines.append(f"标题: {item['title']}")
        lines.append(f"问题: {item['question']}")
        lines.append(f"参考答案: {item['answer']}")
    lines.append("\n---")
    lines.append("请在回答时参考以上知识库信息。如果知识库信息足以回答用户问题，"
                 "请基于知识库内容作答；如果知识库信息不足，可结合自身知识补充。")

    return "\n".join(lines)
