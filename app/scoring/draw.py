import hashlib
import hmac
import secrets
from collections.abc import Iterable

SEED_BYTES = 32


def new_seed() -> bytes:
    return secrets.token_bytes(SEED_BYTES)


def fairness_code(seed: bytes) -> str:
    return hashlib.sha256(seed).hexdigest()


def results_fingerprint(entries: Iterable[tuple[str, int, int, int]]) -> str:
    lines = [
        f"{entry_id}:{correct}:{wrong}:{total_time_ms}\n"
        for entry_id, correct, wrong, total_time_ms in sorted(entries)
    ]
    return hashlib.sha256("".join(lines).encode()).hexdigest()


def draw_number(seed: bytes, room_id: str, entry_id: str, fingerprint: str) -> str:
    message = f"{room_id}:{entry_id}:{fingerprint}".encode()
    return hmac.new(seed, message, hashlib.sha256).hexdigest()
