"""Config flow for RingConn."""

from __future__ import annotations

from typing import Any

import voluptuous as vol

from homeassistant.components import bluetooth
from homeassistant.config_entries import ConfigFlow, ConfigFlowResult, OptionsFlow
from homeassistant.const import CONF_NAME
from homeassistant.core import callback
from homeassistant.helpers.device_registry import format_mac

from .const import CONF_DEBUG, DEFAULT_NAME, DOMAIN
from .protocol import is_ringconn_name


class RingConnConfigFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 1

    def __init__(self) -> None:
        self._discovery_info: bluetooth.BluetoothServiceInfoBleak | None = None

    async def async_step_bluetooth(
        self, discovery_info: bluetooth.BluetoothServiceInfoBleak
    ) -> ConfigFlowResult:
        if not is_ringconn_name(discovery_info.name):
            return self.async_abort(reason="not_supported")
        await self.async_set_unique_id(format_mac(discovery_info.address))
        self._abort_if_unique_id_configured()
        self._discovery_info = discovery_info
        self.context["title_placeholders"] = {
            "name": discovery_info.name or discovery_info.address
        }
        return await self.async_step_bluetooth_confirm()

    async def async_step_bluetooth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        assert self._discovery_info is not None
        if user_input is None:
            return self.async_show_form(
                step_id="bluetooth_confirm",
                description_placeholders={
                    "name": self._discovery_info.name or self._discovery_info.address
                },
            )
        name = user_input.get(CONF_NAME) or self._discovery_info.name or DEFAULT_NAME
        return self.async_create_entry(
            title=name,
            data={
                "address": self._discovery_info.address,
                "name": name,
            },
            options={CONF_DEBUG: False},
        )

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        if user_input is None:
            return self.async_show_form(
                step_id="user",
                data_schema=vol.Schema(
                    {
                        vol.Required("address"): str,
                        vol.Optional(CONF_NAME, default=DEFAULT_NAME): str,
                    }
                ),
            )
        await self.async_set_unique_id(format_mac(user_input["address"]))
        self._abort_if_unique_id_configured()
        return self.async_create_entry(
            title=user_input.get(CONF_NAME) or DEFAULT_NAME,
            data={
                "address": user_input["address"],
                "name": user_input.get(CONF_NAME) or DEFAULT_NAME,
            },
            options={CONF_DEBUG: False},
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: Any) -> OptionsFlow:
        return RingConnOptionsFlow()


class RingConnOptionsFlow(OptionsFlow):
    """Debug capture is off until the installer turns it on."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        if user_input is not None:
            return self.async_create_entry(title="", data=user_input)
        current = bool(self.config_entry.options.get(CONF_DEBUG, False))
        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_DEBUG, default=current): bool,
                }
            ),
        )
