"""Encryption at rest for Garmin tokens and per-user credentials."""

from cryptography.fernet import Fernet, MultiFernet
from pydantic import SecretStr


class Encryptor:
    """The first key encrypts; every key decrypts, so keys can be rotated."""

    def __init__(self, keys: SecretStr) -> None:
        parts = [key.strip() for key in keys.get_secret_value().split(",") if key.strip()]
        if not parts:
            raise ValueError("ENCRYPTION_KEYS must contain at least one key")
        self._fernet = MultiFernet([Fernet(part) for part in parts])

    def encrypt(self, plaintext: str) -> str:
        return self._fernet.encrypt(plaintext.encode()).decode()

    def decrypt(self, ciphertext: str) -> str:
        return self._fernet.decrypt(ciphertext.encode()).decode()
