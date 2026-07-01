"""
知识库文档批量导入模块
支持格式：
  - CSV   : 表格列(question,answer,keywords,title)，首行为表头
  - JSON  : [{"question":"...","answer":"...","keywords":"...","title":"..."}]
  - TXT   : 每条用空行分隔，Q:问题 / A:答案 / K:关键词(可选) / T:标题(可选)
  - Markdown: 按 ## 标题分块，标题为question，正文为answer
  - Excel(.xlsx): 同CSV，首行表头

统一返回: [{"question":"...", "answer":"...", "keywords":"...", "title":"..."}]
"""
from __future__ import annotations
import io
import csv
import json
import logging
import re

logger = logging.getLogger(__name__)

# 最大文件大小 5MB
MAX_FILE_SIZE = 5 * 1024 * 1024
# 单次最大导入条数
MAX_IMPORT_COUNT = 500


def parse_file(filename: str, file_data: bytes) -> list:
    """
    根据文件扩展名解析文档，返回QA列表

    :param filename: 原始文件名（用于判断格式）
    :param file_data: 文件二进制内容
    :return: [{"question","answer","keywords","title"}]
    :raises ValueError: 格式不支持或内容非法
    """
    if len(file_data) > MAX_FILE_SIZE:
        raise ValueError(f"文件过大(>{MAX_FILE_SIZE // 1024 // 1024}MB)，请拆分后上传")

    ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""

    try:
        text = file_data.decode("utf-8-sig")  # 兼容BOM
    except UnicodeDecodeError:
        try:
            text = file_data.decode("gbk")  # 兼容GBK编码
        except UnicodeDecodeError:
            text = file_data.decode("utf-8", errors="replace")

    if ext == "csv":
        items = _parse_csv(text)
    elif ext == "json":
        items = _parse_json(text)
    elif ext in ("txt", "text"):
        items = _parse_txt(text)
    elif ext in ("md", "markdown"):
        items = _parse_markdown(text)
    elif ext in ("xlsx", "xls"):
        items = _parse_excel(file_data)
    else:
        raise ValueError(f"不支持的文件格式: .{ext}，支持 csv/json/txt/md/xlsx")

    # 校验和清洗
    cleaned = []
    for item in items:
        question = (item.get("question") or "").strip()
        answer = (item.get("answer") or "").strip()
        if not question or not answer:
            continue
        cleaned.append({
            "question": question,
            "answer": answer,
            "keywords": (item.get("keywords") or "").strip(),
            "title": (item.get("title") or "").strip(),
        })

    if len(cleaned) > MAX_IMPORT_COUNT:
        raise ValueError(f"导入条数过多({len(cleaned)}>={MAX_IMPORT_COUNT})，请分批上传")

    logger.info(f"解析文档 {filename}: 共 {len(items)} 条，有效 {len(cleaned)} 条")
    return cleaned


def _parse_csv(text: str) -> list:
    """解析CSV: 首行表头，必须含 question 和 answer 列"""
    reader = csv.DictReader(io.StringIO(text))
    if not reader.fieldnames:
        raise ValueError("CSV文件无表头行")

    # 字段名归一化（去空格、小写）
    field_map = {}
    for fn in reader.fieldnames:
        field_map[fn.strip().lower()] = fn

    if "question" not in field_map or "answer" not in field_map:
        raise ValueError("CSV表头必须包含 question 和 answer 列")

    items = []
    for row in reader:
        item = {
            "question": row.get(field_map.get("question", ""), ""),
            "answer": row.get(field_map.get("answer", ""), ""),
            "keywords": row.get(field_map.get("keywords", ""), "") or
                        row.get(field_map.get("keyword", ""), ""),
            "title": row.get(field_map.get("title", ""), ""),
        }
        items.append(item)
    return items


def _parse_json(text: str) -> list:
    """解析JSON: 数组格式 [{"question","answer","keywords","title"}]"""
    try:
        data = json.loads(text)
    except json.JSONDecodeError as e:
        raise ValueError(f"JSON格式错误: {e}")

    if not isinstance(data, list):
        raise ValueError("JSON内容必须是数组格式")

    items = []
    for i, item in enumerate(data):
        if not isinstance(item, dict):
            continue
        items.append({
            "question": item.get("question", ""),
            "answer": item.get("answer", ""),
            "keywords": item.get("keywords", ""),
            "title": item.get("title", ""),
        })
    return items


