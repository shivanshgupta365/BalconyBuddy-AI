"""Default local balcony, plant, and spot profiles.

These are conservative starter values.  They are intentionally explicit so
unknown information remains unknown instead of being guessed by a model.
"""

from __future__ import annotations

from copy import deepcopy


DEFAULT_LOCATION = {
    "city": "Bengaluru",
    "latitude": None,
    "longitude": None,
    "balcony_orientation": "unknown",
}

DEFAULT_SPOTS = [
    {
        "spot_id": "spot-1",
        "name": "Instrumented pot",
        "orientation": "unknown",
        "rain_exposure": "unknown",
    }
]

DEFAULT_PLANTS = [
    {
        "plant_id": "plant-1",
        "name": "Unknown plant",
        "spot_id": "spot-1",
        "light_requirement": "unknown",
        "watering_preference": "unknown",
        "last_watered_at": None,
        "recent_actions": [],
    }
]


def default_profiles() -> dict:
    return {
        "location": deepcopy(DEFAULT_LOCATION),
        "spots": deepcopy(DEFAULT_SPOTS),
        "plants": deepcopy(DEFAULT_PLANTS),
    }
