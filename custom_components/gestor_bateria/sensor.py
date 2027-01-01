"""Sensores de leitura do Gestor de Bateria."""
from __future__ import annotations

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity, SensorStateClass
from homeassistant.util import dt as dt_util

from .const import DOMAIN
from .core import capacidade, ocv
from .entidade import EntidadeGestor
from .gestor import _dt


async def async_setup_entry(hass, entry, async_add_entities):
    g = hass.data[DOMAIN]
    async_add_entities([
        LimiteCarga(g), LimiteDescarga(g), Capacidade(g), Saude(g), EnergiaTotal(g),
        NecessidadeNoturna(g), FaseTeste(g), PrecisaoTeste(g), SocOcv(g), Repouso(g),
        ProximaSync(g), ProximoTeste(g), CargaPlanejada(g), GravacoesHoje(g),
    ])


class _Base(EntidadeGestor, SensorEntity):
    def __init__(self, g, chave, nome, icone=None, unidade=None, classe=None, estado=None, precisao=None):
        super().__init__(g, "sensor", chave, nome, icone)
        self._attr_native_unit_of_measurement = unidade
        self._attr_device_class = classe
        self._attr_state_class = estado
        if precisao is not None:
            self._attr_suggested_display_precision = precisao


class LimiteCarga(_Base):
    def __init__(self, g):
        super().__init__(g, "limite_carga", "Limite de carga", "mdi:battery-arrow-up-outline", "%",
                         estado=SensorStateClass.MEASUREMENT, precisao=0)

    @property
    def native_value(self):
        return self.gestor.janela.carga_max

    @property
    def extra_state_attributes(self):
        return {"motivo": self.gestor.janela.motivo, "modo": self.gestor.a("modo_limites"),
                "sincronizacao_pendente": self.gestor.sync_pendente()}


class LimiteDescarga(_Base):
    def __init__(self, g):
        super().__init__(g, "limite_descarga", "Limite de descarga", "mdi:battery-arrow-down-outline", "%",
                         estado=SensorStateClass.MEASUREMENT, precisao=0)

    @property
    def native_value(self):
        return self.gestor.janela.descarga_min

    @property
    def extra_state_attributes(self):
        return {"motivo": self.gestor.janela.motivo, "minimo_seguro": self.gestor.a("soc_min_seguro")}


class Capacidade(_Base):
    def __init__(self, g):
        super().__init__(g, "capacidade_real", "Capacidade real", "mdi:battery-high", "Ah",
                         estado=SensorStateClass.MEASUREMENT, precisao=0)

    @property
    def native_value(self):
        comb = self.gestor.capacidade_combinada()
        return comb[0] if comb else None

    @property
    def extra_state_attributes(self):
        comb = self.gestor.capacidade_combinada()
        ests = [
            e for e in self.gestor.dados.get("estimativas", [])
            if capacidade.capacidade_plausivel(float(e.get("capacidade_ah") or 0), self.gestor.nominal_ah)
        ]
        return {
            "incerteza_ah": comb[1] if comb else None,
            "medicoes": len(ests),
            "capacidade_no_vsoc": self.gestor.leitura.get("cap_vsoc"),
            "nominal_ah": self.gestor.nominal_ah,
            "ultimas_medicoes": [
                f"{_dt(e['quando']):%d/%m %H:%M}: {e['capacidade_ah']:.0f} ± {e['sigma_ah']:.0f} Ah "
                f"({'teste' if e.get('teste') else e['sentido']}, ΔSoC {e['delta_soc']:.0f}%)"
                for e in ests[-8:] if _dt(e.get("quando"))
            ],
            "ultimo_teste": self.gestor.dados.get("ultimo_resultado"),
        }


class Saude(_Base):
    def __init__(self, g):
        super().__init__(g, "saude", "Saúde (SoH)", "mdi:heart-pulse", "%",
                         estado=SensorStateClass.MEASUREMENT, precisao=0)

    @property
    def native_value(self):
        comb = self.gestor.capacidade_combinada()
        return round(100.0 * comb[0] / self.gestor.nominal_ah, 1) if comb else None


