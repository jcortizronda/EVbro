"""Encryption of secrets at rest with AES-256-GCM.

What it protects: the Ebro account password and PIN, its tokens and the notification channel
data, which live in the database. A PostgreSQL dump (backup, stolen disk, SQL injection) is not
enough to read them: the key is missing, and it lives outside the DB.

Where the key is, in order of preference:
  1. `ENCRYPTION_KEY` (environment variable): the key is outside ALL volumes.
  2. `DATA_DIR/secret.key` (generated automatically the first time, mode 0600): in the data
     volume, which is not PostgreSQL's. It protects against a DB dump, but not against
     someone who can also read the data volume.

Format: `enc:v1:` + base64url(nonce[12] + tag[16] + ciphertext). The `context` (e.g.
`ebro_accounts.pin`) goes in as authenticated data: a value encrypted for one field cannot be
copied to another. A value without the prefix is taken as legacy plain text (from before
encryption) and returned as is until the startup migration encrypts it.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import logging
import os
import secrets
import threading

from Crypto.Cipher import AES
from Crypto.Hash import SHA256
from Crypto.Protocol.KDF import HKDF

from app.config import get_data_dir, settings

_LOGGER = logging.getLogger("app.security.crypto")

PREFIX = "enc:v1:"
KEY_FILENAME = "secret.key"
RETIRED_KEY_SUFFIX = ".retired-"     # secret.key.retired-<time>: the old key file a rotation took out of use (db/key_rotation.py)
MIN_KEY_CHARS = 16
_NONCE_LEN = 12
_TAG_LEN = 16

_key: bytes | None = None
_key_lock = threading.Lock()


class DecryptionError(Exception):
    """The value could not be decrypted: a different key from the one that encrypted it, or corrupt data."""


SALT = b"evbro-secrets-v1"                                 # changing it needs a data migration like 0019


def _derive(master: str, salt: bytes = SALT) -> bytes:
    return HKDF(master.encode("utf-8"), 32, salt, SHA256, context=b"field-encryption")


def derive_key(master: str) -> bytes:
    """The field and file key for a master secret (what ENCRYPTION_KEY would give), for a key rotation (db/key_rotation.py)."""
    return _derive(master)


def master_secret() -> str:
    """The configured master secret (ENCRYPTION_KEY or the key file), for one-off key rotations."""
    env = (settings.ENCRYPTION_KEY or "").strip()
    return env or _read_or_create_key_file(os.path.join(get_data_dir(), KEY_FILENAME))


def derive_with_salt(salt: bytes) -> bytes:
    return _derive(master_secret(), salt)


def _read_or_create_key_file(path: str) -> str:
    folder = os.path.dirname(path)
    os.makedirs(folder, mode=0o700, exist_ok=True)
    retired = sorted(n for n in os.listdir(folder) if n.startswith(KEY_FILENAME + RETIRED_KEY_SUFFIX))
    if retired and not os.path.exists(path):
        # The key was rotated to ENCRYPTION_KEY and that line is gone: a new random key would leave everything unreadable and encrypt
        # whatever comes next with a key nobody has. Refuse instead
        raise RuntimeError(f"Falta ENCRYPTION_KEY: la clave de cifrado se cambió y {KEY_FILENAME} se retiró ({retired[-1]}). Pon en .env la "
                           "línea ENCRYPTION_KEY de esa rotación; no se crea una clave nueva.")
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        with open(path, encoding="utf-8") as fh:
            return fh.read().strip()
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        value = secrets.token_urlsafe(48)
        fh.write(value)
    _LOGGER.warning(
        "Encryption key generated at %s. Back this file up (or set ENCRYPTION_KEY): "
        "without it the stored credentials cannot be read.", path, extra={"telemetry": False})
    return value


def get_key() -> bytes:
    global _key
    if _key is not None:
        return _key
    with _key_lock:
        if _key is None:
            env = (settings.ENCRYPTION_KEY or "").strip()
            if env:
                if len(env) < MIN_KEY_CHARS:
                    raise RuntimeError(
                        f"ENCRYPTION_KEY demasiado corta (mínimo {MIN_KEY_CHARS} caracteres). "
                        "Genera una con: openssl rand -base64 32")
                _key = _derive(env)
            else:
                file_value = _read_or_create_key_file(os.path.join(get_data_dir(), KEY_FILENAME))
                if not file_value:
                    raise RuntimeError(f"El archivo {KEY_FILENAME} está vacío; bórralo para generar uno nuevo.")
                _key = _derive(file_value)
    return _key


def reset_key_cache() -> None:
    """Forgets the in-memory key (tests change the configuration between cases)."""
    global _key
    with _key_lock:
        _key = None


BLIND_INDEX_SALT = b"evbro-blind-index-v1"


def blind_index_key(context: str, key: bytes | None = None) -> bytes:
    """The key of the blind index of one column: derived from the field key (itself derived from ENCRYPTION_KEY) for that column
    and that purpose only, so it is never the encryption key and an index of one column says nothing about another's."""
    return HKDF(key or get_key(), 32, BLIND_INDEX_SALT, SHA256, context=b"blind-index:" + context.encode("utf-8"))


def blind_index(value: str, context: str, key: bytes | None = None) -> str:
    """HMAC-SHA256 (hex, 64 characters) of an already normalised value: equal values give equal indexes, so an encrypted column can
    still be looked up and kept unique, while the index alone does not give the value back without the key. It depends on the key:
    a key rotation recomputes it (db/key_rotation.py)."""
    return hmac.new(blind_index_key(context, key), value.encode("utf-8"), hashlib.sha256).hexdigest()


def is_encrypted(value: str) -> bool:
    return isinstance(value, str) and value.startswith(PREFIX)


def encrypt(plaintext: str, context: str = "", key: bytes | None = None) -> str:
    nonce = os.urandom(_NONCE_LEN)
    cipher = AES.new(key or get_key(), AES.MODE_GCM, nonce=nonce, mac_len=_TAG_LEN)
    cipher.update(context.encode("utf-8"))
    ciphertext, tag = cipher.encrypt_and_digest(plaintext.encode("utf-8"))
    return PREFIX + base64.urlsafe_b64encode(nonce + tag + ciphertext).decode("ascii")


def decrypt(value: str, context: str = "", key: bytes | None = None) -> str:
    """Decrypts `value`. Without the prefix it is legacy plain text and is returned unchanged."""
    if not is_encrypted(value):
        return value
    try:
        raw = base64.urlsafe_b64decode(value[len(PREFIX):].encode("ascii"))
        nonce, tag, ciphertext = raw[:_NONCE_LEN], raw[_NONCE_LEN:_NONCE_LEN + _TAG_LEN], raw[_NONCE_LEN + _TAG_LEN:]
        cipher = AES.new(key or get_key(), AES.MODE_GCM, nonce=nonce, mac_len=_TAG_LEN)
        cipher.update(context.encode("utf-8"))
        return cipher.decrypt_and_verify(ciphertext, tag).decode("utf-8")
    except (ValueError, KeyError) as exc:
        raise DecryptionError(f"No se pudo descifrar el campo '{context}'") from exc
