"""Family Shopping List: shared lists that keep working without a signal."""

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.event import async_track_time_change
from homeassistant.helpers.typing import ConfigType
from homeassistant.loader import async_get_integration

from .alexa import AlexaImport
from .const import CLEAR_HOUR, DOMAIN
from .services import async_setup_services
from .shopping_data import ShoppingData
from .views import AppView, SyncView, load_app_files

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

type ShoppingConfigEntry = ConfigEntry[ShoppingData]


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register the web addresses. Home Assistant cannot remove them later."""
    integration = await async_get_integration(hass, DOMAIN)
    files = await hass.async_add_executor_job(load_app_files, str(integration.version))
    hass.http.register_view(AppView(files))
    hass.http.register_view(SyncView())
    async_setup_services(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ShoppingConfigEntry) -> bool:
    """Load the list."""
    data = ShoppingData(hass)
    await data.async_load()
    entry.runtime_data = data
    await data.async_clear_checked()
    entry.async_on_unload(
        async_track_time_change(
            hass, data.async_clear_checked, hour=CLEAR_HOUR, minute=0, second=0
        )
    )
    entry.async_on_unload(AlexaImport(hass, data).async_start())
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ShoppingConfigEntry) -> bool:
    """Stop syncing. The saved list stays on disk."""
    return True
