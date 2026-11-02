from cryptography.fernet import Fernet
from pydantic import SecretStr

from coach.core.config import Settings
from coach.core.encryption import Encryptor
from coach.core.security import hash_password, hash_token, verify_password


def test_encryption_round_trip_hides_plaintext():
    encryptor = Encryptor(SecretStr(Fernet.generate_key().decode()))
    ciphertext = encryptor.encrypt("garmin-token")
    assert "garmin-token" not in ciphertext
    assert encryptor.decrypt(ciphertext) == "garmin-token"


def test_key_rotation_keeps_old_data_readable():
    old, new = Fernet.generate_key().decode(), Fernet.generate_key().decode()
    ciphertext = Encryptor(SecretStr(old)).encrypt("value")
    assert Encryptor(SecretStr(f"{new},{old}")).decrypt(ciphertext) == "value"


def test_verify_password():
    password_hash = hash_password("secret-password")
    assert verify_password(password_hash, "secret-password")
    assert not verify_password(password_hash, "other-password")
    assert not verify_password("not-a-hash", "secret-password")


def test_hash_token_is_stable_and_one_way():
    assert hash_token("abc") == hash_token("abc")
    assert hash_token("abc") != "abc"


def test_settings_repr_hides_secrets():
    settings = Settings(
        _env_file=None,
        database_url=SecretStr("postgresql://u:hidden-pass@h/db"),
        redis_url=SecretStr("redis://h"),
        encryption_keys=SecretStr("hidden-key"),
    )
    assert "hidden" not in repr(settings)


def test_allowlist_is_normalized():
    settings = Settings(
        _env_file=None,
        database_url=SecretStr("x"),
        redis_url=SecretStr("x"),
        encryption_keys=SecretStr("x"),
        signup_allowlist=" A@Example.com , ,b@example.com",
    )
    assert settings.allowed_signup_emails == {"a@example.com", "b@example.com"}
