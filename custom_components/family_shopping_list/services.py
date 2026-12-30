"""Actions for administrators: load a household's catalog, or copy one."""

import probatio

from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant, ServiceCall, SupportsResponse, callback
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.service import async_register_admin_service

from .const import DOMAIN, MAX_NAME_LENGTH
from .household import InvalidOp
from .shopping_data import ShoppingData

NAME = probatio.All(cv.string, probatio.Length(min=1, max=MAX_NAME_LENGTH))
NAMES = [NAME]

IMPORT_SCHEMA = probatio.Schema(
    {
        probatio.Required("household"): NAME,
        probatio.Optional("lists", default=list): NAMES,
        probatio.Optional("items", default=dict): {
            NAME: [
                probatio.Any(
                    NAME,
                    {
                        probatio.Required("name"): NAME,
                        probatio.Optional("lists"): NAMES,
                        probatio.Optional("brand"): NAME,
                        probatio.Optional("notes"): NAME,
                    },
                )
            ]
        },
        probatio.Optional("stores", default=dict): {
            NAME: {probatio.Optional("lists"): NAMES, probatio.Optional("order"): NAMES}
        },
    }
)
COPY_SCHEMA = probatio.Schema(
    {
        probatio.Required("household"): NAME,
        probatio.Required("new_household"): NAME,
        probatio.Optional("leave_out", default=list): NAMES,
    }
)


@callback
def async_setup_services(hass: HomeAssistant) -> None:
    """Register the actions."""

    def data() -> ShoppingData:
        for entry in hass.config_entries.async_entries(DOMAIN):
            if entry.state is ConfigEntryState.LOADED:
                return entry.runtime_data
        raise ServiceValidationError("Family Shopping List is not running")

    async def import_items(call: ServiceCall) -> dict:
        try:
            return await data().async_import(call.data)
        except InvalidOp as err:
            raise ServiceValidationError(str(err)) from err

    async def copy_household(call: ServiceCall) -> dict:
        try:
            return await data().async_copy(call.data)
        except InvalidOp as err:
            raise ServiceValidationError(str(err)) from err

    async_register_admin_service(
        hass,
        DOMAIN,
        "import_items",
        import_items,
        schema=IMPORT_SCHEMA,
        supports_response=SupportsResponse.OPTIONAL,
    )
    async_register_admin_service(
        hass,
        DOMAIN,
        "copy_household",
        copy_household,
        schema=COPY_SCHEMA,
        supports_response=SupportsResponse.OPTIONAL,
    )
