"""Persisted interface motion preferences."""
from dataclasses import asdict, dataclass

from .cover_motion import MOTION_STYLES


@dataclass(frozen=True)
class MotionPreferences:
    enabled: bool = True
    style: str = "sheen"
    track_fade: bool = True
    favorite: bool = True
    play: bool = True

    @classmethod
    def load(cls, settings):
        style = settings.value("motion/style", "sheen", type=str)
        return cls(
            settings.value("motion/enabled", True, type=bool),
            style if style in MOTION_STYLES else "sheen",
            settings.value("motion/track_fade", True, type=bool),
            settings.value("motion/favorite", True, type=bool),
            settings.value("motion/play", True, type=bool),
        )

    def save(self, settings):
        for key, value in asdict(self).items():
            settings.setValue(f"motion/{key}", value)
