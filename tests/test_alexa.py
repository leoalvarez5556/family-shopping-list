"""Moving items from Alexa's list, run against Home Assistant's real to-do entities."""

import asyncio
from unittest.mock import patch

from custom_components.family_shopping_list import alexa
from custom_components.family_shopping_list.alexa import AlexaImport
from custom_components.family_shopping_list.shopping_data import ShoppingData
from homeassistant.auth.const import GROUP_ID_ADMIN
from homeassistant.components.todo import (
    TodoItem,
    TodoItemStatus,
    TodoListEntity,
    TodoListEntityFeature,
)
from homeassistant.components.todo.const import DATA_COMPONENT
from homeassistant.components.todo.services import async_setup_services
from homeassistant.core import CoreState, HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_component import EntityComponent
from homeassistant.helpers.storage import Store
from homeassistant.util.file import WriteError

from .helpers import add, check, on_list, prepare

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
            await prepare(hass)
            component = EntityComponent(alexa._LOGGER, "todo", hass)
            hass.data[DATA_COMPONENT] = component
            async_setup_services(hass)
            hass.set_state(CoreState.running)
            component._platforms["todo"].platform_data.platform_name = platform
            await component.async_add_entities(lists)
            data = ShoppingData(hass)
            data.leo = await hass.auth.async_create_user("Leo", group_ids=[GROUP_ID_ADMIN])
            await data.async_load()
            await scenario(hass, data)
        finally:
            await hass.async_stop(force=True)

    asyncio.run(main())


def names(data):
    return on_list(data.households[0])


def items(data):
    return list(data.households[0]["items"].values())


def test_open_items_move_and_everything_else_stays(tmp_path):
    shop = FakeList("Shopping", "shop", [item("1", "Milk"), item("2", "Eggs", DONE)])
    todo = FakeList("To-do", "todo", [item("3", "Call mom")])
    custom = FakeList("Party", None, [item("4", "Bread")])

    async def scenario(hass, data):
        await AlexaImport(hass, data).async_import()
        assert [(i["name"], i["wanted"]["by"]) for i in items(data)] == [("Milk", "Alexa")]
        assert shop.names == ["Eggs"]
        assert todo.names == ["Call mom"]
        assert custom.names == ["Bread"]

    run(tmp_path, scenario, shop, todo, custom)


def test_another_integrations_list_is_ignored(tmp_path):
    shop = FakeList("Shopping", "shop", [item("1", "Milk")])

    async def scenario(hass, data):
        await AlexaImport(hass, data).async_import()
        assert items(data) == []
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
        assert items(data) == []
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
        ids = [i["id"] for i in items(data)]
        ops = [check(f"c{n}", i) for n, i in enumerate(ids)]
        ops.append({"op_id": "x", "type": "complete", "ids": ids})
        await data.async_sync(ops, data.leo)
        again = ShoppingData(hass)
        await again.async_load()
        shop.fail = set()
        await AlexaImport(hass, again).async_import()
        assert names(again) == []
        assert shop.names == []

    run(tmp_path, scenario, shop)


def test_an_item_already_wanted_is_not_added_again(tmp_path):
    shop = FakeList(
        "Shopping", "shop", [item("1", "milk"), item("2", "Eggs"), item("3", "eggs")]
    )

    async def scenario(hass, data):
        await data.async_sync([add("a", "a", "Milk")], data.leo)
        await AlexaImport(hass, data).async_import()
        assert names(data) == ["Eggs", "Milk"]
        assert shop.names == []

        # Once it is checked off, asking again means it is needed again.
        await data.async_sync([check("b", "a")], data.leo)
        assert names(data) == ["Eggs", "x Milk"]
        shop.hear("9", "milk")
        await AlexaImport(hass, data).async_import()
        assert names(data) == ["Eggs", "Milk"]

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


