"""Ajustes numéricos do Gestor de Bateria (persistem entre reinícios)."""
from __future__ import annotations

from homeassistant.components.number import NumberMode, RestoreNumber

from .const import AJUSTES_NUMERO, DOMAIN
from .entidade import EntidadeGestor


async def async_setup_platform(hass, config, async_add_entities, discovery_info=None):
    if discovery_info is None:
        return
    gestor = hass.data[DOMAIN]
    async_add_entities(AjusteNumero(gestor, chave, *spec) for chave, spec in AJUSTES_NUMERO.items())


class AjusteNumero(EntidadeGestor, RestoreNumber):
    _attr_mode = NumberMode.BOX

    def __init__(self, gestor, chave, padrao, minimo, maximo, passo, unidade, nome, icone):
        super().__init__(gestor, "number", chave, nome, icone)
        self._attr_native_min_value = minimo
        self._attr_native_max_value = maximo
        self._attr_native_step = passo
        self._attr_native_unit_of_measurement = unidade
        self._attr_native_value = padrao

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        ultimo = await self.async_get_last_number_data()
        if ultimo is not None and ultimo.native_value is not None:
            valor = min(max(ultimo.native_value, self._attr_native_min_value), self._attr_native_max_value)
            self._attr_native_value = valor
        self.gestor.definir_ajuste(self._chave, self._attr_native_value)

    async def async_set_native_value(self, value: float) -> None:
        self._attr_native_value = value
        self.gestor.definir_ajuste(self._chave, value)
        self.async_write_ha_state()
