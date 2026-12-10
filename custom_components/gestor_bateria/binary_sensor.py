"""Sinais que as automações do inversor consultam."""
from __future__ import annotations

from homeassistant.components.binary_sensor import BinarySensorEntity

from .const import DOMAIN
from .entidade import EntidadeGestor


async def async_setup_platform(hass, config, async_add_entities, discovery_info=None):
    if discovery_info is None:
        return
    g = hass.data[DOMAIN]
    async_add_entities([
        TesteEmAndamento(g),
        Permissao(g, "carga_permitida", "Carga permitida", "mdi:battery-charging", "carga"),
        Permissao(g, "descarga_permitida", "Descarga permitida", "mdi:battery-minus", "descarga"),
    ])


class TesteEmAndamento(EntidadeGestor, BinarySensorEntity):
    def __init__(self, g) -> None:
        super().__init__(g, "binary_sensor", "teste_em_andamento", "Teste em andamento", "mdi:test-tube")

    @property
    def is_on(self) -> bool:
        return self.gestor.teste.ativo

    @property
    def extra_state_attributes(self):
        t = self.gestor.teste
        return {
            "fase": t.fase,
            "pausado": t.pausado,
            "motivo_pausa": t.motivo_pausa or None,
            "regras_suspensas": t.ativo,
        }


class Permissao(EntidadeGestor, BinarySensorEntity):
    def __init__(self, g, chave, nome, icone, tipo) -> None:
        super().__init__(g, "binary_sensor", chave, nome, icone)
        self._tipo = tipo

    @property
    def is_on(self) -> bool:
        if self._tipo == "carga":
            return self.gestor.carga_permitida
        return self.gestor.descarga_permitida

    @property
    def extra_state_attributes(self):
        j = self.gestor.janela
        return {
            "limite": j.carga_max if self._tipo == "carga" else j.descarga_min,
            "soc": self.gestor.leitura.get("soc"),
            "motivo": j.motivo,
        }
