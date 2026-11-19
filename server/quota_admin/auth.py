"""按应用逐次校验数据库密钥摘要及 iframe 来源，不维护登录会话。"""

import hashlib
import hmac
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

from server.quota_admin.models import AdminError


@dataclass(frozen=True)
class Principal:
    """鉴权通过的应用身份及其允许嵌入来源，统一使用管理权限。"""

    username: str
    role: str = "admin"
    frame_origins: tuple[str, ...] = ()


class Auth:
    """通过数据库读取器验证密钥，轮换与禁用在下次请求立即生效。"""

    def __init__(self, lookup: Callable[[str], Any]) -> None:
        self.lookup = lookup

    def resolve(self, app_id: str, api_key: str) -> Principal | None:
        """校验完整凭证与数据库来源，身份只来自应用标识而非客户端操作人。"""
        if (not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", app_id)
                or not 32 <= len(api_key) <= 256
                or any(ord(c) < 33 or ord(c) > 126 for c in api_key)):
            return None
        config = self.lookup(app_id)
        if config is None:
            return None
        try:
            # 通用表可以保存任意 JSON；接入分组必须满足自身结构，缺字段时拒绝接入。
            if not isinstance(config, dict):
                raise TypeError
            stored = config["api_key_hash"]
            if not isinstance(stored, str) or not re.fullmatch(r"[0-9a-f]{64}", stored):
                raise ValueError
            digest = hashlib.sha256(api_key.encode()).hexdigest()
            if not hmac.compare_digest(stored, digest):
                return None
            origins = config["frame_origins"]
            if not isinstance(origins, list) or len(origins) > 32:
                raise ValueError
            for origin in origins:
                if (not isinstance(origin, str) or not re.fullmatch(
                    r"https?://(?:[A-Za-z0-9.-]+|\[[0-9a-fA-F:]+\])(?::[0-9]+)?", origin,
                )):
                    raise ValueError
                parsed = urlsplit(origin)
                if not parsed.hostname or (parsed.port is not None and not 1 <= parsed.port <= 65535):
                    raise ValueError
        except (ValueError, TypeError, KeyError):
            # 配置错误拒绝接入，禁止把数据库值直接拼入 CSP 或回显凭证。
            raise AdminError("access_config_invalid", "接入配置无效，请管理员核对数据库", 503) from None
        return Principal(app_id, frame_origins=tuple(origins))
