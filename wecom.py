"""
企业微信核心逻辑 - 对应原项目的 chat/common/wecom/
处理企业微信消息的接收、解密、回复
"""
import hashlib
import json
import logging
import struct
import socket
import time
import base64
import threading
import xmltodict
import requests
from Crypto.Cipher import AES
from flask import Blueprint, request, Response, current_app
from config import Config

logger = logging.getLogger(__name__)

wecom_bp = Blueprint("wecom", __name__)


class WXBizMsgCrypt:
    """企业微信消息加解密 - 对应原项目 workwx SDK"""

    def __init__(self, token: str, encoding_aes_key: str, corp_id: str):
        self.token = token
        self.corp_id = corp_id
        # AES Key = Base64Decode(EncodingAESKey + "=")
        self.aes_key = base64.b64decode(encoding_aes_key + "=")
        if len(self.aes_key) != 32:
            raise ValueError("Invalid EncodingAESKey")

    def verify_signature(self, msg_signature: str, timestamp: str, nonce: str,
                         echostr: str) -> tuple:
        """验证签名并解密 echostr"""
        sort_list = sorted([self.token, timestamp, nonce, echostr])
        sha1 = hashlib.sha1("".join(sort_list).encode()).hexdigest()
        if sha1 != msg_signature:
            return 0, ""
        ret, plaintext = self._decrypt(echostr)
        return ret, plaintext

    def decrypt_msg(self, msg_signature: str, timestamp: str, nonce: str,
                    encrypted_xml: str) -> tuple:
        """解密消息体"""
        # 提取 Encrypt 字段
        msg_dict = xmltodict.parse(encrypted_xml)
        encrypt_str = msg_dict["xml"]["Encrypt"]

        # 验证签名
        sort_list = sorted([self.token, timestamp, nonce, encrypt_str])
        sha1 = hashlib.sha1("".join(sort_list).encode()).hexdigest()
        if sha1 != msg_signature:
            return -40001, "签名验证失败"

        return self._decrypt(encrypt_str)

    def encrypt_msg(self, reply_xml: str, nonce: str, timestamp: str = None) -> str:
        """加密回复消息"""
        if timestamp is None:
            timestamp = str(int(time.time()))
        encrypt_str = self._encrypt(reply_xml)
        sort_list = sorted([self.token, timestamp, nonce, encrypt_str])
        sha1 = hashlib.sha1("".join(sort_list).encode()).hexdigest()

        resp = {
            "xml": {
                "Encrypt": encrypt_str,
                "MsgSignature": sha1,
                "TimeStamp": timestamp,
                "Nonce": nonce,
            }
        }
        return xmltodict.unparse(resp, full_document=False)

    def _decrypt(self, encrypt_str: str) -> tuple:
        """AES 解密"""
        try:
            cipher = AES.new(self.aes_key, AES.MODE_CBC, self.aes_key[:16])
            plaintext = cipher.decrypt(base64.b64decode(encrypt_str))
            # 去除 PKCS#7 填充
            pad = plaintext[-1]
            content = plaintext[:-pad]
            # 解析: random(16) + msg_len(4) + msg + corp_id
            msg_len = socket.ntohl(struct.unpack("I", content[16:20])[0])
            msg = content[20:20 + msg_len].decode("utf-8")
            corp_id = content[20 + msg_len:].decode("utf-8")
            if corp_id != self.corp_id:
                return -40005, "CorpID不匹配"
            return 0, msg
        except Exception as e:
            logger.error(f"Decrypt error: {e}")
            return -40008, f"解密失败: {str(e)}"

    def _encrypt(self, text: str) -> str:
        """AES 加密"""
        random_bytes = struct.pack("I", int(time.time()))[:16].ljust(16, b"\x00")
        text_bytes = text.encode("utf-8")
        msg_len = struct.pack("!I", len(text_bytes))
        corp_id_bytes = self.corp_id.encode("utf-8")
        raw = random_bytes + msg_len + text_bytes + corp_id_bytes
        # PKCS#7 填充
        pad_len = 32 - (len(raw) % 32)
        raw += bytes([pad_len] * pad_len)
        cipher = AES.new(self.aes_key, AES.MODE_CBC, self.aes_key[:16])
        return base64.b64encode(cipher.encrypt(raw)).decode()


