"""Chaves liga/desliga do Gestor de Bateria."""
from __future__ import annotations

from homeassistant.components.switch import SwitchEntity
from homeassistant.helpers.restore_state import RestoreEntity

from .const import AJUSTES_CHAVE, DOMAIN
from .entidade import EntidadeGestor


async def async_setup_platform(hass, config, async_add_entities, discovery_info=None):
    if discovery_info is None:
        return
    gestor = hass.data[DOMAIN]
    async_add_entities(AjusteChave(gestor, chave, *spec) for chave, spec in AJUSTES_CHAVE.items())


class AjusteChave(EntidadeGestor, SwitchEntity, RestoreEntity):
    def __init__(self, gestor, chave, padrao, nome, icone) -> None:
        super().__init__(gestor, "switch", chave, nome, icone)
        self._attr_is_on = padrao

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        ultimo = await self.async_get_last_state()
        if ultimo is not None and ultimo.state in ("on", "off"):
            self._attr_is_on = ultimo.state == "on"
        self.gestor.definir_ajuste(self._chave, self._attr_is_on)

    async def async_turn_on(self, **kwargs) -> None:
        self._attr_is_on = True
        self.gestor.definir_ajuste(self._chave, True)
        self.async_write_ha_state()

    async def async_turn_off(self, **kwargs) -> None:
        self._attr_is_on = False
        self.gestor.definir_ajuste(self._chave, False)
        self.async_write_ha_state()