class EnergiaTotal(_Base):
    def __init__(self, g):
        super().__init__(g, "energia_total", "Energia total (100%→0%)", "mdi:lightning-bolt", "kWh",
                         SensorDeviceClass.ENERGY_STORAGE, SensorStateClass.MEASUREMENT, precisao=1)

    @property
    def native_value(self):
        comb = self.gestor.capacidade_combinada()
        cap = comb[0] if comb else self.gestor.capacidade_de_trabalho()
        return round(cap * self.gestor.v_nominal / 1000.0, 2)

    @property
    def extra_state_attributes(self):
        g = self.gestor
        cap = g.capacidade_de_trabalho()
        j = g.janela
        return {"energia_na_janela_kwh": round(cap * g.v_nominal / 1000.0 * (j.carga_max - j.descarga_min) / 100.0, 2),
                "tensao_nominal": g.v_nominal}


class NecessidadeNoturna(_Base):
    def __init__(self, g):
        super().__init__(g, "necessidade_noturna", "Uso típico por noite (P80)", "mdi:weather-night", "%",
                         estado=SensorStateClass.MEASUREMENT, precisao=0)

    @property
    def native_value(self):
        return (self.gestor.dados.get("necessidade") or {}).get("pct")

    @property
    def extra_state_attributes(self):
        n = self.gestor.dados.get("necessidade") or {}
        return {"ah": n.get("ah"), "kwh": n.get("kwh"), "noites_validas": n.get("noites"),
                "noites": n.get("detalhes"), "calculado": n.get("calculado")}


class FaseTeste(_Base):
    def __init__(self, g):
        super().__init__(g, "teste_fase", "Teste de saúde", "mdi:clipboard-pulse")

    @property
    def native_value(self):
        t = self.gestor.teste
        return f"{t.fase} (pausado)" if t.ativo and t.pausado else t.fase

    @property
    def extra_state_attributes(self):
        g = self.gestor
        t = g.teste
        topo = t.ancora_topo or {}
        L = g.leitura
        descarregado = None
        if topo and L.get("ah_saida") is not None:
            descarregado = round(L["ah_saida"] - topo.get("ah_saida", 0)
                                 - (L.get("ah_entrada", 0) - topo.get("ah_entrada", 0)) * capacidade.ETA_COULOMB_CARGA, 1)
        return {
            "inicio": t.inicio,
            "fase_desde": t.fase_desde,
            "descarregar_ate": t.soc_alvo,
            "soc_contado": g.soc_contado_teste,
            "ah_descarregados": descarregado,
            "repouso_h": round(g.detector.horas(dt_util.now()), 2),
            "pausado": t.pausado,
            "motivo_pausa": t.motivo_pausa or None,
            "motivo_fim_descarga": t.motivo_fim_descarga or None,
            "origem": t.origem,
            "ultimo_resultado": g.dados.get("ultimo_resultado"),
            "eventos": [f"{e['quando']} {e['tipo']}: {e['texto']}" for e in g.dados.get("eventos", [])[-12:]],
        }


class PrecisaoTeste(_Base):
    def __init__(self, g):
        super().__init__(g, "teste_precisao", "Precisão esperada do teste", "mdi:target-variant", "%",
                         estado=SensorStateClass.MEASUREMENT, precisao=1)

    @property
    def native_value(self):
        alvo = float(self.gestor.a("teste_soc_alvo"))
        sig = ocv.sigma_soc_em(alvo + 0.01, self.gestor.celulas)
        return round(100 * capacidade.incerteza_esperada(alvo, sig), 1)

    @property
    def extra_state_attributes(self):
        tabela = {}
        for alvo in (10, 15, 20, 30, 50):
            sig = ocv.sigma_soc_em(alvo + 0.01, self.gestor.celulas)
            tabela[f"{alvo}%"] = f"±{100 * capacidade.incerteza_esperada(alvo, sig):.1f}%"
        return {"por_alvo": tabela,
                "explicacao": "incerteza (1σ) da capacidade medida descarregando de 100% até o alvo e "
                              "lendo a OCV após o repouso; no patamar plano do LFP (30–80%) a OCV quase não muda."}


