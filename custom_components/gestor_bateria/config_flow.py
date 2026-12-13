"""Configuração pela interface: instalação, importação do YAML e opções.

O banco (células, capacidade, tensão de segurança) e o mapeamento das entidades
ficam na entrada de configuração; mudar recarrega a integração. Os ajustes do
dia a dia (agenda do teste, limites, carga) continuam sendo entidades
number/switch/select do dispositivo: as telas de opções só gravam nelas, para
que painel, automações e opções mostrem sempre o mesmo valor.
"""
from __future__ import annotations

from typing import Any

import voluptuous as vol

from homeassistant.config_entries import ConfigEntry, ConfigFlow, ConfigFlowResult, OptionsFlow
from homeassistant.core import callback
from homeassistant.data_entry_flow import section
from homeassistant.helpers import selector
from homeassistant.util import dt as dt_util

from .const import (
    AJUSTES_CHAVE,
    AJUSTES_NUMERO,
    CAPACIDADE_NOMINAL_PADRAO,
    CELULAS_PADRAO,
    DOMAIN,
    ENTIDADES_PADRAO,
    GRUPOS_AJUSTES,
    GRUPOS_ENTIDADES,
    MODO_OPERACAO_AUTOMATICO,
    TENSAO_SEGURANCA_PADRAO,
    TITULO,
)
from .core.limites import MODOS


def _schema_banco(atual: dict[str, Any]) -> vol.Schema:
    return vol.Schema(
        {
            vol.Required("celulas_serie", default=int(atual.get("celulas_serie", CELULAS_PADRAO))):
                selector.NumberSelector(selector.NumberSelectorConfig(min=4, max=32, step=1, mode="box")),
            vol.Required("capacidade_nominal_ah",
                         default=float(atual.get("capacidade_nominal_ah", CAPACIDADE_NOMINAL_PADRAO))):
                selector.NumberSelector(selector.NumberSelectorConfig(
                    min=10, max=5000, step=1, mode="box", unit_of_measurement="Ah")),
            vol.Required("tensao_seguranca", default=float(atual.get("tensao_seguranca", TENSAO_SEGURANCA_PADRAO))):
                selector.NumberSelector(selector.NumberSelectorConfig(
                    min=10, max=100, step=0.1, mode="box", unit_of_measurement="V")),
            vol.Required("modo_operacao_automatico",
                         default=atual.get("modo_operacao_automatico", MODO_OPERACAO_AUTOMATICO)):
                selector.TextSelector(),
        }
    )


def _limpar_banco(dados: dict[str, Any]) -> dict[str, Any]:
    return {
        "celulas_serie": int(dados["celulas_serie"]),
        "capacidade_nominal_ah": float(dados["capacidade_nominal_ah"]),
        "tensao_seguranca": float(dados["tensao_seguranca"]),
        "modo_operacao_automatico": str(dados["modo_operacao_automatico"]).strip() or MODO_OPERACAO_AUTOMATICO,
    }


def _schema_entidades(atuais: dict[str, str]) -> vol.Schema:
    campos: dict[Any, Any] = {}
    for grupo, chaves in GRUPOS_ENTIDADES.items():
        sub: dict[Any, Any] = {}
        for chave in chaves:
            padrao = atuais.get(chave) or ENTIDADES_PADRAO[chave]
            dominio = padrao.split(".", 1)[0]
            sub[vol.Optional(chave, description={"suggested_value": padrao})] = selector.EntitySelector(
                selector.EntitySelectorConfig(domain=dominio)
            )
        campos[vol.Required(grupo)] = section(vol.Schema(sub), {"collapsed": grupo != "bateria"})
    return vol.Schema(campos)


def _entidades_do_formulario(dados: dict[str, Any]) -> dict[str, str]:
    """Só guarda o que difere do padrão; campo vazio volta ao padrão."""
    out: dict[str, str] = {}
    for grupo in GRUPOS_ENTIDADES:
        for chave, valor in (dados.get(grupo) or {}).items():
            if valor and valor != ENTIDADES_PADRAO.get(chave):
                out[chave] = valor
    return out


class GestorBateriaConfigFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 1

    def __init__(self) -> None:
        self._banco: dict[str, Any] = {}

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        await self.async_set_unique_id(DOMAIN)
        self._abort_if_unique_id_configured()
        if user_input is not None:
            self._banco = _limpar_banco(user_input)
            return await self.async_step_entidades()
        return self.async_show_form(step_id="user", data_schema=_schema_banco({}))

    async def async_step_entidades(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if user_input is not None:
            return self.async_create_entry(
                title=TITULO, data={**self._banco, "entidades": _entidades_do_formulario(user_input)}
            )
        return self.async_show_form(step_id="entidades", data_schema=_schema_entidades({}))

    async def async_step_import(self, conf: dict[str, Any]) -> ConfigFlowResult:
        """Migra a configuração de configuration.yaml (uma única vez)."""
        await self.async_set_unique_id(DOMAIN)
        self._abort_if_unique_id_configured()
        dados = {
            "celulas_serie": int(conf.get("celulas_serie", CELULAS_PADRAO)),
            "capacidade_nominal_ah": float(conf.get("capacidade_nominal_ah", CAPACIDADE_NOMINAL_PADRAO)),
            "tensao_seguranca": float(conf.get("tensao_seguranca", TENSAO_SEGURANCA_PADRAO)),
            "modo_operacao_automatico": conf.get("modo_operacao_automatico", MODO_OPERACAO_AUTOMATICO),
            "entidades": dict(conf.get("entidades") or {}),
        }
        return self.async_create_entry(title=TITULO, data=dados)

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        return GestorBateriaOptionsFlow()


def _fmt(dt) -> str:
    if dt is None:
        return "—"
    return dt_util.as_local(dt).strftime("%d/%m/%Y %H:%M")


class GestorBateriaOptionsFlow(OptionsFlow):
    """Menu: resumo do estado + agenda do teste, limites, carga, banco e entidades."""

    @property
    def _gestor(self):
        return self.hass.data.get(DOMAIN)

    def _resumo(self) -> dict[str, str]:
        g = self._gestor
        if g is None:
            return {k: "—" for k in ("capacidade", "saude", "fase", "ultimo_teste", "proximo_teste",
                                     "proxima_sync", "janela", "modo")}
        from .gestor import _dt

        comb = g.capacidade_combinada()
        t = g.teste
        return {
            "capacidade": f"{comb[0]:.0f} ± {comb[1]:.0f} Ah" if comb else "ainda não medida",
            "saude": f"{100.0 * comb[0] / g.nominal_ah:.0f}%" if comb else "—",
            "fase": f"{t.fase} (pausado)" if t.ativo and t.pausado else t.fase,
            "ultimo_teste": _fmt(_dt(g.dados.get("ultimo_teste"))),
            "proximo_teste": _fmt(g.proximo_teste()) if g.a("teste_periodico") else "teste periódico desligado",
            "proxima_sync": _fmt(g.proxima_sync()),
            "janela": f"{g.janela.descarga_min:.0f}% a {g.janela.carga_max:.0f}% ({g.janela.motivo})",
            "modo": str(g.a("modo_limites")),
        }

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        return self.async_show_menu(
            step_id="init",
            menu_options=[*GRUPOS_AJUSTES.keys(), "banco", "entidades"],
            description_placeholders=self._resumo(),
        )

    # --- ajustes (gravados nas entidades do dispositivo) ----------------
    def _schema_ajustes(self, grupo: str) -> vol.Schema:
        g = self._gestor
        campos: dict[Any, Any] = {}
        for chave in GRUPOS_AJUSTES[grupo]:
            valor = g.a(chave) if g else None
            if chave == "modo_limites":
                campos[vol.Required(chave, default=valor or MODOS[0])] = selector.SelectSelector(
                    selector.SelectSelectorConfig(options=list(MODOS), mode="list")
                )
            elif chave in AJUSTES_CHAVE:
                campos[vol.Required(chave, default=bool(valor if valor is not None else AJUSTES_CHAVE[chave][0]))] = (
                    selector.BooleanSelector()
                )
            else:
                padrao, minimo, maximo, passo, unidade, *_ = AJUSTES_NUMERO[chave]
                campos[vol.Required(chave, default=valor if valor is not None else padrao)] = selector.NumberSelector(
                    selector.NumberSelectorConfig(min=minimo, max=maximo, step=passo, mode="box",
                                                  unit_of_measurement=unidade)
                )
        return vol.Schema(campos)

    async def _gravar_ajustes(self, valores: dict[str, Any]) -> None:
        for chave, valor in valores.items():
            if chave == "modo_limites":
                await self.hass.services.async_call(
                    "select", "select_option", {"entity_id": f"select.{DOMAIN}_{chave}", "option": valor}, blocking=True
                )
            elif chave in AJUSTES_CHAVE:
                await self.hass.services.async_call(
                    "switch", "turn_on" if valor else "turn_off", {"entity_id": f"switch.{DOMAIN}_{chave}"}, blocking=True
                )
            else:
                await self.hass.services.async_call(
                    "number", "set_value", {"entity_id": f"number.{DOMAIN}_{chave}", "value": valor}, blocking=True
                )

    async def _passo_ajustes(self, grupo: str, user_input: dict[str, Any] | None) -> ConfigFlowResult:
        if user_input is not None:
            await self._gravar_ajustes(user_input)
            return self.async_create_entry(data=dict(self.config_entry.options))
        return self.async_show_form(
            step_id=grupo, data_schema=self._schema_ajustes(grupo), description_placeholders=self._resumo()
        )

    async def async_step_teste(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        return await self._passo_ajustes("teste", user_input)

    async def async_step_limites(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        return await self._passo_ajustes("limites", user_input)

    async def async_step_carga(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        return await self._passo_ajustes("carga", user_input)

    async def async_step_reserva(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        return await self._passo_ajustes("reserva", user_input)

    # --- estrutura (recarrega a integração) ------------------------------
    def _atual(self) -> dict[str, Any]:
        return {**self.config_entry.data, **self.config_entry.options}

    async def async_step_banco(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if user_input is not None:
            return self.async_create_entry(data={**self.config_entry.options, **_limpar_banco(user_input)})
        return self.async_show_form(step_id="banco", data_schema=_schema_banco(self._atual()))

    async def async_step_entidades(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if user_input is not None:
            return self.async_create_entry(
                data={**self.config_entry.options, "entidades": _entidades_do_formulario(user_input)}
            )
        return self.async_show_form(
            step_id="entidades", data_schema=_schema_entidades(self._atual().get("entidades") or {})
        )
