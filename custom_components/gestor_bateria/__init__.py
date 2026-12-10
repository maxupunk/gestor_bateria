"""Gestor de Bateria — janela de carga/descarga, teste de saúde e capacidade real.

Configure em Configurações → Dispositivos e serviços → Adicionar integração →
Gestor de Bateria. Uma configuração antiga em configuration.yaml (``gestor_bateria:``)
é importada uma única vez para a interface; depois o bloco pode ser removido.
"""
from __future__ import annotations

import voluptuous as vol

from homeassistant.config_entries import SOURCE_IMPORT, ConfigEntry
from homeassistant.const import EVENT_HOMEASSISTANT_STOP
from homeassistant.core import HomeAssistant
from homeassistant.helpers import config_validation as cv, issue_registry as ir

from .const import CAPACIDADE_NOMINAL_PADRAO, CELULAS_PADRAO, DOMAIN, ENTIDADES_PADRAO, TENSAO_SEGURANCA_PADRAO
from .gestor import GestorBateria

PLATAFORMAS = ["sensor", "binary_sensor", "number", "select", "switch", "button"]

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

# o que exige recarregar a integração quando muda nas opções
CHAVES_ESTRUTURA = ("celulas_serie", "capacidade_nominal_ah", "tensao_seguranca", "modo_operacao_automatico",
                    "entidades")


def _estrutura(entry: ConfigEntry) -> dict:
    conf = {**entry.data, **entry.options}
    return {k: conf.get(k) for k in CHAVES_ESTRUTURA}


async def async_setup(hass: HomeAssistant, config: dict) -> bool:
    if DOMAIN in config:
        hass.async_create_task(
            hass.config_entries.flow.async_init(
                DOMAIN, context={"source": SOURCE_IMPORT}, data=dict(config.get(DOMAIN) or {})
            )
        )
        ir.async_create_issue(
            hass,
            DOMAIN,
            "yaml_migrado",
            is_fixable=False,
            severity=ir.IssueSeverity.WARNING,
            translation_key="yaml_migrado",
        )
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    conf = {**entry.data, **entry.options}
    gestor = GestorBateria(hass, conf)
    hass.data[DOMAIN] = gestor
    entry.runtime_data = _estrutura(entry)
    await gestor.async_iniciar()

    async def _parar(_event) -> None:
        await gestor.async_parar()

    entry.async_on_unload(hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, _parar))
    entry.async_on_unload(entry.add_update_listener(_opcoes_atualizadas))
    await hass.config_entries.async_forward_entry_setups(entry, PLATAFORMAS)
    return True


async def _opcoes_atualizadas(hass: HomeAssistant, entry: ConfigEntry) -> None:
    # ajustes do dia a dia vão direto para as entidades; só banco/entidades recarregam
    if _estrutura(entry) != entry.runtime_data:
        await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    ok = await hass.config_entries.async_unload_platforms(entry, PLATAFORMAS)
    if ok:
        gestor: GestorBateria | None = hass.data.pop(DOMAIN, None)
        if gestor is not None:
            await gestor.async_parar()
    return ok
