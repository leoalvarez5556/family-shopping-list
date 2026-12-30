"""Shared pieces for the tests."""

import asyncio
import json

from custom_components.family_shopping_list.shopping_data import ShoppingData
from homeassistant.auth import auth_manager_from_config
from homeassistant.auth.const import GROUP_ID_ADMIN, GROUP_ID_USER
from homeassistant.config_entries import ConfigEntries
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er


async def prepare(hass):
    """Set up accounts, and what they and to-do entities need."""
    hass.config_entries = ConfigEntries(hass, {})
    await hass.config_entries.async_initialize()
    dr.async_setup(hass)
    await dr.async_load(hass, load_empty=True)
    await er.async_load(hass, load_empty=True)
    hass.auth = await auth_manager_from_config(hass, [], [])


def run(tmp_path, scenario, saved=None):
    """Run a scenario with real storage and real Home Assistant accounts."""

    async def main():
        if saved is not None:
            folder = tmp_path / ".storage"
            folder.mkdir()
            (folder / "family_shopping_list").write_text(json.dumps(saved))
        hass = HomeAssistant(str(tmp_path))
        try:
            await prepare(hass)
            leo = await hass.auth.async_create_user("Leo", group_ids=[GROUP_ID_ADMIN])
            sam = await hass.auth.async_create_user("Sam", group_ids=[GROUP_ID_USER])
            data = ShoppingData(hass)
            await data.async_load()
            await scenario(hass, data, leo, sam)
        finally:
            await hass.async_stop(force=True)

    asyncio.run(main())


async def restart(hass):
    data = ShoppingData(hass)
    await data.async_load()
    return data


def add(op_id, item_id, name="Milk", **extra):
    return {"op_id": op_id, "type": "add", "id": item_id, "name": name, **extra}


def check(op_id, item_id, checked=True):
    return {"op_id": op_id, "type": "check", "id": item_id, "checked": checked}


def on_list(household):
    """Return names on the list, with x for the ones checked off."""
    return sorted(
        ("x " if item["wanted"]["checked"] else "") + item["name"]
        for item in household["items"].values()
        if item["wanted"]
    )
