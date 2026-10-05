"""プライバシー / セキュリティ層.

desk-buddy が観測したものは、この層を必ず通してから外（Store / LLM / UI）へ出る。
Sensor 層は Store に直接書いてはならない。
"""

from desk_buddy.privacy.guard import (
    ObservationLevel,
    PrivacyGuard,
    WindowObservation,
)
from desk_buddy.privacy.redaction import redact, redact_path

__all__ = [
    "ObservationLevel",
    "PrivacyGuard",
    "WindowObservation",
    "redact",
    "redact_path",
]
