"""Config flow for the Family Shopping List."""

from typing import Any

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult

from .const import DOMAIN


class FamilyShoppingListConfigFlow(ConfigFlow, domain=DOMAIN):
    """Add the integration. There is nothing to configure."""

    VERSION = 1

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for confirmation, then create the entry."""
        if user_input is not None:
            return self.async_create_entry(title="Family Shopping List", data={})
        return self.async_show_form(step_id="user")