def test_a_spoken_name_finds_the_item_people_already_have(tmp_path):
    spoken = ["chick fil a sauce", "Avocado", "leo's pills", "cherry", "potato", "Dragonfruit"]
    shop = FakeList("Shopping", "shop", [item(str(n), s) for n, s in enumerate(spoken)])

    async def scenario(hass, data):
        await data.async_import(
            {
                "household": "Home",
                "lists": ["Grocery", "Costco"],
                "items": {
                    "Sauces": ["Chick-fil-A Sauce"],
                    "Produce": [{"name": "Avocados", "lists": ["Costco"]}, "Cherries"],
                    "Pharmacy": ["Leo’s Pills"],
                    "Two": ["Potatoes", "Potato."],
                },
                "stores": {},
            }
        )
        await AlexaImport(hass, data).async_import()
        # With both Potatoes and Potato. it can't tell, so it keeps what it heard.
        assert names(data) == sorted(
            ["Chick-fil-A Sauce", "Avocados", "Leo’s Pills", "Cherries", "Dragonfruit", "potato"]
        )
        home = data.households[0]
        costco = home["lists"][1]["id"]
        by_name = {i["name"]: i for i in items(data)}
        assert by_name["Avocados"]["lists"] == [costco]
        assert by_name["Dragonfruit"]["category"] is None
        assert by_name["Dragonfruit"]["lists"] == [home["lists"][0]["id"]]

    run(tmp_path, scenario, shop)


def test_only_the_household_that_uses_alexa_gets_the_items(tmp_path):
    shop = FakeList("Shopping", "shop", [item("1", "Milk")])

    async def scenario(hass, data):
        await data.async_copy({"household": "Home", "new_household": "Cabin", "leave_out": []})
        await AlexaImport(hass, data).async_import()
        assert [on_list(h) for h in data.households] == [["Milk"], []]

    run(tmp_path, scenario, shop)


def test_a_list_made_in_alexa_feeds_the_list_with_its_name(tmp_path):
    costco = FakeList("CostCo", None, [item("1", "paper towel"), item("2", "Kayak")])
    costco.fail = {"2"}
    todo = FakeList("Costco ", "todo", [item("3", "Call mom")])
    other = FakeList("Party", None, [item("4", "Balloons")])

    async def scenario(hass, data):
        await data.async_import(
            {
                "household": "Home",
                "lists": ["Grocery", "Costco"],
                "items": {"Paper": ["Paper Towels"]},
                "stores": {},
            }
        )
        await AlexaImport(hass, data).async_import()
        grocery, warehouse = (entry["id"] for entry in data.households[0]["lists"])
        lists = {i["name"]: i["lists"] for i in items(data)}
        assert lists == {"Paper Towels": [grocery, warehouse], "Kayak": [warehouse]}
        assert names(data) == ["Kayak", "Paper Towels"]
        assert costco.names == ["Kayak"]  # Amazon refused, so it is tried again.
        assert todo.names == ["Call mom"]
        assert other.names == ["Balloons"]

        costco.fail = set()
        await AlexaImport(hass, data).async_import()
        assert costco.names == []
        assert names(data) == ["Kayak", "Paper Towels"]

    run(tmp_path, scenario, costco, todo, other)


def test_a_new_item_on_a_matching_list_is_noticed(tmp_path):
    costco = FakeList("Costco", None, [])

    async def scenario(hass, data):
        await data.async_import(
            {"household": "Home", "lists": ["Grocery", "Costco"], "items": {}, "stores": {}}
        )
        with patch.object(alexa, "COOLDOWN_SECONDS", 0.05):
            stop = AlexaImport(hass, data).async_start()
        await asyncio.sleep(0.1)
        costco.hear("1", "Kayak")
        await asyncio.sleep(0.3)
        stop()
        assert names(data) == ["Kayak"]
        assert costco.names == []

    run(tmp_path, scenario, costco)


def test_every_alexa_list_called_grocery_feeds_grocery(tmp_path):
    shop = FakeList("Shopping", "shop", [item("1", "Milk")])
    first = FakeList("grocery", None, [item("2", "milk"), item("3", "Tea")])
    second = FakeList("Grocery", None, [item("4", "Paint"), item("5", "Old", DONE)])

    async def scenario(hass, data):
        await data.async_import(
            {
                "household": "Home",
                "lists": ["Grocery", "Hardware"],
                "items": {"Tools": [{"name": "Paint", "lists": ["Hardware"]}]},
                "stores": {},
            }
        )
        await AlexaImport(hass, data).async_import()
        grocery, hardware = (entry["id"] for entry in data.households[0]["lists"])
        assert {i["name"]: i["lists"] for i in items(data)} == {
            "Milk": [grocery],
            "Tea": [grocery],
            "Paint": [hardware, grocery],  # Asked for on Grocery by name.
        }
        assert (shop.names, first.names, second.names) == ([], [], ["Old"])

    run(tmp_path, scenario, shop, first, second)
