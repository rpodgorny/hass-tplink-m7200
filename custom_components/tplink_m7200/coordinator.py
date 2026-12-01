"""Poll the modem and hand a decoded Snapshot to entities."""

from __future__ import annotations

import logging
from datetime import timedelta

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api import M7200Client, M7200Error
from .const import DOMAIN
from .status import Snapshot, decode

_LOGGER = logging.getLogger(__name__)

type M7200ConfigEntry = ConfigEntry[M7200Coordinator]


class M7200Coordinator(DataUpdateCoordinator[Snapshot]):
    def __init__(self, hass: HomeAssistant, client: M7200Client) -> None:
        super().__init__(
            hass, _LOGGER, name=DOMAIN, update_interval=timedelta(seconds=30)
        )
        self.client = client

    async def _async_update_data(self) -> Snapshot:
        try:
            # ponytail: re-login every cycle — no token-TTL tracking. If the
            # device rate-limits logins, cache self.client.token and re-login
            # only on error. status alone carries signal, data counters,
            # speeds, battery, etc.
            await self.client.login()
            return decode(await self.client.get_status())
        except M7200Error as err:
            raise UpdateFailed(str(err)) from err
