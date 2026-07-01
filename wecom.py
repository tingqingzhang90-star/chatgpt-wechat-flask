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
from models import db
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

    def download_media(self, media_id: str) -> tuple:
        """下载临时素材（图片/语音/视频/文件）
        返回: (file_data: bytes, content_type: str) 或 (b"", "")
        """
        try:
            token = self.get_access_token()
        except Exception as e:
            logger.error(f"download_media: get_access_token failed: {e}")
            return b"", ""

        url = f"https://qyapi.weixin.qq.com/cgi-bin/media/get?access_token={token}&media_id={media_id}"
        try:
            resp = requests.get(url, timeout=30)
            content_type = resp.headers.get("Content-Type", "")

            # 如果返回JSON，说明是错误信息
            if "application/json" in content_type:
                err = resp.json()
                logger.error(f"Download media error: {err}")
                return b"", ""

            return resp.content, content_type
        except Exception as e:
            logger.error(f"Download media failed: {e}")
            return b"", ""

    def download_emoji(self, md5: str) -> bytes:
        """下载企业微信自定义表情包
        POST cgi-bin/kf/emoji
        返回表情图片的二进制数据(GIF/PNG)
        """
        try:
            token = self.get_access_token()
        except Exception as e:
            logger.error(f"download_emoji: get_access_token failed: {e}")
            return b""

        url = f"https://qyapi.weixin.qq.com/cgi-bin/kf/emoji?access_token={token}"
        payload = {"md5": md5}
        try:
            resp = requests.post(url, json=payload, timeout=30)
            content_type = resp.headers.get("Content-Type", "")

            # 如果返回JSON，说明是错误信息
            if "application/json" in content_type:
                err = resp.json()
                logger.error(f"Download emoji error: {err}")
                return b""

            return resp.content
        except Exception as e:
            logger.error(f"Download emoji failed: {e}")
            return b""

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
        
        企业微信状态转换限制：
        - state=0 → 可转为 1,2,3
        - state=1 → 可转为 2,3
        - state=2 → 只能转为 3（接入人工），不能直接转回1
        - state=3 → 只能由接待人员操作转回1，API无法直接转换
        - state=4 → 已结束，需客户重新发消息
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
        
        if state == 2:
            # 待接入池：API限制只能转为3（接入人工），不能直接转回1
            # 不结束会话（end_service是破坏性操作，会让客户无法收到任何回复）
            logger.warning(f"会话处于待接入池(state=2)，无法转回AI，API无法发送消息 "
                           f"(customer={customer_id})")
            return False
        
        if state == 3:
            # 人工接待中：只能由接待人员操作转回AI，API无法强制转换
            logger.warning(f"会话处于人工接待中(state=3)，无法强制转回AI，需接待人员操作")
            return False
        
        if state == 4:
            logger.warning("会话已结束，需客户重新发消息才能回复")
            return False
        
        logger.warning(f"未知会话状态: {state}")
        return False

    def transfer_to_human(self, open_kfid: str, customer_id: str,
                           servicer_userid: str = "") -> bool:
        """转接给人工客服
        :param servicer_userid: 接待人员userid(逗号分隔)，为空则进入待接入池(state=2)
        """
        if servicer_userid:
            # 指定接待人员，state=3
            url = f"https://qyapi.weixin.qq.com/cgi-bin/kf/service_state/trans?access_token={self.get_access_token()}"
            payload = {
                "open_kfid": open_kfid,
                "external_userid": customer_id,
                "service_state": 3,
                "servicer_userid": servicer_userid.split(",")[0].strip(),  # 只能指定单人
            }
        else:
            # 进入待接入池，state=2
            url = f"https://qyapi.weixin.qq.com/cgi-bin/kf/service_state/trans?access_token={self.get_access_token()}"
            payload = {
                "open_kfid": open_kfid,
                "external_userid": customer_id,
                "service_state": 2,
            }

        try:
            resp = requests.post(url, json=payload, timeout=10).json()
            if resp.get("errcode") == 0:
                logger.info(f"已转人工: customer={customer_id}, "
                             f"servicer={servicer_userid or '待接入池'}")
                _set_human_transfer(open_kfid, customer_id, True)
                return True
            logger.error(f"转人工失败: {resp}")
            return False
        except Exception as e:
            logger.error(f"转人工异常: {e}")
            return False

    def end_service(self, open_kfid: str, customer_id: str) -> bool:
        """结束客服会话 state=4"""
        url = f"https://qyapi.weixin.qq.com/cgi-bin/kf/service_state/trans?access_token={self.get_access_token()}"
        payload = {
            "open_kfid": open_kfid,
            "external_userid": customer_id,
            "service_state": 4,
        }
        try:
            resp = requests.post(url, json=payload, timeout=10).json()
            if resp.get("errcode") == 0:
                _set_human_transfer(open_kfid, customer_id, False)
                return True
            logger.error(f"结束会话失败: {resp}")
            return False
        except Exception as e:
            logger.error(f"结束会话异常: {e}")
            return False

    def send_customer_text_message(self, open_kfid: str, customer_id: str,
                                    content: str, msgid: str = "",
                                    skip_state_check: bool = False) -> bool:
        """
        发送客服文本消息给外部微信用户
        POST cgi-bin/kf/send_msg
        注意: msgid 参数已移除（原 Go 项目不传 msgid，且 send_msg 的 msgid
        是去重ID而非客户消息ID，误传会导致问题）
        :param skip_state_check: 跳过会话状态检查（用于超时结束前的提示消息发送）
        """
        try:
            token = self.get_access_token()
        except Exception as e:
            logger.error(f"Send customer msg: get_access_token failed: {e}")
            return False

        # 确保会话状态允许 API 发送消息（state=0 或 1）
        # 如果返回 False，说明状态无效，无法发送消息
        if not skip_state_check:
            if not self.ensure_ai_service_state(open_kfid, customer_id):
                logger.error(f"Send customer msg failed: 会话状态无效，无法发送消息 "
                            f"(customer={customer_id}, kf={open_kfid})")
                return False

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
# 已转人工的会话集合: "open_kfid:customer_id" -> {"transferred_at": float, "last_activity": float}
# 转人工后AI不再自动回复，直到客户重新发消息触发AI接管或会话结束
# last_activity 用于超时检测：客户长时间无响应时自动结束会话
_human_transfer_sessions: dict = {}  # type: dict[str, dict]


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


