"""Moves items from Alexa's lists to the household's lists.

Alexa saves what it hears to its own list. Home Assistant's Alexa Devices
integration shows each list as a to-do entity. We copy each open item, and take
it off Alexa's list only once ours is saved.

Alexa's built-in shopping list feeds the household's first list. A list someone
made in Alexa feeds the household's list with the same name. It never feeds the
first list, so an old Alexa list that happens to be called Grocery stays put.
"""

from datetime import timedelta
import logging
from typing import Any
from uuid import NAMESPACE_OID, uuid5

from homeassistant.components.todo import DOMAIN as TODO_DOMAIN, TodoItemStatus
from homeassistant.const import ATTR_ENTITY_ID, STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import CALLBACK_TYPE, Event, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.debounce import Debouncer
from homeassistant.helpers.event import (
    EventStateChangedData,
    TrackStates,
    async_track_state_change_filtered,
    async_track_time_interval,
)

from .const import MAX_OPS_PER_SYNC
from .shopping_data import ShoppingData

_LOGGER = logging.getLogger(__name__)

ALEXA_PLATFORM = "alexa_devices"
# The integration's own key for Alexa's built-in shopping list. It stays the
# same if someone renames the entity, and custom lists do not have it.
ALEXA_SHOPPING_LIST = "shop"
ADDED_BY = "Alexa"

COOLDOWN_SECONDS = 2
# A to-do entity's state is its number of open items, so one item replacing
# another does not change it. This catches that, and retries what failed.
CHECK_EVERY = timedelta(minutes=5)


def _is_alexa_list(entry: er.RegistryEntry | None) -> bool:
    return (
        entry is not None
        and entry.domain == TODO_DOMAIN
        and entry.platform == ALEXA_PLATFORM
    )


class AlexaImport:
    """Watches Alexa's lists."""

    def __init__(self, hass: HomeAssistant, data: ShoppingData) -> None:
        """Initialize."""
        self._hass = hass
        self._data = data
        self._registry = er.async_get(hass)
        self._reported: set[str] = set()
        self._debouncer = Debouncer(
            hass,
            _LOGGER,
            cooldown=COOLDOWN_SECONDS,
            immediate=True,
            function=self.async_import,
            background=True,
        )

    @callback
    def async_start(self) -> CALLBACK_TYPE:
        """Start watching. Returns a function that stops it."""

        @callback
        def changed(event: Event[EventStateChangedData]) -> None:
            if _is_alexa_list(self._registry.async_get(event.data["entity_id"])):
                self._debouncer.async_schedule_call()

        @callback
        def check(_: Any) -> None:
            self._debouncer.async_schedule_call()

        tracker = async_track_state_change_filtered(
            self._hass, TrackStates(False, set(), {TODO_DOMAIN}), changed
        )
        stop_checking = async_track_time_interval(
            self._hass, check, CHECK_EVERY, cancel_on_shutdown=True
        )
        # Alexa Devices may have loaded before us.
        self._debouncer.async_schedule_call()

        @callback
        def stop() -> None:
            tracker.async_remove()
            stop_checking()
            self._debouncer.async_shutdown()

        return stop

    async def async_import(self) -> None:
        """Move every open item. Whatever fails is tried again later."""
        if self._hass.is_stopping:
            # Saving is put off until the very end, so it can't be confirmed.
            return
        for entry in list(self._registry.entities.values()):
            if not _is_alexa_list(entry):
                continue
            if entry.translation_key == ALEXA_SHOPPING_LIST:
                list_name = None
            elif entry.translation_key is None and self._data.alexa_feeds(
                entry.original_name
            ):
                list_name = entry.original_name
            else:
                continue
            state = self._hass.states.get(entry.entity_id)
            if state is None or state.state in (STATE_UNAVAILABLE, STATE_UNKNOWN):
                continue
            try:
                await self._async_import_list(entry.entity_id, list_name)
            except HomeAssistantError as err:
                self._report(entry.entity_id, "Could not import Alexa's list: %s", err)
            else:
                self._reported.discard(entry.entity_id)

    async def _async_import_list(self, entity_id: str, list_name: str | None) -> None:
        response = await self._hass.services.async_call(
            TODO_DOMAIN,
            "get_items",
            {ATTR_ENTITY_ID: entity_id, "status": [TodoItemStatus.NEEDS_ACTION]},
            blocking=True,
            return_response=True,
        )
        found = (response or {}).get(entity_id, {}).get("items", [])

        # The same Alexa item always gets the same change id, so one that could
        # not be removed from Alexa's list is not added a second time.
        uids: dict[str, str] = {}
        ops: list[dict[str, Any]] = []
        for item in found[:MAX_OPS_PER_SYNC]:
            if not (uid := item.get("uid")):
                continue
            op_id = uuid5(NAMESPACE_OID, f"{ALEXA_PLATFORM}:{uid}").hex
            uids[op_id] = uid
            ops.append({"op_id": op_id, "name": item.get("summary")})
        if not ops:
            return

        result = await self._data.async_hear(ops, ADDED_BY, list_name)
        for rejected in result["rejected"]:
            self._report(
                rejected["op_id"],
                "Left an item on Alexa's list because it can't be added: %s",
                rejected["reason"],
            )
        for op_id in result["acked"]:
            # One at a time, so one failure does not hold up the others.
            try:
                await self._hass.services.async_call(
                    TODO_DOMAIN,
                    "remove_item",
                    {ATTR_ENTITY_ID: entity_id, "item": [uids[op_id]]},
                    blocking=True,
                )
            except HomeAssistantError as err:
                self._report(op_id, "Could not remove an item from Alexa's list: %s", err)

    def _report(self, key: str, message: str, reason: Any) -> None:
        """Log a problem once, not at every retry."""
        if key not in self._reported:
            self._reported.add(key)
            _LOGGER.warning(message, reason)
