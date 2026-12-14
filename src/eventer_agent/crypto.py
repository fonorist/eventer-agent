"""Locks the guests' eventer tokens before they go into the database.

An eventer token works like a password: whoever has it acts as that guest (claims items,
adds expenses, sees their Santa match). The database only ever holds tokens encrypted with
TOKEN_ENCRYPTION_KEY, which lives in the environment, never in the database - so a leaked
database (backup, wrong setting, provider breach) holds nothing usable on its own.

Fernet = AES-128-CBC + HMAC-SHA256 (from `cryptography`): a changed or foreign ciphertext
fails loudly (InvalidToken) instead of decrypting to garbage.
"""

from cryptography.fernet import Fernet


class TokenBox:
    def __init__(self, key: str) -> None:
        self._fernet = Fernet(key)

    def __repr__(self) -> str:  # never shows the key
        return "TokenBox(...)"

    def lock(self, token: str) -> str:
        return self._fernet.encrypt(token.encode()).decode()

    def unlock(self, locked: str) -> str:
        """Raises cryptography.fernet.InvalidToken for a wrong key or a damaged value."""
        return self._fernet.decrypt(locked.encode()).decode()
