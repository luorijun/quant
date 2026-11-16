"""鉴权层：口令散列 + HS256 JWT。零第三方依赖。

设计约束：

* 口令用 ``hashlib.pbkdf2_hmac('sha256', ...)`` 加盐迭代（不引入 bcrypt/argon2）。
* JWT 手写 HS256（``hmac`` + ``hashlib`` + ``base64``），不引入 PyJWT。
* 签名密钥来自 ``QUANT_JWT_SECRET``；未配置时在缓存目录生成并持久化一份，
  保证重启后已签发的令牌仍然有效。
* 令牌载荷带 ``tv``（token_version）：改密后用户表里的版本 +1，旧令牌立即失效。
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import time
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

__all__ = [
    "hash_password",
    "verify_password",
    "issue_token",
    "decode_token",
    "token_secret",
    "AuthError",
]

_PBKDF2_ITERATIONS = 120_000
_ALGO = "HS256"


class AuthError(Exception):
    """鉴权失败（携带机器可读 code）。"""

    def __init__(self, code: str, message: str = "") -> None:
        super().__init__(message or code)
        self.code = code
        self.message = message or code


# ==========================================
# 口令
# ==========================================
def _b64e(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _b64d(text: str) -> bytes:
    padding = "=" * (-len(text) % 4)
    return base64.urlsafe_b64decode(text + padding)


def hash_password(password: str, iterations: int = _PBKDF2_ITERATIONS) -> str:
    """返回 ``pbkdf2_sha256$iterations$salt$hash`` 形式的口令摘要。"""
    if not isinstance(password, str) or len(password) < 6:
        raise ValueError("密码至少 6 位")
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    return f"pbkdf2_sha256${iterations}${_b64e(salt)}${_b64e(digest)}"


def verify_password(password: str, stored: Optional[str]) -> bool:
    """恒定时间校验口令。任何格式异常都返回 False，不抛错。"""
    if not stored or not isinstance(password, str):
        return False
    try:
        algo, iter_text, salt_text, hash_text = stored.split("$", 3)
        if algo != "pbkdf2_sha256":
            return False
        iterations = int(iter_text)
        salt = _b64d(salt_text)
        expected = _b64d(hash_text)
    except (ValueError, TypeError):
        return False
    actual = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    return hmac.compare_digest(actual, expected)


# ==========================================
# JWT (HS256)
# ==========================================
def _secret_file() -> Path:
    cache_dir = os.environ.get("QUANT_CACHE_DIR", "").strip() or r"D:\ai\cache"
    return Path(cache_dir) / "jwt_secret.key"


def token_secret() -> bytes:
    """签名密钥：优先环境变量，否则在缓存目录生成一次并持久化。"""
    env = os.environ.get("QUANT_JWT_SECRET", "").strip()
    if env:
        return env.encode("utf-8")
    path = _secret_file()
    if path.exists():
        value = path.read_text(encoding="utf-8").strip()
        if value:
            return value.encode("utf-8")
    path.parent.mkdir(parents=True, exist_ok=True)
    value = secrets.token_hex(32)
    path.write_text(value, encoding="utf-8")
    try:
        path.chmod(0o600)
    except OSError:  # pragma: no cover - Windows 上权限模型不同
        pass
    return value.encode("utf-8")


def _sign(message: bytes, secret: bytes) -> str:
    return _b64e(hmac.new(secret, message, hashlib.sha256).digest())


def issue_token(
    user_id: int,
    username: str,
    role: str = "user",
    token_version: int = 1,
    ttl_seconds: int = 7 * 24 * 3600,
    secret: Optional[bytes] = None,
) -> str:
    """签发 HS256 JWT。"""
    key = secret or token_secret()
    issued = int(time.time())
    header = {"alg": _ALGO, "typ": "JWT"}
    payload = {
        "sub": str(user_id),
        "username": username,
        "role": role,
        "tv": int(token_version),
        "iat": issued,
        "exp": issued + int(ttl_seconds),
    }
    segments = [
        _b64e(json.dumps(header, separators=(",", ":"), sort_keys=True).encode("utf-8")),
        _b64e(json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")),
    ]
    signing_input = ".".join(segments).encode("ascii")
    segments.append(_sign(signing_input, key))
    return ".".join(segments)


def decode_token(token: str, secret: Optional[bytes] = None) -> Dict[str, Any]:
    """校验并解出 JWT 载荷。失败抛 :class:`AuthError`。"""
    if not token or not isinstance(token, str):
        raise AuthError("invalid_token", "令牌为空")
    parts = token.split(".")
    if len(parts) != 3:
        raise AuthError("invalid_token", "令牌格式错误")
    header_b64, payload_b64, signature = parts
    key = secret or token_secret()
    expected = _sign(f"{header_b64}.{payload_b64}".encode("ascii"), key)
    if not hmac.compare_digest(expected, signature):
        raise AuthError("invalid_token", "令牌签名无效")
    try:
        payload = json.loads(_b64d(payload_b64).decode("utf-8"))
    except Exception:
        raise AuthError("invalid_token", "令牌载荷无法解析")
    exp = payload.get("exp")
    if isinstance(exp, (int, float)) and time.time() > float(exp):
        raise AuthError("token_expired", "令牌已过期")
    return payload


def bearer_from_header(header_value: Optional[str]) -> Optional[str]:
    """从 ``Authorization: Bearer xxx`` 里取出令牌。"""
    if not header_value:
        return None
    parts = header_value.split(None, 1)
    if len(parts) != 2 or parts[0].lower() != "bearer":
        return None
    token = parts[1].strip()
    return token or None


def login(
    username: str,
    password: str,
    token_ttl_seconds: int = 7 * 24 * 3600,
) -> Tuple[Dict[str, Any], str]:
    """校验口令并签发令牌。返回 (用户行, 令牌)。"""
    from . import storage

    user = storage.get_user_by_username(username)
    if not user or not verify_password(password, user.get("password_hash")):
        raise AuthError("invalid_credentials", "用户名或密码错误")
    storage.touch_login(int(user["id"]))
    token = issue_token(
        user_id=int(user["id"]),
        username=str(user["username"]),
        role=str(user.get("role") or "user"),
        token_version=int(user.get("token_version") or 1),
        ttl_seconds=token_ttl_seconds,
    )
    return user, token
