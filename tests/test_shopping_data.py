"""Rules for applying changes from phones, run against real Home Assistant storage."""

import asyncio

import pytest

from custom_components.family_shopping_list import shopping_data
from custom_components.family_shopping_list.shopping_data import InvalidOp, ShoppingData
from homeassistant.core import HomeAssistant


def run(tmp_path, scenario):
    async def main():
        hass = HomeAssistant(str(tmp_path))
        try:
            data = ShoppingData(hass)
            await data.async_load()
            await scenario(hass, data)
        finally:
            await hass.async_stop(force=True)

    asyncio.run(main())


def add(op_id, item_id, name="Milk"):
    return {"op_id": op_id, "type": "add", "id": item_id, "name": name}


def check(op_id, item_id, checked=True):
    return {"op_id": op_id, "type": "check", "id": item_id, "checked": checked}


def test_changes_survive_a_restart(tmp_path):
    async def scenario(hass, data):
        await data.async_sync([add("1", "a", "  Whole   milk ")], "Leo")
        again = ShoppingData(hass)
        await again.async_load()
        assert [(i["name"], i["added_by"]) for i in again.items] == [("Whole milk", "Leo")]
        # The memory of finished changes survives too.
        result = await again.async_sync([add("1", "a")], "Leo")
        assert result["acked"] == ["1"]
        assert len(result["items"]) == 1

    run(tmp_path, scenario)


def test_resent_add_does_not_bring_back_a_cleared_item(tmp_path):
    async def scenario(hass, data):
        await data.async_sync([add("1", "a"), check("2", "a")], "Leo")
        await data.async_sync([{"op_id": "3", "type": "complete", "ids": ["a"]}], "Sam")
        result = await data.async_sync([add("1", "a"), check("2", "a")], "Leo")
        assert result["items"] == []
        assert result["acked"] == ["1", "2"]

    run(tmp_path, scenario)


def test_complete_leaves_items_the_phone_did_not_see_as_checked(tmp_path):
    async def scenario(hass, data):
        await data.async_sync(
            [add("1", "a"), add("2", "b"), add("3", "c")]
            + [check("4", "a"), check("5", "b"), check("6", "b", False), check("7", "c")],
            "Leo",
        )
        # The phone was offline: it saw a and b as checked, and never saw c.
        result = await data.async_sync(
            [{"op_id": "8", "type": "complete", "ids": ["a", "b"]}], "Sam"
        )
        assert [i["id"] for i in result["items"]] == ["b", "c"]

    run(tmp_path, scenario)


@pytest.mark.parametrize(
    "bad",
    [
        {"type": "add", "id": "x", "name": "   "},
        {"type": "add", "id": "x", "name": "n" * 201},
        {"type": "add", "id": "", "name": "Milk"},
        {"type": "add", "id": "a", "name": "Same id as another item"},
        {"type": "check", "id": "a", "checked": "yes"},
        {"type": "complete", "ids": "a"},
        {"type": "complete", "ids": [1]},
        {"type": "nonsense"},
        {},
    ],
)
def test_bad_change_is_rejected_without_blocking_others(tmp_path, bad):
    async def scenario(hass, data):
        await data.async_sync([add("1", "a")], "Leo")
        result = await data.async_sync([{"op_id": "2", **bad}, add("3", "b")], "Leo")
        assert [r["op_id"] for r in result["rejected"]] == ["2"]
        assert result["acked"] == ["3"]
        assert [i["id"] for i in result["items"]] == ["a", "b"]

    run(tmp_path, scenario)


def test_change_without_an_id_applies_nothing(tmp_path):
    async def scenario(hass, data):
        with pytest.raises(InvalidOp):
            await data.async_sync([add("1", "a"), {"type": "add"}], "Leo")
        assert data.items == []

    run(tmp_path, scenario)


def test_memory_of_finished_changes_is_limited(tmp_path, monkeypatch):
    monkeypatch.setattr(shopping_data, "MAX_REMEMBERED_OPS", 2)

    async def scenario(hass, data):
        await data.async_sync([add(str(n), f"i{n}") for n in range(5)], "Leo")
        assert list(data._done) == ["3", "4"]

    run(tmp_path, scenario)