class WeComClient:
    """企业微信 API 客户端"""

    def __init__(self):
        self.corp_id = Config.WECOM_CORP_ID
        self.agent_secret = Config.WECOM_AGENT_SECRET
        self._access_token = None
        self._token_expires_at = 0

    def get_access_token(self) -> str:
        """获取企业微信 access_token"""
        now = time.time()
        if self._access_token and now < self._token_expires_at - 300:
            return self._access_token

        url = "https://qyapi.weixin.qq.com/cgi-bin/gettoken"
        params = {
            "corpid": self.corp_id,
            "corpsecret": self.agent_secret,
        }
        try:
            resp = requests.get(url, params=params, timeout=10).json()
            if resp.get("errcode") == 0:
                self._access_token = resp["access_token"]
                self._token_expires_at = now + resp.get("expires_in", 7200)
                return self._access_token
            else:
                logger.error(f"Get token error: {resp}")
                raise Exception(resp.get("errmsg", "unknown"))
        except Exception as e:
            logger.error(f"Get access_token failed: {e}")
            raise

    # ───────── 企业应用消息（内部成员）─────────

    def send_text_message(self, to_user: str, content: str,
                          agent_id: int = None) -> bool:
        """发送企业应用文本消息（支持长文本自动分割）"""
        agent_id = agent_id or Config.WECOM_AGENT_ID
        token = self.get_access_token()
        url = f"https://qyapi.weixin.qq.com/cgi-bin/message/send?access_token={token}"

        chunks = _split_long_text(content, 850)
        for chunk in chunks:
            payload = {
                "touser": to_user,
                "msgtype": "text",
                "agentid": agent_id,
                "text": {"content": chunk},
            }
            try:
                resp = requests.post(url, json=payload, timeout=10).json()
                if resp.get("errcode") != 0:
                    logger.error(f"Send msg error: {resp}")
                    return False
            except Exception as e:
                logger.error(f"Send msg failed: {e}")
                return False
        return True

    def send_image_message(self, to_user: str, media_id: str,
                           agent_id: int = None) -> bool:
        """发送图片消息"""
        agent_id = agent_id or Config.WECOM_AGENT_ID
        token = self.get_access_token()
        url = f"https://qyapi.weixin.qq.com/cgi-bin/message/send?access_token={token}"
        payload = {
            "touser": to_user,
            "msgtype": "image",
            "agentid": agent_id,
            "image": {"media_id": media_id},
        }
        try:
            resp = requests.post(url, json=payload, timeout=10).json()
            return resp.get("errcode") == 0
        except Exception as e:
            logger.error(f"Send image failed: {e}")
            return False

    def upload_media(self, file_data: bytes, filename: str, media_type: str = "image"
                     ) -> str:
        """上传临时素材"""
        token = self.get_access_token()
        url = f"https://qyapi.weixin.qq.com/cgi-bin/media/upload?access_token={token}&type={media_type}"
        files = {"media": (filename, file_data)}
        try:
            resp = requests.post(url, files=files, timeout=30).json()
            if resp.get("errcode") == 0:
                return resp["media_id"]
            logger.error(f"Upload media error: {resp}")
        except Exception as e:
            logger.error(f"Upload media failed: {e}")
        return ""

    # ───────── 客服消息（外部微信用户）─────────

    def get_customer_list(self) -> list:
        """获取客服账号列表 (cgi-bin/kf/account/list)"""
        token = self.get_access_token()
        url = f"https://qyapi.weixin.qq.com/cgi-bin/kf/account/list?access_token={token}"
        try:
            resp = requests.get(url, timeout=10).json()
            if resp.get("errcode") == 0:
                accounts = resp.get("account_list", [])
                result = []
                for acc in accounts:
                    result.append({
                        "open_kfid": acc.get("open_kfid", ""),
                        "name": acc.get("name", ""),
                        "media_id": acc.get("media_id", ""),
                    })
                return result
            logger.error(f"Get customer list error: {resp}")
            return []
        except Exception as e:
            logger.error(f"Get customer list failed: {e}")
            return []

    def sync_customer_messages(self, open_kfid: str, cursor: str = "",
                                limit: int = 100, msg_token: str = "") -> dict:
        """
        同步客服消息（游标拉取）
        POST cgi-bin/kf/sync_msg
        返回: {"errcode":0, "next_cursor":"...", "msg_list":[...]}
        msg_token: 回调事件中携带的 Token，用于关联会话（必须传入，否则 send_msg 可能 95018）
        """
        token = self.get_access_token()
        url = f"https://qyapi.weixin.qq.com/cgi-bin/kf/sync_msg?access_token={token}"
        payload = {
            "cursor": cursor or "",
            "token": msg_token or "",
            "limit": limit,
            "open_kfid": open_kfid,
        }
        try:
            resp = requests.post(url, json=payload, timeout=30).json()
            if resp.get("errcode") != 0:
                logger.error(f"Sync msg error: {resp}")
            return resp
        except Exception as e:
            logger.error(f"Sync customer messages failed: {e}")
            return {"errcode": -1, "errmsg": str(e)}

    def get_service_state(self, open_kfid: str, customer_id: str) -> int:
        """获取客服会话状态 POST cgi-bin/kf/service_state/get
        返回: 0=未处理 1=智能助手接待 2=待接入池 3=人工接待 4=已结束
        """
        try:
            token = self.get_access_token()
        except Exception as e:
            logger.error(f"get_service_state: get_access_token failed: {e}")
            return -1

        url = f"https://qyapi.weixin.qq.com/cgi-bin/kf/service_state/get?access_token={token}"
        payload = {"open_kfid": open_kfid, "external_userid": customer_id}
        try:
            resp = requests.post(url, json=payload, timeout=10).json()
            if resp.get("errcode") == 0:
                return int(resp.get("service_state", -1))
            logger.error(f"Get service_state error: {resp}")
            return -1
        except Exception as e:
            logger.error(f"Get service_state failed: {e}")
            return -1

    def transfer_service_state(self, open_kfid: str, customer_id: str,
                                service_state: int) -> bool:
        """变更客服会话状态 POST cgi-bin/kf/service_state/trans
        service_state: 1=由智能助手接待 2=待接入池 3=人工接待
        """
        try:
            token = self.get_access_token()
        except Exception as e:
            logger.error(f"transfer_service_state: get_access_token failed: {e}")
            return False

        url = f"https://qyapi.weixin.qq.com/cgi-bin/kf/service_state/trans?access_token={token}"
        payload = {
            "open_kfid": open_kfid,
            "external_userid": customer_id,
            "service_state": service_state,
        }
        try:
            resp = requests.post(url, json=payload, timeout=10).json()
            if resp.get("errcode") == 0:
                return True
            logger.error(f"Transfer service_state error: {resp}")
            return False
        except Exception as e:
            logger.error(f"Transfer service_state failed: {e}")
            return False

    def ensure_ai_service_state(self, open_kfid: str, customer_id: str) -> bool:
        """确保会话处于"由智能助手接待"(state=1)状态，否则尝试变更
        send_msg 仅在 state=0(未处理) 或 state=1(智能助手) 时可用
        """
        state = self.get_service_state(open_kfid, customer_id)
        logger.info(f"会话状态: service_state={state}, "
                     f"customer={customer_id}, kf={open_kfid}")

        if state == 1:
            return True  # 已是智能助手接待
        if state == 0:
            # 未处理 → 转为智能助手接待
            logger.info("会话未处理，转接给智能助手...")
            return self.transfer_service_state(open_kfid, customer_id, 1)
        if state in (2, 3):
            # 待接入池/人工接待 → 尝试转回智能助手
            logger.info(f"会话处于 state={state}，尝试转接给智能助手...")
            return self.transfer_service_state(open_kfid, customer_id, 1)
        if state == 4:
            logger.warning("会话已结束，需客户重新发消息才能回复")
            return False
        logger.warning(f"未知会话状态: {state}")
        return False

    def send_customer_text_message(self, open_kfid: str, customer_id: str,
                                    content: str, msgid: str = "") -> bool:
        """
        发送客服文本消息给外部微信用户
        POST cgi-bin/kf/send_msg
        注意: msgid 参数已移除（原 Go 项目不传 msgid，且 send_msg 的 msgid
        是去重ID而非客户消息ID，误传会导致问题）
        """
        try:
            token = self.get_access_token()
        except Exception as e:
            logger.error(f"Send customer msg: get_access_token failed: {e}")
            return False

        # 确保会话状态允许 API 发送消息（state=0 或 1）
        self.ensure_ai_service_state(open_kfid, customer_id)

        url = f"https://qyapi.weixin.qq.com/cgi-bin/kf/send_msg?access_token={token}"

        chunks = _split_long_text(content, 850)
        for chunk in chunks:
            payload = {
                "touser": customer_id,
                "open_kfid": open_kfid,
                "msgtype": "text",
                "text": {"content": chunk},
            }
            try:
                resp = requests.post(url, json=payload, timeout=10).json()
                if resp.get("errcode") != 0:
                    logger.error(f"Send customer msg error: {resp}")
                    return False
            except Exception as e:
                logger.error(f"Send customer msg failed: {e}")
                return False
        return True

    def send_customer_image_message(self, open_kfid: str, customer_id: str,
                                     media_id: str) -> bool:
        """发送客服图片消息"""
        token = self.get_access_token()
        url = f"https://qyapi.weixin.qq.com/cgi-bin/kf/send_msg?access_token={token}"
        payload = {
            "touser": customer_id,
            "open_kfid": open_kfid,
            "msgtype": "image",
            "image": {"media_id": media_id},
        }
        try:
            resp = requests.post(url, json=payload, timeout=10).json()
            return resp.get("errcode") == 0
        except Exception as e:
            logger.error(f"Send customer image failed: {e}")
            return False


