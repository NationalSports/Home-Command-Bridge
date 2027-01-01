"""Pure helpers for what the bridge sends to Home Command."""

from __future__ import annotations

from typing import Any


def exposure_for_snapshot(
    exposure: dict[str, Any],
    entities: list[dict[str, Any]],
) -> dict[str, Any]:
    """Limit Alexa exposure to entities in this state update.

    The exposure list is read when Home Assistant connects, so an entity that
    is later renamed or removed (or trimmed from an oversized snapshot) would
    otherwise be listed without its state, and Home Command rejects that.
    """
    synced = {str(entity.get("entity_id")) for entity in entities}
    raw = exposure.get("entities")
    listed = raw if isinstance(raw, dict) else {}
    return {
        "available": bool(exposure.get("available")),
        "entities": {
            entity_id: assistants
            for entity_id, assistants in listed.items()
            if entity_id in synced
        },
    }
