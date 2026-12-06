import re

from app.core.security import hash_token

SYMBOLS = re.compile(r"[?!¿।\"'\u201c\u201d\u2018\u2019`()\[\]{}]")
SEPARATORS = re.compile(r"(?<![0-9])[.,:;]|[.,:;](?![0-9])")


def normalize(value: str) -> str:
    cleaned = SEPARATORS.sub(" ", SYMBOLS.sub(" ", value.casefold()))
    return " ".join(cleaned.split())


def content_hash(text_en: str) -> str:
    return hash_token(normalize(text_en) or text_en.casefold())
