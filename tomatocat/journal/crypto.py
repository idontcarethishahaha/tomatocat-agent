"""手账加密工具：scrypt 派生密钥 + AES-GCM 认证加密。

主密码只在解锁时短暂参与派生，明文密码不落盘；config.json 里只有盐值
和一段用派生密钥加密的固定校验文本（verifier），用来判断密码是否正确。
"""

from __future__ import annotations

import os

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

SALT_BYTES = 16
KEY_BYTES = 32
NONCE_BYTES = 12
VERIFIER_TEXT = b"tomatocat-journal-v1"

# scrypt 参数：约 16MB 内存、单次百毫秒级，桌面端解锁无感
_SCRYPT_N = 2**14
_SCRYPT_R = 8
_SCRYPT_P = 1


class JournalCryptoError(ValueError):
    """密码错误或密文被篡改。"""


def new_salt() -> bytes:
    return os.urandom(SALT_BYTES)


def derive_key(password: str, salt: bytes) -> bytes:
    if not password:
        raise JournalCryptoError("密码不能为空")
    if not salt:
        raise JournalCryptoError("缺少盐值")
    kdf = Scrypt(salt=salt, length=KEY_BYTES, n=_SCRYPT_N, r=_SCRYPT_R, p=_SCRYPT_P)
    return kdf.derive(password.encode("utf-8"))


def encrypt(key: bytes, plaintext: bytes) -> bytes:
    nonce = os.urandom(NONCE_BYTES)
    return nonce + AESGCM(key).encrypt(nonce, plaintext, None)


def decrypt(key: bytes, blob: bytes) -> bytes:
    if len(blob) <= NONCE_BYTES:
        raise JournalCryptoError("密文格式不正确")
    nonce, payload = blob[:NONCE_BYTES], blob[NONCE_BYTES:]
    try:
        return AESGCM(key).decrypt(nonce, payload, None)
    except InvalidTag as exc:
        raise JournalCryptoError("密码不正确或内容已被篡改") from exc


def make_verifier(key: bytes) -> bytes:
    return encrypt(key, VERIFIER_TEXT)


def check_verifier(key: bytes, verifier: bytes) -> bool:
    try:
        return decrypt(key, verifier) == VERIFIER_TEXT
    except JournalCryptoError:
        return False