def _split_long_text(text: str, max_len: int = 850) -> list:
    """长文本分割"""
    if len(text) <= max_len:
        return [text]
    chunks = []
    while len(text) > max_len:
        # 尽量在换行处分割
        split_pos = text.rfind("\n", 0, max_len)
        if split_pos < max_len // 2:
            split_pos = max_len
        chunks.append(text[:split_pos])
        text = text[split_pos:].lstrip("\n")
    if text:
        chunks.append(text)
    return chunks


# ── 全局 WeComClient 单例 + 客服消息游标缓存 ──

_wecom_client = None       # type: WeComClient | None
_customer_cursors = {}      # type: dict[str, str]  open_kfid -> cursor


def get_wecom_client():
    """获取 WeComClient 实例，配置不完整时返回 None"""
    global _wecom_client
    if _wecom_client:
        return _wecom_client

    corp_id = Config.WECOM_CORP_ID
    agent_secret = Config.WECOM_AGENT_SECRET
    if not corp_id or not agent_secret:
        logger.warning("企业微信配置不完整，无法创建客户端")
        return None

    _wecom_client = WeComClient()
    return _wecom_client


def reset_wecom_client():
    """重置 WeComClient（配置变更后调用）"""
    global _wecom_client
    _wecom_client = None


def get_or_create_crypto():
    """获取加解密实例"""
    try:
        return WXBizMsgCrypt(
            Config.WECOM_TOKEN,
            Config.WECOM_ENCODING_AES_KEY,
            Config.WECOM_CORP_ID,
        )
    except Exception as e:
        logger.error(f"创建加解密实例失败: {e}")
        return None


