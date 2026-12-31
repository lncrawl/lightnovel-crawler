from collections import OrderedDict
import hashlib
import hmac
import secrets
from threading import BoundedSemaphore, Lock

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError

# Argon2 fills 64 MB for each password, and a client can send many requests at once
_AT_ONCE = 2
_REMEMBERED = 1000


class Passwords:
    """Hashes passwords, and checks them against their hashes.

    A client that signs in with HTTP Basic sends its password with every request, so one
    that was right is remembered. What is kept is a print of it and of the hash it fits,
    made with a key of this process: a new password has another hash, and is checked anew.
    A wrong password is never remembered, so guessing stays as slow as Argon2 makes it.
    """

    def __init__(self) -> None:
        self._hasher = PasswordHasher()
        self._turns = BoundedSemaphore(_AT_ONCE)
        self._key = secrets.token_bytes(32)
        self._lock = Lock()
        self._right: OrderedDict[str, None] = OrderedDict()

    def hash(self, plain: str) -> str:
        with self._turns:
            return self._hasher.hash(plain)

    def check(self, plain: str, hashed: str) -> bool:
        print_ = self.print_of(hashed, plain)
        if self._is_known(print_):
            return True
        with self._turns:
            # Requests that came together wait here for the first of them to find out
            if self._is_known(print_):
                return True
            try:
                self._hasher.verify(hashed, plain)
            except (VerificationError, InvalidHashError):
                # a wrong password, or what is stored is not a hash this can read
                return False
            self._remember(print_)
            return True

    def print_of(self, *parts: str) -> str:
        """Tells a password from another without keeping it, for as long as this process runs."""
        return hmac.new(self._key, "\0".join(parts).encode(), hashlib.sha256).hexdigest()

    def _is_known(self, print_: str) -> bool:
        with self._lock:
            if print_ not in self._right:
                return False
            self._right.move_to_end(print_)
            return True

    def _remember(self, print_: str) -> None:
        with self._lock:
            self._right[print_] = None
            if len(self._right) > _REMEMBERED:
                self._right.popitem(last=False)
