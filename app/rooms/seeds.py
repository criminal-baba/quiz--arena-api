import base64

from app.core.config import Settings
from app.core.security import SecretBox, sign
from app.scoring import draw


def _box(settings: Settings) -> SecretBox:
    derived = sign(settings.secret_key.get_secret_value(), "draw-seed-encryption")
    return SecretBox(base64.urlsafe_b64encode(bytes.fromhex(derived)).decode())


def new_draw_fields(settings: Settings) -> dict[str, str]:
    seed = draw.new_seed()
    return {
        "draw_commitment": draw.fairness_code(seed),
        "draw_seed_sealed": _box(settings).seal(seed.hex()),
    }


def open_seed(settings: Settings, sealed: str) -> bytes:
    return bytes.fromhex(_box(settings).open(sealed))
