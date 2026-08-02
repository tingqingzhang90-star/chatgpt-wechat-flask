# 企业微信 AI 客服系统（Flask 版）

基于 Flask 的企业微信智能客服系统，集成多模型 AI（OpenAI / DeepSeek / Qwen）、知识库 RAG 检索、意图识别、自动转人工与网页客服工作台。本项目是原 Go 项目（Weixinchart）的 Python MVP 重写版本。

---

## 核心功能

- **双通道消息接入**：同时支持企业微信「应用消息」与「微信客服」两种场景
- **多模型 AI**：通过 openai SDK 统一调用 OpenAI / DeepSeek / Qwen，可在后台热切换
- **意图识别**：规则层（关键词 + 正则 + 业务词评分）fast path + AI 兜底层，5 分钟缓存避免重复调用
- **知识库 RAG**：轻量级 token 重叠率评分检索，命中时强制 strict prompt 覆盖 bot 人设
- **自动转人工（双轨）**：
  - 企微原生：`transfer_to_human` 改 service_state（0→1→2/3→4）
  - 网页客服接管：状态保持 1，内存标记阻止 AI 抢答，客服走同一 `send_msg` API 回复
- **超时会话自动结束**：后台线程按阈值轮询，超时自动发提示 + `end_service`
- **Web 管理后台**：机器人配置、知识库管理（支持 csv/json/txt/md/xlsx 批量导入）、客服工作台、系统设置、客服账号管理
- **多 Bot 支持**：一个系统可配置多个机器人，通过 `BotCustomerBinding` 绑定不同企微客服账号
- **长文本自动分割**：超过 850 字自动分段发送，规避企微消息长度限制

---

## 技术栈

| 类别 | 技术 |
|------|------|
| Web 框架 | Flask 3.1 + Flask-SQLAlchemy + Flask-JWT-Extended + Flask-Login + Flask-WTF + Flask-CORS |
| 数据库 | SQLite（默认，存于 `data/app.db`），可切 MySQL |
| ORM | SQLAlchemy 2.0 |
| AI | openai SDK 1.68（统一对接 OpenAI / DeepSeek / Qwen） |
| 加解密 | pycryptodome（企微消息 AES-CBC） |
| 数据解析 | xmltodict（企微回调 XML）、openpyxl（xlsx 导入） |
| 部署 | gunicorn + Nginx（详见 [宝塔部署说明.md](宝塔部署说明.md)） |
| Python | 3.10+（推荐 3.11） |

---

## 目录结构

```
chatgpt-wechat-flask/
├── app.py                  # 应用入口 + create_app() + 简易 schema 迁移
├── config.py               # 三层配置：env > DB > 默认值（property 延迟求值）
├── extensions.py           # db / jwt / login_manager / cors 单例
├── models.py               # 全部 ORM 模型
├── wecom.py                # 企微加解密 + API 客户端 + 回调路由（核心）
├── msg_handler.py          # 消息处理主逻辑（应用消息 + 客服消息）
├── ai_client.py            # AI 客户端 + 内存会话上下文
├── intent_detector.py      # 双层意图识别（规则 fast path + AI 兜底）
├── knowledge_base.py       # 轻量级 RAG（token 重叠率评分）
├── kb_importer.py          # 知识库批量导入（csv/json/txt/md/xlsx）
├── transfer_state.py       # Web 端模拟人工接管状态管理
├── blueprints/
│   ├── auth_bp.py          # 登录 / 注册 / JWT
│   ├── bot_bp.py           # Bot CRUD + Web 聊天（SSE）+ 知识库管理
│   ├── admin_bp.py         # 系统配置 + 客服账号管理
│   └── kefu_bp.py          # 网页客服工作台（接管 / 通知 / 媒体代理）
├── templates/              # 10 个 HTML 页面（base / login / register / dashboard / bots / bot_detail / chat / knowledge / kefu / admin_*）
├── static/style.css
├── data/                   # 数据库目录（运行时自动创建 app.db）
├── requirements.txt
├── .env.example            # 环境变量模板
├── 宝塔部署说明.md
└── 企业微信AI客服部署说明.pdf
```

---

## 快速开始

### 1. 克隆与依赖

```bash
git clone <仓库地址>
cd chatgpt-wechat-flask
python -m venv venv
source venv/bin/activate        # Windows: venv\Scripts\activate
pip install -r requirements.txt
```

### 2. 配置环境变量

```bash
cp .env.example .env
```

编辑 `.env`，至少修改以下两项为随机字符串：

```ini
SECRET_KEY=<openssl rand -hex 32 生成的随机串>
JWT_SECRET_KEY=<另一个随机串>
```

> 企业微信与 AI 模型配置**建议留空**，首次启动后通过 Web 后台「系统设置」页面填写，可动态修改无需重启。

### 3. 启动

```bash
python app.py
# 默认监听 http://127.0.0.1:8887
```

首次启动会自动创建 `data/app.db` 与 schema。访问 `http://127.0.0.1:8887/auth/register` 注册首个账号。

### 4. 设置首位管理员

首位注册账号需手动提权（或参考部署文档）：

```bash
python -c "
from app import create_app
from models import db, User
app = create_app()
with app.app_context():
    u = User.query.filter_by(email='你的邮箱').first()
    u.is_admin = True
    db.session.commit()
    print('管理员设置成功')
"
```

---

## 配置体系

配置采用**三层优先级**，定义在 [config.py](config.py)：

