"""The SmartCocoon integration."""

from asyncio import timeout
from datetime import timedelta
import logging
from typing import override

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_EMAIL, CONF_SCAN_INTERVAL, Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.entity import EntityDescription
from homeassistant.helpers.update_coordinator import (
    CoordinatorEntity,
    DataUpdateCoordinator,
    UpdateFailed,
)

from .api import SmartCocoonAPI, SmartCocoonAuthError
from .api.fan import Fan as SmartCocoonFan
from .api.room import Room as SmartCocoonRoom
from .api.system import System as SmartCocoonSystem
from .const import (
    CONF_AUTHORIZATION,
    CONF_FANS,
    CONF_SAVE_RESPONSES,
    CONF_SYSTEMS,
    CONF_TIMEOUT,
    CONFIGURATION_URL,
    DATA_COORDINATOR,
    DEFAULT_SAVE_LOCATION,
    DEFAULT_SAVE_RESPONSES,
    DEVICE_MANUFACTURER,
    DOMAIN,
    UNDO_UPDATE_LISTENER,
    ScanInterval,
    Timeout,
)
from .util import generate_device_identifier

PLATFORMS = (
    Platform.BINARY_SENSOR,
    Platform.FAN,
    Platform.NUMBER,
    Platform.SELECT,
)

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(hass: HomeAssistant, config_entry: ConfigEntry) -> bool:
    """Set up a config entry."""
    data = config_entry.data
    options = config_entry.options

    conf_systems = options.get(CONF_SYSTEMS, data.get(CONF_SYSTEMS, []))
    conf_fans = options.get(CONF_FANS, data.get(CONF_FANS, []))
    conf_identifiers = [
        generate_device_identifier(conf_id) for conf_id in conf_systems + conf_fans
    ]

    device_registry = dr.async_get(hass)
    device_entries = dr.async_entries_for_config_entry(
        registry=device_registry,
        config_entry_id=config_entry.entry_id,
    )
    for device_entry in device_entries:
        orphan_identifiers = [
            bool(device_identifier not in conf_identifiers)
            for device_identifier in device_entry.identifiers
        ]
        if all(orphan_identifiers):
            device_registry.async_remove_device(device_entry.id)

    api = SmartCocoonAPI(
        authorization=data[CONF_AUTHORIZATION],
        save_location=DEFAULT_SAVE_LOCATION
        if options.get(CONF_SAVE_RESPONSES, DEFAULT_SAVE_RESPONSES)
        else None,
    )

    async def async_update_data() -> list[SmartCocoonSystem]:
        """Fetch data from API endpoint.

        This is the place to pre-process the data to lookup tables
        so entities can quickly look up their data.
        """
        try:
            async with timeout(
                options.get(CONF_TIMEOUT, data.get(CONF_TIMEOUT, Timeout.DEFAULT))
            ):
                return await api.update(target_systems=conf_systems)
        except SmartCocoonAuthError as exception:
            raise ConfigEntryAuthFailed from exception
        except Exception as exception:
            raise UpdateFailed(
                f"{type(exception).__name__} while communicating with API: {exception}"
            ) from exception

    coordinator = SmartCocoonDataUpdateCoordinator(
        hass=hass,
        logger=_LOGGER,
        config_entry=config_entry,
        name=f"SmartCocoon ({data[CONF_EMAIL]})",
        update_method=async_update_data,
        update_interval=timedelta(
            seconds=options.get(CONF_SCAN_INTERVAL, ScanInterval.DEFAULT)
        ),
    )
    await coordinator.async_config_entry_first_refresh()

    hass.data.setdefault(DOMAIN, {})
    hass.data[DOMAIN][config_entry.entry_id] = {
        CONF_SYSTEMS: conf_systems,
        CONF_FANS: conf_fans,
        DATA_COORDINATOR: coordinator,
        UNDO_UPDATE_LISTENER: config_entry.add_update_listener(async_update_listener),
    }

    await hass.config_entries.async_forward_entry_setups(config_entry, PLATFORMS)

    return True


async def async_unload_entry(hass: HomeAssistant, config_entry: ConfigEntry) -> bool:
    """Unload a config entry."""
    unload_ok = await hass.config_entries.async_unload_platforms(
        entry=config_entry,
        platforms=PLATFORMS,
    )
    if unload_ok:
        hass.data[DOMAIN][config_entry.entry_id][UNDO_UPDATE_LISTENER]()
        hass.data[DOMAIN].pop(config_entry.entry_id)

    return unload_ok


async def async_update_listener(hass: HomeAssistant, config_entry: ConfigEntry) -> None:
    """Handle options update."""
    await hass.config_entries.async_reload(config_entry.entry_id)


class SmartCocoonDataUpdateCoordinator(DataUpdateCoordinator[list[SmartCocoonSystem]]):
    """Class to manage fetching data from single endpoint."""

    @override
    async def _async_update_data(self) -> list[SmartCocoonSystem]:
        """Fetch the latest data from the source."""
        if self.update_method is None:
            raise NotImplementedError("Update method not implemented")
        return await self.update_method()


class SmartCocoonEntity(CoordinatorEntity[SmartCocoonDataUpdateCoordinator]):
    """Representation of a SmartCocoon entity."""

    def __init__(
        self,
        coordinator: SmartCocoonDataUpdateCoordinator,
        system_id: int,
        room_id: int,
        fan_id: int,
        entity_description: EntityDescription | None = None,
    ) -> None:
        """Initialize the device."""
        super().__init__(coordinator)
        self.system_id = system_id
        self.room_id = room_id
        self.fan_id = fan_id
        if entity_description:
            self.entity_description = entity_description

    @property
    def system(self) -> SmartCocoonSystem | None:
        """Return a SmartCocoonSystem object."""
        systems = {system.id: system for system in self.coordinator.data}
        return systems.get(self.system_id)

    @property
    def room(self) -> SmartCocoonRoom | None:
        """Return a SmartCocoonRoom object."""
        rooms = {room.id: room for room in self.system.rooms} if self.system else {}
        return rooms.get(self.room_id)

    @property
    def fan(self) -> SmartCocoonFan | None:
        """Return a SmartCocoonFan object."""
        fans = {fan.id: fan for fan in self.room.fans} if self.room else {}
        return fans.get(self.fan_id)

    @property
    @override
    def available(self) -> bool:
        """Return True if entity is available."""
        return all(
            [
                super().available,
                self.fan and self.fan.connected,
            ]
        )

    @property
    @override
    def device_info(self) -> dr.DeviceInfo | None:
        """Return device specific attributes.

        Implemented by platform classes.
        """
        if self.fan and self.fan.id and self.room:
            return dr.DeviceInfo(
                configuration_url=CONFIGURATION_URL,
                identifiers={generate_device_identifier(self.fan.id)},
                manufacturer=DEVICE_MANUFACTURER,
                model=self.fan.model_name,
                name=self.fan.name,
                serial_number=self.fan.fan_id,
                suggested_area=self.room.name,
                sw_version=self.fan.firmware_version,
            )
        return None

    @property
    @override
    def name(self) -> str | None:
        """Return the name of the entity."""
        name = self.fan.name if self.fan else None
        if description := self.entity_description.name:
            return f"{name} {description}"
        return name

    @property
    @override
    def unique_id(self) -> str | None:
        """Return a unique ID."""
        unique_id = self.fan.fan_id if self.fan else None
        if (key := self.entity_description.key) and key != "fan":
            return f"{unique_id}-{key}"
        return unique_id