# ============ 企业微信回调路由 ============

def _dump_config_diagnostics():
    """诊断配置读取链路，返回诊断字符串"""
    from models import SystemConfig
    lines = []
    # 逐层读取
    env_token = __import__("os").getenv("WECOM_TOKEN")
    lines.append(f"os.getenv(WECOM_TOKEN)={repr(env_token)}")
    try:
        db_token = SystemConfig.get_db_value("wecom_token")
        db_token_len = len(db_token) if db_token else 0
        lines.append(f"DB.token={repr(db_token[:10]) if db_token else 'EMPTY'} len={db_token_len}")
    except Exception as e:
        lines.append(f"DB read error: {e}")
    return " | ".join(lines)


@wecom_bp.route("/", methods=["GET"])
@wecom_bp.route("/api/wecom/callback", methods=["GET"])
def wecom_verify():
    """企业微信 URL 验证"""
    msg_signature = request.args.get("msg_signature", "")
    timestamp = request.args.get("timestamp", "")
    nonce = request.args.get("nonce", "")
    echostr = request.args.get("echostr", "")

    diag = _dump_config_diagnostics()
    logger.info(f"[WeCom Verify] msg_signature={msg_signature[:10]}... "
                 f"token_len={len(Config.WECOM_TOKEN)} "
                 f"aes_key_len={len(Config.WECOM_ENCODING_AES_KEY)} "
                 f"corp_id={Config.WECOM_CORP_ID[:10] if Config.WECOM_CORP_ID else 'EMPTY'}... "
                 f"DIAG: [{diag}]")

    if not Config.WECOM_TOKEN or not Config.WECOM_ENCODING_AES_KEY or not Config.WECOM_CORP_ID:
        logger.error(f"[WeCom Verify] 配置不完整，诊断: [{diag}]")
        return f"配置不完整（{diag}）", 500

    try:
        wxcpt = WXBizMsgCrypt(
            Config.WECOM_TOKEN,
            Config.WECOM_ENCODING_AES_KEY,
            Config.WECOM_CORP_ID,
        )
        ret, echo_str = wxcpt.verify_signature(msg_signature, timestamp, nonce, echostr)
        if ret != 0:
            logger.error(f"[WeCom Verify] 签名验证失败: ret={ret}")
            return "verify failed", 403
        logger.info(f"[WeCom Verify] 成功，返回明文 echostr")
        return echo_str
    except Exception as e:
        logger.error(f"[WeCom Verify] 异常: {e}", exc_info=True)
        return f"error: {e}", 500


