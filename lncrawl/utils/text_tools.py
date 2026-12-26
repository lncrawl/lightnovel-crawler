import hashlib
import html
import re
import unicodedata
import uuid

import zstd

_RE_SPACES = re.compile(r"\s+")
# What no XML document may hold, not even escaped
_RE_NOT_XML = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")
_RE_COMMENT = re.compile(r"<!--.*?-->|<!doctype[^>]*>|<\?xml[^>]*>", re.DOTALL | re.IGNORECASE)
# str.title() capitalises after an apostrophe, which suits O'Brien but not Don'T
_RE_CONTRACTION = re.compile(r"(?<=[^\W\d_])(['’](?:S|T|D|M|Re|Ve|Ll))\b")


def normalize(text: str) -> str:
    return unicodedata.normalize("NFKD", text).casefold()


def xml_text(text: str | None) -> str:
    """The text without the characters that an EPUB cannot hold."""
    return _RE_NOT_XML.sub("", text or "")


def xml_markup(markup: str | None) -> str:
    """The markup without the comments and declarations that stop an EPUB from being written."""
    return re.sub(r"<(?=[!?])", "&lt;", _RE_COMMENT.sub("", xml_text(markup)))


def format_title(text: str) -> str:
    name = html.unescape(str(text or ""))
    name = unicodedata.normalize("NFKC", name)
    # Some control characters count as spaces, so those are turned into one first
    name = " ".join(xml_text(_RE_SPACES.sub(" ", name)).split()).title()
    return _RE_CONTRACTION.sub(lambda m: m.group(1).lower(), name)


def is_compressed(data: bytes) -> bool:
    return data.startswith(b"\x28\xb5\x2f\xfd")


def text_compress(plain: bytes) -> bytes:
    return zstd.compress(plain, 10)


def text_decompress(compressed: bytes) -> bytes:
    return zstd.decompress(compressed)


def generate_md5(*texts) -> str:
    md5 = hashlib.md5()
    for text in texts:
        md5.update(str(text or "").encode())
    return md5.hexdigest()


def generate_uuid() -> str:
    return str(uuid.uuid4())