class SocOcv(_Base):
    def __init__(self, g):
        super().__init__(g, "soc_ocv", "SoC pela tensão em repouso", "mdi:battery-check", "%",
                         SensorDeviceClass.BATTERY, SensorStateClass.MEASUREMENT, precisao=0)

    @property
    def native_value(self):
        return (self.gestor.dados.get("soc_ocv") or {}).get("soc")

    @property
    def extra_state_attributes(self):
        s = self.gestor.dados.get("soc_ocv") or {}
        return {"incerteza": s.get("sigma"), "ocv": s.get("ocv"), "medido_em": s.get("quando"),
                "apos": s.get("apos")}


class Repouso(_Base):
    def __init__(self, g):
        super().__init__(g, "repouso", "Bateria em repouso há", "mdi:timer-sand", "h",
                         SensorDeviceClass.DURATION, SensorStateClass.MEASUREMENT, precisao=1)

    @property
    def native_value(self):
        return round(self.gestor.detector.horas(dt_util.now()), 2)


class ProximaSync(_Base):
    def __init__(self, g):
        super().__init__(g, "proxima_sincronizacao", "Próxima sincronização 100%", "mdi:calendar-sync",
                         classe=SensorDeviceClass.TIMESTAMP)

    @property
    def native_value(self):
        return self.gestor.proxima_sync()

    @property
    def extra_state_attributes(self):
        g = self.gestor
        return {"ultima": g.dados.get("ultima_sync"), "desvio_vsoc_na_ultima": g.dados.get("drift_sync"),
                "intervalo_efetivo_dias": g.intervalo_sync_efetivo(), "pendente": g.sync_pendente()}


class ProximoTeste(_Base):
    def __init__(self, g):
        super().__init__(g, "proximo_teste", "Próximo teste de saúde", "mdi:calendar-check",
                         classe=SensorDeviceClass.TIMESTAMP)

    @property
    def native_value(self):
        return self.gestor.proximo_teste()

    @property
    def extra_state_attributes(self):
        return {"ultimo": self.gestor.dados.get("ultimo_teste")}


class CargaPlanejada(_Base):
    def __init__(self, g):
        super().__init__(g, "carga_corrente", "Carga: corrente planejada", "mdi:current-dc", "A",
                         SensorDeviceClass.CURRENT, SensorStateClass.MEASUREMENT, precisao=0)

    @property
    def native_value(self):
        d = self.gestor.decisao_carga
        return d.alvo_a if d else None

    @property
    def extra_state_attributes(self):
        g = self.gestor
        d = g.decisao_carga
        perfil = g.dados.get("perfil_carga") or {}
        base = {
            "fator_previsao": round(g.fator_previsao(), 2),
            "producao_tipica_kwh": perfil.get("producao_tipica_kwh"),
            "calibracao_previsao": perfil.get("calibracao_previsao"),
            "perfil_excedente_w": perfil.get("excedente_w"),
            "excedente_medidor_w": g.excedente_medidor_w,
            "fluxo_medidor": g.fluxo_medidor,
            "freio_termico": g.carga_est.freio_termico,
            "ultimas_gravacoes": g.carga_est.historico[-8:],
        }
        if d is None:
            return base
        return {
            "motivo": d.motivo,
            "ritmo_necessario_a": d.plano_a,
            "falta_ah": d.falta_ah,
            "horas_ate_meta": d.horas,
            "excedente_a": d.excedente_a,
            "alcanca_so_com_sol": d.viavel,
            **base,
        }


class GravacoesHoje(_Base):
    def __init__(self, g):
        super().__init__(g, "carga_gravacoes", "Carga: gravações no inversor hoje", "mdi:chip", None,
                         estado=SensorStateClass.MEASUREMENT, precisao=0)

    @property
    def native_value(self):
        c = self.gestor.carga_est
        return c.gravacoes if c.dia == dt_util.now().date().isoformat() else 0