def _parse_txt(text: str) -> list:
    """
    解析TXT: 每条用空行分隔，支持以下标记:
      Q: 问题
      A: 答案
      K: 关键词(可选)
      T: 标题(可选)

    示例:
      Q: 怎么退款
      A: 在订单页面点击退款按钮即可
      K: 退款,refund

      Q: 发货时间
      A: 下单后24小时内发货
    """
    items = []
    blocks = re.split(r"\n\s*\n", text.strip())

    for block in blocks:
        block = block.strip()
        if not block:
            continue

        item = {"question": "", "answer": "", "keywords": "", "title": ""}

        for line in block.split("\n"):
            line = line.strip()
            if not line:
                continue

            # 匹配 Q:/A:/K:/T: 前缀（不区分大小写）
            match = re.match(r"^([QAKT])[:：]\s*(.*)$", line, re.IGNORECASE)
            if match:
                prefix = match.group(1).upper()
                content = match.group(2)
                if prefix == "Q":
                    item["question"] = content
                elif prefix == "A":
                    item["answer"] = content
                elif prefix == "K":
                    item["keywords"] = content
                elif prefix == "T":
                    item["title"] = content
            else:
                # 无前缀的行：如果question为空则作为question，否则追加到answer
                if not item["question"]:
                    item["question"] = line
                elif not item["answer"]:
                    item["answer"] = line
                else:
                    item["answer"] += "\n" + line

        if item["question"] or item["answer"]:
            items.append(item)

    return items


def _parse_markdown(text: str) -> list:
    """
    解析Markdown: 按 ## 标题分块
      ## 问题标题
      答案正文内容...

    也支持 ### 三级标题
    """
    items = []
    # 按 ## 或 ### 分割
    pattern = r"^(#{2,3})\s+(.+)$"
    lines = text.split("\n")

    current_item = None
    answer_lines = []

    for line in lines:
        match = re.match(pattern, line)
        if match:
            # 保存上一个条目
            if current_item:
                current_item["answer"] = "\n".join(answer_lines).strip()
                items.append(current_item)

            current_item = {
                "question": match.group(2).strip(),
                "answer": "",
                "keywords": "",
                "title": match.group(2).strip(),
            }
            answer_lines = []
        else:
            if current_item is not None:
                answer_lines.append(line)

    # 保存最后一个条目
    if current_item:
        current_item["answer"] = "\n".join(answer_lines).strip()
        items.append(current_item)

    return items


def _parse_excel(file_data: bytes) -> list:
    """解析Excel(.xlsx): 首行表头，同CSV格式"""
    try:
        from openpyxl import load_workbook
    except ImportError:
        raise ValueError("Excel解析需要安装openpyxl库，请运行 pip install openpyxl")

    wb = load_workbook(io.BytesIO(file_data), read_only=True, data_only=True)
    ws = wb.active

    rows = list(ws.iter_rows(values_only=True))
    if not rows:
        return []

    # 首行表头
    headers = [str(h).strip().lower() if h else "" for h in rows[0]]
    if "question" not in headers or "answer" not in headers:
        raise ValueError("Excel表头必须包含 question 和 answer 列")

    items = []
    for row in rows[1:]:
        if not row or not any(row):
            continue
        row_dict = {}
        for i, val in enumerate(row):
            if i < len(headers):
                row_dict[headers[i]] = str(val) if val is not None else ""
        items.append({
            "question": row_dict.get("question", ""),
            "answer": row_dict.get("answer", ""),
            "keywords": row_dict.get("keywords", "") or row_dict.get("keyword", ""),
            "title": row_dict.get("title", ""),
        })

    wb.close()
    return items


def get_template_csv() -> str:
    """生成CSV模板内容"""
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(["title", "question", "answer", "keywords"])
    writer.writerow([
        "退款政策",
        "怎么退款？",
        "在订单页面点击退款按钮，选择退款原因后提交即可。退款将在3-5个工作日内原路返回。",
        "退款,refund,退货,退钱"
    ])
    writer.writerow([
        "发货时间",
        "什么时候发货？",
        "下单后24小时内发货，偏远地区可能需要48小时。",
        "发货,物流,快递,配送"
    ])
    writer.writerow([
        "联系方式",
        "怎么联系客服？",
        "您可以发送邮件到 support@example.com 或拨打客服热线 400-123-4567。",
        "客服,联系,电话,邮箱"
    ])
    return output.getvalue()


def get_template_txt() -> str:
    """生成TXT模板内容"""
    return """Q: 怎么退款？
A: 在订单页面点击退款按钮，选择退款原因后提交即可。退款将在3-5个工作日内原路返回。
K: 退款,refund,退货,退钱
T: 退款政策

Q: 什么时候发货？
A: 下单后24小时内发货，偏远地区可能需要48小时。
K: 发货,物流,快递,配送
T: 发货时间

Q: 怎么联系客服？
A: 您可以发送邮件到 support@example.com 或拨打客服热线 400-123-4567。
K: 客服,联系,电话,邮箱
T: 联系方式
"""
