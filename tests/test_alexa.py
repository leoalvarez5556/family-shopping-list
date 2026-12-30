"""Moving items from Alexa's list, run against Home Assistant's real to-do entities."""

import asyncio
from unittest.mock import patch

from custom_components.family_shopping_list import alexa
from custom_components.family_shopping_list.alexa import AlexaImport
from custom_components.family_shopping_list.shopping_data import ShoppingData
from homeassistant.components.todo import (
    TodoItem,
    TodoItemStatus,
    TodoListEntity,
    TodoListEntityFeature,
)
from homeassistant.components.todo.const import DATA_COMPONENT
from homeassistant.components.todo.services import async_setup_services
from homeassistant.config_entries import ConfigEntries
from homeassistant.core import CoreState, HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.entity_component import EntityComponent
from homeassistant.helpers.storage import Store
from homeassistant.util.file import WriteError

OPEN = TodoItemStatus.NEEDS_ACTION
DONE = TodoItemStatus.COMPLETED


class FakeList(TodoListEntity):
    """Stands in for one of Alexa's lists."""

    _attr_should_poll = False
    _attr_supported_features = TodoListEntityFeature.DELETE_TODO_ITEM

    def __init__(self, name, key, items):
        self._attr_name = name
        self._attr_unique_id = name
        self._attr_translation_key = key
        self._attr_todo_items = items
        self.fail = set()
        self.on_delete = None

    @property
    def names(self):
        return [item.summary for item in self._attr_todo_items]

    async def async_delete_todo_items(self, uids):
        if self.on_delete:
            self.on_delete()
        if self.fail & set(uids):
            raise HomeAssistantError("Amazon said no")
        self._attr_todo_items = [i for i in self._attr_todo_items if i.uid not in uids]
        self.async_write_ha_state()

    def hear(self, uid, name):
        self._attr_todo_items = [item(uid, name), *self._attr_todo_items]
        self.async_write_ha_state()


def item(uid, name, status=OPEN):
    return TodoItem(uid=uid, summary=name, status=status)


def run(tmp_path, scenario, *lists, platform="alexa_devices"):
    async def main():
        hass = HomeAssistant(str(tmp_path))
        try:
            hass.config_entries = ConfigEntries(hass, {})
            await hass.config_entries.async_initialize()
            dr.async_setup(hass)
            await dr.async_load(hass, load_empty=True)
            await er.async_load(hass, load_empty=True)
            component = EntityComponent(alexa._LOGGER, "todo", hass)
            hass.data[DATA_COMPONENT] = component
            async_setup_services(hass)
            hass.set_state(CoreState.running)
            component._platforms["todo"].platform_data.platform_name = platform
            await component.async_add_entities(lists)
            data = ShoppingData(hass)
            await data.async_load()
            await scenario(hass, data)
        finally:
            await hass.async_stop(force=True)

    asyncio.run(main())


def names(data):
    return sorted(item["name"] for item in data.items)


def test_open_items_move_and_everything_else_stays(tmp_path):
    shop = FakeList("Shopping", "shop", [item("1", "Milk"), item("2", "Eggs", DONE)])
    todo = FakeList("To-do", "todo", [item("3", "Call mom")])
    custom = FakeList("Grocery", None, [item("4", "Bread")])

    async def scenario(hass, data):
        await AlexaImport(hass, data).async_import()
        assert [(i["name"], i["added_by"]) for i in data.items] == [("Milk", "Alexa")]
        assert shop.names == ["Eggs"]
        assert todo.names == ["Call mom"]
        assert custom.names == ["Bread"]

    run(tmp_path, scenario, shop, todo, custom)


def test_another_integrations_list_is_ignored(tmp_path):
    shop = FakeList("Shopping", "shop", [item("1", "Milk")])

    async def scenario(hass, data):
        await AlexaImport(hass, data).async_import()
        assert data.items == []
        assert shop.names == ["Milk"]

    run(tmp_path, scenario, shop, platform="something_else")


