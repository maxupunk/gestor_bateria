"""Base comum das entidades do Gestor de Bateria."""
from __future__ import annotations

from homeassistant.core import callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity import Entity

from .const import DOMAIN, SINAL_ATUALIZAR, TITULO


class EntidadeGestor(Entity):
    """Entidade sem polling, com entity_id e unique_id estáveis em português."""

    _attr_should_poll = False

    def __init__(self, gestor, plataforma: str, chave: str, nome: str, icone: str | None = None) -> None:
        self.gestor = gestor
        self._chave = chave
        self._attr_unique_id = f"{DOMAIN}_{chave}"
        self._attr_name = f"Gestor Bateria {nome}"
        self.entity_id = f"{plataforma}.{DOMAIN}_{chave}"
        if icone:
            self._attr_icon = icone
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, DOMAIN)},
            name=TITULO,
            manufacturer="maxupunk",
            model="Gestor de bateria LFP",
            entry_type=DeviceEntryType.SERVICE,
            configuration_url="https://github.com/maxupunk/gestor_bateria",
        )

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(
            async_dispatcher_connect(self.hass, SINAL_ATUALIZAR, self._atualizado)
        )

    @callback
    def _atualizado(self) -> None:
        self.async_write_ha_state()