@wecom_bp.route("/", methods=["POST"])
@wecom_bp.route("/api/wecom/callback", methods=["POST"])
def wecom_callback():
    """企业微信消息回调 - 统一处理应用消息 + 客服消息事件"""
    msg_signature = request.args.get("msg_signature", "")
    timestamp = request.args.get("timestamp", "")
    nonce = request.args.get("nonce", "")
    raw_data = request.data.decode("utf-8")

    try:
        wxcpt = WXBizMsgCrypt(
            Config.WECOM_TOKEN,
            Config.WECOM_ENCODING_AES_KEY,
            Config.WECOM_CORP_ID,
        )
        ret, decrypted_xml = wxcpt.decrypt_msg(msg_signature, timestamp, nonce, raw_data)
        if ret != 0:
            logger.error(f"Decrypt fail: ret={ret}")
            return "decrypt failed", 200

        # 解析 XML 消息
        msg_dict = xmltodict.parse(decrypted_xml)
        xml_data = msg_dict.get("xml", {})
        msg_type = xml_data.get("MsgType", "")
        event = xml_data.get("Event", "")

        logger.info(f"Receive msg: type={msg_type}, event={event}, "
                     f"from={xml_data.get('FromUserName', '')}, "
                     f"to={xml_data.get('ToUserName', '')}")

        # ── 客服消息事件 ──
        if msg_type == "event" and event == "kf_msg_or_event":
            _handle_customer_event(xml_data)
            return ""

        # ── 应用消息（内部成员）─ 被动回复模式 ──
        from msg_handler import handle_wecom_message
        reply_content = handle_wecom_message(
            msg_type=msg_type,
            from_user=xml_data.get("FromUserName", ""),
            to_user=xml_data.get("ToUserName", ""),
            content=xml_data.get("Content", ""),
            xml_data=xml_data,
        )

        if not reply_content:
            return ""

        # 加密回复
        reply_xml = f"""<xml>
<ToUserName><![CDATA[{xml_data.get('FromUserName', '')}]]></ToUserName>
<FromUserName><![CDATA[{xml_data.get('ToUserName', '')}]]></FromUserName>
<CreateTime>{int(time.time())}</CreateTime>
<MsgType><![CDATA[text]]></MsgType>
<Content><![CDATA[{reply_content}]]></Content>
</xml>"""

        encrypted = wxcpt.encrypt_msg(reply_xml, nonce, str(int(time.time())))
        return Response(encrypted, content_type="application/xml")

    except Exception as e:
        logger.error(f"Callback error: {e}")
        return "success"  # 返回 success 避免企业微信重试


# ── 客服消息回调处理 ──