def test_saved_before_it_is_removed(tmp_path):
    shop = FakeList("Shopping", "shop", [item("1", "Milk")])

    async def scenario(hass, data):
        saved = []
        path = tmp_path / ".storage" / "family_shopping_list"
        shop.on_delete = lambda: saved.append("Milk" in path.read_text())
        await AlexaImport(hass, data).async_import()
        assert saved == [True]

    run(tmp_path, scenario, shop)


def test_a_failed_save_leaves_the_item_with_alexa(tmp_path):
    shop = FakeList("Shopping", "shop", [item("1", "Milk")])

    async def scenario(hass, data):
        importer = AlexaImport(hass, data)
        # A full disk. The store logs this and carries on as if it had worked.
        with patch.object(Store, "_async_write_data", side_effect=WriteError("full")):
            await importer.async_import()
        assert shop.names == ["Milk"]
        assert data.items == []
        await importer.async_import()
        assert names(data) == ["Milk"]
        assert shop.names == []

    run(tmp_path, scenario, shop)


def test_a_failed_removal_is_retried_without_adding_twice(tmp_path):
    shop = FakeList("Shopping", "shop", [item("1", "Milk"), item("2", "Eggs")])
    shop.fail = {"1"}

    async def scenario(hass, data):
        await AlexaImport(hass, data).async_import()
        assert names(data) == ["Eggs", "Milk"]
        assert shop.names == ["Milk"]

        # Bought and cleared, and Home Assistant restarted, before the retry.
        ids = [i["id"] for i in data.items]
        ops = [{"op_id": f"c{i}", "type": "check", "id": i, "checked": True} for i in ids]
        await data.async_sync([*ops, {"op_id": "x", "type": "complete", "ids": ids}], "Sam")
        again = ShoppingData(hass)
        await again.async_load()
        shop.fail = set()
        await AlexaImport(hass, again).async_import()
        assert again.items == []
        assert shop.names == []

    run(tmp_path, scenario, shop)


def test_an_item_already_wanted_is_not_added_again(tmp_path):
    shop = FakeList(
        "Shopping", "shop", [item("1", "milk"), item("2", "Eggs"), item("3", "eggs")]
    )

    async def scenario(hass, data):
        add = {"op_id": "a", "type": "add", "id": "a", "name": "Milk"}
        await data.async_sync([add], "Sam")
        await AlexaImport(hass, data).async_import()
        assert names(data) == ["Eggs", "Milk"]
        assert shop.names == []

        # Once it is checked off, asking again means it is needed again.
        check = {"op_id": "b", "type": "check", "id": "a", "checked": True}
        await data.async_sync([check], "Sam")
        shop.hear("9", "milk")
        await AlexaImport(hass, data).async_import()
        assert names(data) == ["Eggs", "Milk", "milk"]

    run(tmp_path, scenario, shop)


def test_an_item_that_cannot_be_added_stays_with_alexa(tmp_path):
    shop = FakeList("Shopping", "shop", [item("1", "x" * 500), item("2", "Milk")])

    async def scenario(hass, data):
        await AlexaImport(hass, data).async_import()
        assert names(data) == ["Milk"]
        assert shop.names == ["x" * 500]

    run(tmp_path, scenario, shop)


def test_watching_catches_up_then_follows_changes_then_stops(tmp_path):
    shop = FakeList("Shopping", "shop", [item("1", "Milk")])

    async def scenario(hass, data):
        async def settle():
            for _ in range(100):
                await asyncio.sleep(0.01)
                if not shop.names:
                    return

        with patch.object(alexa, "COOLDOWN_SECONDS", 0.05):
            stop = AlexaImport(hass, data).async_start()
        await settle()
        assert names(data) == ["Milk"]
        # Three quick ones, the way people talk to Alexa.
        for uid, name in (("2", "Eggs"), ("3", "Bread"), ("4", "Tea")):
            shop.hear(uid, name)
            await asyncio.sleep(0)
        await settle()
        assert names(data) == ["Bread", "Eggs", "Milk", "Tea"]
        assert shop.names == []

        stop()
        shop.hear("5", "Salt")
        await asyncio.sleep(0.2)
        assert shop.names == ["Salt"]

    run(tmp_path, scenario, shop)
