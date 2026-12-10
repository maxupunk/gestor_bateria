"""Modo da janela de operação da bateria."""
from __future__ import annotations

from homeassistant.components.select import SelectEntity
from homeassistant.helpers.restore_state import RestoreEntity

from .const import AJUSTE_MODO_PADRAO, DOMAIN
from .core.limites import MODOS
from .entidade import EntidadeGestor


async def async_setup_platform(hass, config, async_add_entities, discovery_info=None):
    if discovery_info is None:
        return
    async_add_entities([ModoLimites(hass.data[DOMAIN])])


class ModoLimites(EntidadeGestor, SelectEntity, RestoreEntity):
    _attr_options = list(MODOS)

    def __init__(self, gestor) -> None:
        super().__init__(gestor, "select", "modo_limites", "Modo de uso da bateria", "mdi:battery-heart-variant")
        self._attr_current_option = AJUSTE_MODO_PADRAO

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        ultimo = await self.async_get_last_state()
        if ultimo is not None and ultimo.state in MODOS:
            self._attr_current_option = ultimo.state
        self.gestor.definir_ajuste("modo_limites", self._attr_current_option)

    async def async_select_option(self, option: str) -> None:
        self._attr_current_option = option
        self.gestor.definir_ajuste("modo_limites", option)
        self.async_write_ha_state()

    @property
    def extra_state_attributes(self):
        return {
            "explicacao": {
                "Longevidade (automático)": "piso fixo (padrão 20%) e teto só o que a noite típica "
                "precisa + margem, até 80%; sobe a 100% a cada N dias para sincronizar.",
                "Capacidade máxima (automático)": "carrega até 100% e descarrega até o mínimo seguro.",
                "Manual": "usa 'Carga máxima (manual)' e 'Descarga mínima (manual)'.",
            }
        }
