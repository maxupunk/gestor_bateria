"""Gestor de Bateria — janela de carga/descarga, teste de saúde e capacidade real.

Configuração mínima em configuration.yaml::

    gestor_bateria:

Opcional::

    gestor_bateria:
      celulas_serie: 15
      capacidade_nominal_ah: 600
      tensao_seguranca: 46.8
      entidades:
        tensao: sensor.anenji_6200w_battery_voltage
        ...  (ver const.ENTIDADES_PADRAO)
"""
from __future__ import annotations

import voluptuous as vol

from homeassistant.const import EVENT_HOMEASSISTANT_STOP
from homeassistant.core import HomeAssistant
from homeassistant.helpers import config_validation as cv, discovery

from .const import CAPACIDADE_NOMINAL_PADRAO, CELULAS_PADRAO, DOMAIN, ENTIDADES_PADRAO, TENSAO_SEGURANCA_PADRAO
from .gestor import GestorBateria

PLATAFORMAS = ("sensor", "binary_sensor", "number", "select", "switch", "button")

CONFIG_SCHEMA = vol.Schema(
    {
        DOMAIN: vol.Any(
            None,
            vol.Schema(
                {
                    vol.Optional("celulas_serie", default=CELULAS_PADRAO): vol.All(int, vol.Range(min=4, max=32)),
                    vol.Optional("capacidade_nominal_ah", default=CAPACIDADE_NOMINAL_PADRAO): vol.Coerce(float),
                    vol.Optional("tensao_seguranca", default=TENSAO_SEGURANCA_PADRAO): vol.Coerce(float),
                    vol.Optional("modo_operacao_automatico"): cv.string,
                    vol.Optional("entidades", default={}): vol.Schema(
                        {vol.Optional(k): cv.entity_id for k in ENTIDADES_PADRAO}
                    ),
                }
            ),
        )
    },
    extra=vol.ALLOW_EXTRA,
)


async def async_setup(hass: HomeAssistant, config: dict) -> bool:
    if DOMAIN not in config:
        return True
    conf = config.get(DOMAIN) or {}
    gestor = GestorBateria(hass, conf)
    hass.data[DOMAIN] = gestor
    await gestor.async_iniciar()

    async def _parar(_event) -> None:
        await gestor.async_parar()

    hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, _parar)
    for plataforma in PLATAFORMAS:
        hass.async_create_task(
            discovery.async_load_platform(hass, plataforma, DOMAIN, {}, config)
        )
    return True
