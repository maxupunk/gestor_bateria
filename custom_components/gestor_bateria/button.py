"""Botões de comando do administrador."""
from __future__ import annotations

from homeassistant.components.button import ButtonEntity

from .const import DOMAIN
from .entidade import EntidadeGestor

BOTOES = (
    ("iniciar_teste", "Iniciar teste de saúde", "mdi:play-circle", "iniciar_teste"),
    ("cancelar_teste", "Cancelar teste de saúde", "mdi:stop-circle", "cancelar_teste"),
    ("retomar_teste", "Retomar teste (devolver controle)", "mdi:play-pause", "retomar_teste"),
    ("sincronizar_agora", "Sincronizar 100% no próximo ciclo", "mdi:battery-sync", "sincronizar_agora"),
    ("recalcular", "Recalcular histórico de uso", "mdi:refresh", "async_calcular_necessidade"),
)


async def async_setup_platform(hass, config, async_add_entities, discovery_info=None):
    if discovery_info is None:
        return
    gestor = hass.data[DOMAIN]
    async_add_entities(Botao(gestor, *b) for b in BOTOES)


class Botao(EntidadeGestor, ButtonEntity):
    def __init__(self, gestor, chave, nome, icone, metodo) -> None:
        super().__init__(gestor, "button", chave, nome, icone)
        self._metodo = metodo

    async def async_press(self) -> None:
        if self._metodo == "iniciar_teste":
            await self.gestor.iniciar_teste("manual")
        else:
            await getattr(self.gestor, self._metodo)()
        if self._metodo == "async_calcular_necessidade":
            await self.gestor._ciclo()