def _handle_customer_event(xml_data: dict):
    """
    处理企业微信客服消息事件（对应原项目 DealUserLastMessageByToken）
    1. 从事件中提取 OpenKfID 和 Token
    2. 用游标 + Token 拉取未读消息（Token 关联会话，避免 send_msg 报 95018）
    3. 逐条在后台线程中处理并回复（避免阻塞企业微信回调）
    """
    open_kfid = xml_data.get("OpenKfId", "")
    msg_token = xml_data.get("Token", "")  # 回调事件携带的 Token，传给 sync_msg
    if not open_kfid:
        logger.warning("客服事件中缺少 OpenKfId")
        return

    client = get_wecom_client()
    if not client:
        logger.error("WeComClient 不可用，无法处理客服消息")
        return

    # 获取上次游标
    cursor = _customer_cursors.get(open_kfid, "")
    resp = client.sync_customer_messages(open_kfid, cursor, msg_token=msg_token)

    if resp.get("errcode") != 0:
        logger.error(f"同步客服消息失败: {resp}")
        return

    # 更新游标
    next_cursor = resp.get("next_cursor", "")
    if next_cursor:
        _customer_cursors[open_kfid] = next_cursor

    msg_list = resp.get("msg_list", [])
    has_more = resp.get("has_more", 0)

    logger.info(f"拉取到 {len(msg_list)} 条客服消息，has_more={has_more}")

    # 只处理最近 120 秒内的消息，Origin=3（客户消息）
    now_ts = int(time.time())
    fresh_msgs = []
    skipped_old = 0
    skipped_sys = 0

    for msg in msg_list:
        send_time = int(msg.get("send_time", 0))
        origin = int(msg.get("origin", 0))
        # 过滤：只处理客户发送的消息（origin=3），跳过系统消息
        if origin != 3:
            skipped_sys += 1
            continue
        # 过滤：只处理最近消息，避免旧会话
        if now_ts - send_time > 120:
            skipped_old += 1
            continue
        fresh_msgs.append(msg)

    if skipped_old > 0:
        logger.info(f"跳过了 {skipped_old} 条超时旧消息")
    if skipped_sys > 0:
        logger.info(f"跳过了 {skipped_sys} 条系统/非客户消息")
    if fresh_msgs:
        logger.info(f"准备处理 {len(fresh_msgs)} 条有效消息（后台线程）")

    # 获取 Flask app 实例，供后台线程推送应用上下文
    try:
        flask_app = current_app._get_current_object()  # type: ignore[union-attr]
    except RuntimeError:
        flask_app = None

    # 在后台线程中处理每条消息，避免阻塞企业微信回调（AI 调用可能耗时较长）
    for msg in fresh_msgs:
        thread = threading.Thread(
            target=_safe_process_customer_message,
            args=(flask_app, client, open_kfid, msg),
            daemon=True,
        )
        thread.start()

    # 如果还有更多，继续拉取（但不递归处理旧消息）
    if has_more == 1:
        next_cursor = resp.get("next_cursor", "")
        if next_cursor:
            _customer_cursors[open_kfid] = next_cursor


def _safe_process_customer_message(flask_app, client, open_kfid: str, msg: dict):
    """在后台线程中安全处理客服消息，捕获所有异常并推送应用上下文"""
    if flask_app is None:
        logger.error("Flask app 不可用，无法在后台线程处理客服消息")
        return
    with flask_app.app_context():
        try:
            _process_single_customer_message(client, open_kfid, msg)
        except Exception as e:
            logger.error(f"处理客服消息异常: {e}", exc_info=True)


def _process_single_customer_message(client, open_kfid: str, msg: dict):
    """
    处理单条客服消息：
    - 提取用户ID、消息类型、内容
    - 调用 AI 获取回复
    - 通过客服 API 发送回复
    """
    from msg_handler import handle_customer_message

    customer_id = msg.get("external_userid", "")
    msgtype = msg.get("msgtype", "text")
    msgid = msg.get("msgid", "")

    # 提取消息内容
    content = ""
    if msgtype == "text":
        content = msg.get("text", {}).get("content", "")
    elif msgtype == "image":
        content = "[图片消息]"
    elif msgtype == "voice":
        content = "[语音消息]"
    elif msgtype == "file":
        content = "[文件消息]"

    if not customer_id or not content:
        return

    logger.info(f"Processing customer msg: kf={open_kfid}, "
                 f"customer={customer_id}, msgtype={msgtype}, "
                 f"content={content[:50]}")

    # 获取 AI 回复
    try:
        reply = handle_customer_message(
            open_kfid=open_kfid,
            customer_id=customer_id,
            msgtype=msgtype,
            content=content,
            msgid=msgid,
        )
    except Exception as e:
        logger.error(f"获取AI回复异常: {e}", exc_info=True)
        reply = "抱歉，AI服务暂时不可用，请稍后再试。"

    if not reply:
        logger.warning("AI回复为空，跳过发送")
        return

    logger.info(f"AI回复内容: {reply[:100]}")

    # 发送回复
    try:
        success = client.send_customer_text_message(open_kfid, customer_id, reply, msgid)
        if success:
            logger.info(f"已回复客服消息: {reply[:50]}")
        else:
            logger.error("回复客服消息失败: send_customer_text_message 返回 False")
    except Exception as e:
        logger.error(f"发送客服回复异常: {e}", exc_info=True)
