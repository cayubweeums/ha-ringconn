"""Config flow for RingConn."""

from __future__ import annotations

from typing import Any

import voluptuous as vol

from homeassistant.components import bluetooth
from homeassistant.config_entries import ConfigFlow, ConfigFlowResult, OptionsFlow
from homeassistant.const import CONF_NAME
from homeassistant.core import callback
from homeassistant.helpers.device_registry import format_mac
from homeassistant.helpers.selector import TimeSelector

from .const import (
    CONF_DEBUG,
    CONF_HISTORY_RETENTION_DAYS,
    CONF_KEEP_CONNECTED,
    CONF_KEEP_HISTORY_FOREVER,
    CONF_LEAVE_HISTORY,
    CONF_SCAN_INTERVAL,
    CONF_SLEEP_END,
    CONF_SLEEP_SCAN_INTERVAL,
    CONF_SLEEP_START,
    CONF_STEP_SYNC,
    DEFAULT_KEEP_CONNECTED,
    DEFAULT_LEAVE_HISTORY,
    DEFAULT_SLEEP_END,
    DEFAULT_SLEEP_START,
    MAX_HISTORY_RETENTION_DAYS,
    DEFAULT_NAME,
    DEFAULT_SCAN_INTERVAL_MIN,
    DEFAULT_STEP_SYNC,
    DOMAIN,
    MAX_SCAN_INTERVAL_MIN,
    MIN_SCAN_INTERVAL_MIN,
    history_retention_days,
    parse_time_of_day,
    scan_interval_minutes,
    sleep_scan_interval_minutes,
)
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
            options={
                CONF_DEBUG: False,
                CONF_SCAN_INTERVAL: DEFAULT_SCAN_INTERVAL_MIN,
            },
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
            options={
                CONF_DEBUG: False,
                CONF_SCAN_INTERVAL: DEFAULT_SCAN_INTERVAL_MIN,
            },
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
            user_input[CONF_SCAN_INTERVAL] = scan_interval_minutes(user_input)
            user_input[CONF_SLEEP_SCAN_INTERVAL] = sleep_scan_interval_minutes(
                user_input
            )
            return self.async_create_entry(title="", data=user_input)
        current = bool(self.config_entry.options.get(CONF_DEBUG, False))
        interval = scan_interval_minutes(self.config_entry.options)
        keep = bool(self.config_entry.options.get(CONF_KEEP_HISTORY_FOREVER, False))
        days = history_retention_days(
            {**self.config_entry.options, CONF_KEEP_HISTORY_FOREVER: False}
        )
        sleep_start = parse_time_of_day(
            self.config_entry.options.get(CONF_SLEEP_START, DEFAULT_SLEEP_START)
        )
        sleep_end = parse_time_of_day(
            self.config_entry.options.get(CONF_SLEEP_END, DEFAULT_SLEEP_END)
        )
        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_DEBUG, default=current): bool,
                    vol.Required(CONF_SCAN_INTERVAL, default=interval): vol.All(
                        vol.Coerce(int), vol.Range(min=MIN_SCAN_INTERVAL_MIN, max=MAX_SCAN_INTERVAL_MIN)
                    ),
                    vol.Required(CONF_SLEEP_START, default=str(sleep_start or DEFAULT_SLEEP_START)): TimeSelector(),
                    vol.Required(CONF_SLEEP_END, default=str(sleep_end or DEFAULT_SLEEP_END)): TimeSelector(),
                    vol.Required(CONF_SLEEP_SCAN_INTERVAL, default=sleep_scan_interval_minutes(self.config_entry.options)): vol.All(
                        vol.Coerce(int), vol.Range(min=MIN_SCAN_INTERVAL_MIN, max=MAX_SCAN_INTERVAL_MIN)
                    ),
                    vol.Required(CONF_KEEP_CONNECTED, default=bool(self.config_entry.options.get(CONF_KEEP_CONNECTED, DEFAULT_KEEP_CONNECTED))): bool,
                    vol.Required(CONF_STEP_SYNC, default=bool(self.config_entry.options.get(CONF_STEP_SYNC, DEFAULT_STEP_SYNC))): bool,
                    vol.Required(CONF_LEAVE_HISTORY, default=bool(self.config_entry.options.get(CONF_LEAVE_HISTORY, DEFAULT_LEAVE_HISTORY))): bool,
                    vol.Required(CONF_KEEP_HISTORY_FOREVER, default=keep): bool,
                    vol.Required(CONF_HISTORY_RETENTION_DAYS, default=days): vol.All(
                        vol.Coerce(int), vol.Range(min=1, max=MAX_HISTORY_RETENTION_DAYS)
                    ),
                }
            ),
        )