# ── 转人工会话状态管理 ──

def _session_key(open_kfid: str, customer_id: str) -> str:
    return f"{open_kfid}:{customer_id}"


def _set_human_transfer(open_kfid: str, customer_id: str, transferred: bool):
    """标记/取消标记会话已转人工，同时记录转人工时间和最后活动时间"""
    key = _session_key(open_kfid, customer_id)
    if transferred:
        now = time.time()
        _human_transfer_sessions[key] = {
            "transferred_at": now,
            "last_activity": now,
        }
    else:
        _human_transfer_sessions.pop(key, None)


def _update_human_transfer_activity(open_kfid: str, customer_id: str):
    """更新转人工会话的最后活动时间（客户发消息时调用）"""
    key = _session_key(open_kfid, customer_id)
    if key in _human_transfer_sessions:
        _human_transfer_sessions[key]["last_activity"] = time.time()


def is_human_transfer_session(open_kfid: str, customer_id: str) -> bool:
    """判断会话是否已转人工（AI不应自动回复）"""
    return _session_key(open_kfid, customer_id) in _human_transfer_sessions


def clear_human_transfer(open_kfid: str, customer_id: str):
    """清除转人工状态（客户重新触发AI接管时调用）"""
    _set_human_transfer(open_kfid, customer_id, False)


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

    # 如果还有更多，立即继续拉取，避免等待下次微信回调（间隔可达20+s）
    while has_more == 1:
        cursor = _customer_cursors.get(open_kfid, "")
        resp = client.sync_customer_messages(open_kfid, cursor)
        if resp.get("errcode") != 0:
            logger.error(f"同步客服消息失败(has_more): {resp}")
            break
        next_cursor = resp.get("next_cursor", "")
        if next_cursor:
            _customer_cursors[open_kfid] = next_cursor
        msg_list = resp.get("msg_list", [])
        has_more = resp.get("has_more", 0)
        logger.info(f"继续拉取到 {len(msg_list)} 条客服消息，has_more={has_more}")

        # 过滤并处理
        fresh_msgs = []
        skipped_old = 0
        skipped_sys = 0
        for msg in msg_list:
            send_time = int(msg.get("send_time", 0))
            origin = int(msg.get("origin", 0))
            if origin != 3:
                skipped_sys += 1
                continue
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
            for msg in fresh_msgs:
                thread = threading.Thread(
                    target=_safe_process_customer_message,
                    args=(flask_app, client, open_kfid, msg),
                    daemon=True,
                )
                thread.start()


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
    - 存储消息到数据库（供网页客服端展示）
    - 检查是否被客服接管：接管则跳过AI
    - 调用 AI 获取回复并通过客服 API 发送
    """
    from msg_handler import handle_customer_message

    customer_id = msg.get("external_userid", "")
    msgtype = msg.get("msgtype", "text")
    msgid = msg.get("msgid", "")

    # 提取消息内容和媒体信息
    content = ""
    media_id = ""
    extra_json = ""
    if msgtype == "text":
        content = msg.get("text", {}).get("content", "")
    elif msgtype == "image":
        content = "[图片消息]"
        media_id = msg.get("image", {}).get("media_id", "")
    elif msgtype == "voice":
        content = "[语音消息]"
        media_id = msg.get("voice", {}).get("media_id", "")
    elif msgtype == "file":
        content = "[文件消息]"
        media_id = msg.get("file", {}).get("media_id", "")
        extra = msg.get("file", {})
        extra_json = json.dumps(extra)
    elif msgtype == "video":
        content = "[视频消息]"
        media_id = msg.get("video", {}).get("media_id", "")
    elif msgtype == "emoji":
        content = "[表情]"
        emoji_data = msg.get("emoji", {})
        extra_json = json.dumps(emoji_data)
    elif msgtype == "location":
        loc = msg.get("location", {})
        content = f"[位置] {loc.get('name', '')} {loc.get('address', '')}"
        extra_json = json.dumps(loc)
    elif msgtype == "link":
        link = msg.get("link", {})
        content = f"[链接] {link.get('title', '')}"
        extra_json = json.dumps(link)
    elif msgtype == "miniprogram":
        mp = msg.get("miniprogram", {})
        content = f"[小程序] {mp.get('title', '')}"
        extra_json = json.dumps(mp)

    if not customer_id:
        return

    # ── 存储消息到数据库（供网页客服端展示）──
    try:
        from models import KfMessage
        # 去重：检查msgid是否已存在
        if msgid:
            existing = KfMessage.query.filter_by(msgid=msgid).first()
            if existing:
                logger.info(f"消息已存在，跳过: msgid={msgid}")
                return
        kf_msg = KfMessage(
            open_kfid=open_kfid,
            customer_id=customer_id,
            msgid=msgid,
            direction="in",
            msgtype=msgtype,
            content=content,
            media_id=media_id,
            extra_json=extra_json,
        )
        db.session.add(kf_msg)
        db.session.commit()
        logger.info(f"已存储客户消息: id={kf_msg.id}, type={msgtype}, customer={customer_id}")
    except Exception as e:
        logger.error(f"存储客户消息失败: {e}")
        db.session.rollback()

    if not content:
        return

    logger.info(f"Processing customer msg: kf={open_kfid}, "
                 f"customer={customer_id}, msgtype={msgtype}, "
                 f"content={content[:50]}")

    # ── 检查会话是否已转人工（旧机制：state=2/3）──
    if is_human_transfer_session(open_kfid, customer_id):
        # 更新最后活动时间
        _update_human_transfer_activity(open_kfid, customer_id)
        
        # 客户发送 #ai 指令可重新切回AI接待
        if content.strip() in ("#ai", "#AI", "#机器人", "#取消人工"):
            clear_human_transfer(open_kfid, customer_id)
            
            current_state = client.get_service_state(open_kfid, customer_id)
            
            if current_state == 3:
                client.send_customer_text_message(
                    open_kfid, customer_id,
                    "⚠️ 当前由人工客服接待中，如需转回AI助手，请联系当前接待的客服人员操作。"
                )
                logger.warning(f"客户请求切回AI但处于人工接待中(state=3): {customer_id}")
                return
            
            if current_state == 2:
                client.end_service(open_kfid, customer_id)
                client.send_customer_text_message(
                    open_kfid, customer_id,
                    "✅ 已取消人工客服排队，请重新发送消息，AI助手将为您服务。"
                )
                logger.info(f"客户取消排队，会话已结束: {customer_id}")
                return
            
            if current_state == 0 or not client.transfer_service_state(open_kfid, customer_id, 1):
                pass
            
            client.send_customer_text_message(
                open_kfid, customer_id,
                "✅ 已切换为AI助手接待，请问有什么可以帮您？"
            )
            logger.info(f"客户请求切回AI: {customer_id}")
            return
        logger.info(f"会话已转人工，跳过AI回复: {customer_id}")
        return

    # ── 检查是否被网页客服接管（新机制：state保持1，客服通过网页回复）──
    try:
        from blueprints.kefu_bp import is_agent_handling
        if is_agent_handling(open_kfid, customer_id):
            logger.info(f"会话已被客服接管，跳过AI回复: {customer_id}")
            return
    except Exception:
        pass

    # ── 获取 AI 回复 ──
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
            # 存储AI回复到数据库
            try:
                from models import KfMessage as KFMsg
                ai_msg = KFMsg(
                    open_kfid=open_kfid,
                    customer_id=customer_id,
                    direction="out",
                    msgtype="text",
                    content=reply,
                    is_ai_reply=True,
                )
                db.session.add(ai_msg)
                db.session.commit()
            except Exception as e:
                logger.error(f"存储AI回复失败: {e}")
                db.session.rollback()
        else:
            logger.error("回复客服消息失败: send_customer_text_message 返回 False")
    except Exception as e:
        logger.error(f"发送客服回复异常: {e}", exc_info=True)


# ── 超时会话自动结束 ──

_session_checker_started = False
_session_checker_lock = threading.Lock()


def start_session_timeout_checker(flask_app=None):
    """启动超时会话检查后台线程（全局只启动一次）"""
    global _session_checker_started
    with _session_checker_lock:
        if _session_checker_started:
            return
        _session_checker_started = True

    thread = threading.Thread(
        target=_session_timeout_checker_loop,
        args=(flask_app,),
        daemon=True,
        name="session-timeout-checker",
    )
    thread.start()
    logger.info("超时会话检查后台线程已启动")


def _session_timeout_checker_loop(flask_app):
    """超时会话检查主循环"""
    while True:
        try:
            check_interval = Config.SESSION_TIMEOUT_CHECK_SECONDS
        except Exception:
            check_interval = 60
        time.sleep(check_interval)
        try:
            if flask_app:
                with flask_app.app_context():
                    _check_and_end_idle_sessions()
            else:
                _check_and_end_idle_sessions()
        except Exception as e:
            logger.error(f"超时会话检查异常: {e}", exc_info=True)


def _check_and_end_idle_sessions():
    """检查所有转人工会话，结束超时未活动的会话"""
    try:
        timeout_minutes = Config.SESSION_IDLE_TIMEOUT_MINUTES
    except Exception:
        timeout_minutes = 30
    timeout_seconds = timeout_minutes * 60
    now = time.time()

    # 复制键列表，避免迭代时修改
    keys_snapshot = list(_human_transfer_sessions.keys())
    if not keys_snapshot:
        return

    client = get_wecom_client()
    if not client:
        return

    ended_count = 0
    for key in keys_snapshot:
        session_info = _human_transfer_sessions.get(key)
        if not session_info:
            continue
        last_activity = session_info.get("last_activity", 0)
        idle_duration = now - last_activity
        if idle_duration < timeout_seconds:
            continue

        # 解析 open_kfid 和 customer_id
        parts = key.split(":", 1)
        if len(parts) != 2:
            continue
        open_kfid, customer_id = parts[0], parts[1]

        idle_minutes = int(idle_duration / 60)
        logger.info(f"会话超时未活动，自动结束: customer={customer_id}, "
                    f"kf={open_kfid}, idle={idle_minutes}分钟")

        # 先给客户发提示消息（跳过状态检查，因为可能处于state=2/3）
        try:
            client.send_customer_text_message(
                open_kfid, customer_id,
                f"您已 {idle_minutes} 分钟未回复，本次会话已自动结束。"
                f"如需继续咨询，请重新发送消息，AI助手将为您服务。",
                skip_state_check=True,
            )
        except Exception as e:
            logger.error(f"发送超时提示消息失败: {e}")

        # 调用API结束会话（state=4）
        client.end_service(open_kfid, customer_id)
        ended_count += 1

    if ended_count > 0:
        logger.info(f"本次共自动结束 {ended_count} 个超时会话")
