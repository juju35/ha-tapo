"""Text written on the image."""

from __future__ import annotations

from homeassistant.components.text import TextEntity, TextEntityDescription
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import TapoConfigEntry
from .entity import TapoEntity
from .osd import MAX_TEXT, apply_osd, osd_text, set_osd

PARALLEL_UPDATES = 1

LABEL = "label_info_1"
IMAGE_TEXT = TextEntityDescription(
    key="image_text", translation_key="image_text", entity_category=EntityCategory.CONFIG, native_max=MAX_TEXT
)


class TapoImageText(TapoEntity, TextEntity):
    """The text of your own; empty, it is not shown."""

    @property
    def available(self) -> bool:
        return super().available and self.native_value is not None

    @property
    def native_value(self) -> str | None:
        text = osd_text(self.data)
        # Longer texts come from the Tapo app: the state may not be longer than what can be typed here.
        return None if text is None else text[:MAX_TEXT]

    async def async_set_value(self, value: str) -> None:
        text = value.strip()
        await self.coordinator.async_command(
            lambda tapo: set_osd(tapo, LABEL, bool(text), text),
            apply=lambda data: apply_osd(data, LABEL, bool(text), text),
        )


async def async_setup_entry(
    hass: HomeAssistant, entry: TapoConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    coordinator = entry.runtime_data
    if osd_text(coordinator.data) is not None:
        async_add_entities([TapoImageText(coordinator, IMAGE_TEXT)])
