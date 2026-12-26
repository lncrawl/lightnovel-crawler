import secrets

# Without 0, O, I and l, which are easily misread.
_ALPHABET = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"


def generate_token() -> str:
    return "".join(secrets.choice(_ALPHABET) for _ in range(10))