```
环境变量（最高） > 数据库 system_config 表 > 默认值
```

- `.env` 仅用于 `SECRET_KEY`、`JWT_SECRET_KEY`、`DATABASE_URL` 等 Flask 基础项
- 企微 / AI 等业务配置存数据库 `system_config` 表，可在 Web 后台 `/admin/settings` 实时修改
- 修改后调用 `clear_config_cache()` 强制重读，无需重启

### 支持的 AI Provider

| Provider | 配置前缀 | 默认模型 |
|----------|----------|----------|
| OpenAI | `OPENAI_*` | gpt-3.5-turbo |
| DeepSeek | `DEEPSEEK_*` | deepseek-chat |
| Qwen（通义千问） | `QWEN_*` | qwen-plus |

通过 `AI_PROVIDER` 切换，均走 openai SDK 兼容接口。

---

## 核心业务流程

### 企微回调入口

| 路由 | 方法 | 用途 |
|------|------|------|
| `/api/wecom/callback` | GET | 企微 URL 验证 |
| `/api/wecom/callback` | POST | 解密消息，分流到应用消息或客服消息事件 |

### 客服消息处理链

```
企微回调 → sync_msg 游标拉取 → 后台线程处理 →
  存 KfMessage → 检查转人工 / 接管状态 → 意图识别 →
  分支：greeting / transfer_human / guide_transfer / kb_query / chitchat / out_of_scope
  → 知识库检索(strict prompt) → AI 回复 → send_msg 发送
```

### 意图分类

| 意图 | 处理方式 |
|------|----------|
| `greeting` | 命中问候语模板直接回复 |
| `transfer_human` | 触发转人工流程 |
| `guide_transfer` | 引导用户确认是否转人工 |
| `kb_query` | 知识库检索 + strict prompt 调用 AI |
| `chitchat` | 普通闲聊，AI 自由回复 |
| `out_of_scope` | 超出范围提示 |

### 转人工双轨机制

- **企微原生转人工**：调用 `transfer_to_human`，service_state 流转 `0→1→2/3→4`
- **网页客服接管**：service_state 保持 1，通过内存标记 `_agent_handling_sessions` 阻止 AI 抢答，客服回复走同一 `send_msg` API

> ⚠️ `send_msg` 仅在 `service_state = 0/1` 时可用，state=2/3/4 时 API 无法发送（详见 [wecom.py](wecom.py) `ensure_ai_service_state`）

---

## 数据模型

核心模型定义在 [models.py](models.py)：

| 模型 | 说明 |
|------|------|
| `User` | 系统用户（首位自动管理员） |
| `Bot` | 机器人配置（含转人工 / 知识库 / 意图识别开关） |
| `BotCustomerBinding` | Bot ↔ 企微客服账号(open_kfid) 绑定 |
| `ChatHistory` | Web 端聊天记录 |
| `UserSession` / `SessionMessage` | 会话上下文（DB 持久化） |
| `KfMessage` | 企微客服对话消息（核心，含媒体） |
| `KnowledgeBase` | 知识库 QA 条目 |
| `SystemConfig` | 系统配置键值存储 |
| `PromptTemplate` | 预定义 Prompt 模板 |

> 时间统一以 UTC 写库，序列化时转北京时间（`to_bj_iso` + `bjtime` Jinja 过滤器）

---

## 部署

生产环境部署请参考：

- 📄 [宝塔部署说明.md](宝塔部署说明.md) — 宝塔面板 + Gunicorn + Nginx 详细步骤
- 📕 [企业微信AI客服部署说明.pdf](企业微信AI客服部署说明.pdf)

### 生产关键点

1. **必须 HTTPS**：企微回调要求 HTTPS，在宝塔申请 Let's Encrypt 免费证书
2. **回调 URL**：企微后台配置为 `https://你的域名/api/wecom/callback`
3. **修改密钥**：`.env` 中 `SECRET_KEY` / `JWT_SECRET_KEY` 必须改为随机串
4. **权限**：`data/` 目录需可读写
5. **Gunicorn 启动示例**：
   ```bash
   gunicorn -w 2 -b 0.0.0.0:8887 app:app --timeout 120
   ```

---

## 重要设计说明

1. **企微客服消息必须用 Token 关联会话**：`sync_customer_messages` 通过 `msg_token` 参数拉取消息，否则 `send_msg` 报 95018 错误
2. **知识库 strict prompt**：命中知识库时强制创建新 session，把硬约束放到 prompt 最顶部覆盖 bot 人设
3. **会话上下文存内存**（`_sessions` dict），生产环境建议替换为 Redis
4. **超时阈值可配**：`SESSION_TIMEOUT_CHECK_SECONDS`（检查间隔）、`SESSION_IDLE_TIMEOUT_MINUTES`（空闲超时）

---

## 常见问题

| 问题 | 解决 |
|------|------|
| `ModuleNotFoundError` | 进入虚拟环境后 `pip install -r requirements.txt` |
| 端口被占用 | `lsof -i :8887` 或修改 `.env` 中端口 |
| 回调 URL 验证不通过 | 确认服务器公网可达、企微配置正确、查看 `logs/error.log` |
| AI 回复报错 | 检查后台「系统设置」中 API Key / Base URL / Model 是否正确 |
| 数据库位置 | `data/app.db`（SQLite），确保 `data/` 目录可写 |

---

## License

私有项目，未开源授权。
