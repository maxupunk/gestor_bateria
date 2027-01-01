"""Orquestrador do Gestor de Bateria (camada Home Assistant).

Responsabilidades
-----------------
* Lê tensão, corrente, Ah e o vSoC do inversor a cada 30 s.
* Âncoras de SoC: TOPO na sincronização 100 % do vSoC; FUNDO na OCV após
  repouso em SoC baixo. Entre âncoras opostas calcula a capacidade real
  (passivamente, no uso normal) — ver ``core/capacidade.py``.
* Teste de saúde exclusivo (``core/teste.py``): enquanto roda, publica
  ``binary_sensor.gestor_bateria_teste_em_andamento`` para as outras regras se
  absterem, e comanda o inversor ele mesmo. Comando manual do administrador
  pausa o teste.
* Janela de operação (``core/limites.py``) com histerese, publicada como
  ``binary_sensor.gestor_bateria_carga_permitida`` / ``..._descarga_permitida``
  que as automações do inversor consultam.
* Carga distribuída (``core/carga.py``): corrente de carga AC calculada pelo
  "nível de água" sobre o excedente solar previsto, para encher até o limite de
  carga na hora meta com a menor corrente possível; freio térmico suave.
* Escritas no inversor só quando o valor muda (EEPROM) e nunca repetidas em
  menos de 5 min.
"""
from __future__ import annotations

import logging
from collections import deque
from datetime import datetime, timedelta
from typing import Any

from homeassistant.components import persistent_notification
from homeassistant.const import EVENT_HOMEASSISTANT_STARTED
from homeassistant.core import Context, CoreState, Event, HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.event import (
    async_track_state_change_event,
    async_track_time_change,
    async_track_time_interval,
)
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .const import (
    AJUSTE_MODO_PADRAO,
    AJUSTES_CHAVE,
    AJUSTES_NUMERO,
    CAPACIDADE_NOMINAL_PADRAO,
    CELULAS_PADRAO,
    ENTIDADES_PADRAO,
    INTERVALO_CICLO_S,
    MODO_OPERACAO_AUTOMATICO,
    SINAL_ATUALIZAR,
    STORE_CHAVE,
    STORE_VERSAO,
    TENSAO_NOMINAL_CELULA,
    TENSAO_SEGURANCA_PADRAO,
)
from .core import capacidade, carga, limites, ocv, teste
from .core.capacidade import FUNDO, TOPO, Ancora, Estimativa

_LOGGER = logging.getLogger(__name__)

SOC_MAXIMO_ANCORA_FUNDO = 35.0  # acima disso a OCV é imprecisa demais
SIGMA_MAXIMO_CORRECAO_SOC = 3.0
SALTO_MAXIMO_CORRECAO_SOC = 40.0  # protege contra saltos bruscos de vSoC (ex.: leitura espúria)
SIGMA_REL_MAXIMO_APLICAR = 0.05
INTERVALO_MIN_REESCRITA = timedelta(minutes=5)
NOITES_MINIMAS = 5
VALIDADE_ESTIMATIVAS = timedelta(days=365)
DIAS_PERFIL = 14
JANELA_EXCEDENTE = timedelta(minutes=10)
# Reduções olham também a média curta: com nuvem a média de 10 min atrasa e o
# carregador puxa da rede (backtest: 0,37 → 0,11 kWh/dia importados).
JANELA_EXCEDENTE_RAPIDA = timedelta(minutes=3)
JANELA_MEDIDOR_RAPIDA_S = 65.0  # ~2 leituras do medidor real (~27s) para corte rápido anti-importação


def _f(valor: Any) -> float | None:
    try:
        x = float(valor)
    except (TypeError, ValueError):
        return None
    return x


def _iso(dt: datetime | None) -> str | None:
    return dt.isoformat() if dt else None


def _dt(texto: str | None) -> datetime | None:
    if not texto:
        return None
    d = dt_util.parse_datetime(texto)
    if d is None:
        return None
    return dt_util.as_local(d) if d.tzinfo else d.replace(tzinfo=dt_util.DEFAULT_TIME_ZONE)


class GestorBateria:
    """Estado e lógica do gestor (um por instalação)."""

    def __init__(self, hass: HomeAssistant, conf: dict) -> None:
        self.hass = hass
        self.ent: dict[str, str] = {**ENTIDADES_PADRAO, **(conf.get("entidades") or {})}
        self.celulas: int = int(conf.get("celulas_serie", CELULAS_PADRAO))
        self.nominal_ah: float = float(conf.get("capacidade_nominal_ah", CAPACIDADE_NOMINAL_PADRAO))
        self.v_seguranca: float = float(conf.get("tensao_seguranca", TENSAO_SEGURANCA_PADRAO))
        self.v_nominal: float = self.celulas * TENSAO_NOMINAL_CELULA
        self.modo_automatico: str = conf.get("modo_operacao_automatico", MODO_OPERACAO_AUTOMATICO)

        self.ajustes: dict[str, Any] = {k: v[0] for k, v in AJUSTES_NUMERO.items()}
        self.ajustes.update({k: v[0] for k, v in AJUSTES_CHAVE.items()})
        self.ajustes["modo_limites"] = AJUSTE_MODO_PADRAO

        self._store: Store = Store(hass, STORE_VERSAO, STORE_CHAVE)
        self.dados: dict[str, Any] = {}
        self.teste = teste.EstadoTeste()
        v_min, v_max = ocv.faixa_tensao_valida(self.celulas)
        self.detector = teste.DetectorRepouso(v_min=v_min, v_max=v_max)
        self.janela = limites.Janela(80.0, 20.0, "inicializando")
        self.carga_permitida = True
        self.descarga_permitida = True
        self.carregando_reserva = False
        self.leitura: dict[str, Any] = {}
        self.soc_contado_teste: float | None = None
        self.carga_est = carga.EstadoCarga()
        self.decisao_carga: carga.DecisaoCarga | None = None
        self.perfil_excedente: dict[int, float] = {}
        self.producao_tipica_kwh: float | None = None
        self.calibracao_previsao: float | None = None
        self._aviso_cheia_dia: str | None = None
        self._amostras_excedente: deque[tuple[datetime, float]] = deque(maxlen=60)
        self._amostras_medidor: deque[tuple[datetime, float, str]] = deque(maxlen=60)
        self.excedente_medidor_w: float | None = None
        self.fluxo_medidor: str = "indisponivel"

        self._contextos: deque[str] = deque(maxlen=200)
        self._ultima_escrita: dict[str, tuple[str, datetime]] = {}
        self._sync_evento: str | None = None
        self._soc_antes_sync: float | None = None
        self._tensao_baixa_desde: datetime | None = None
        self._rede_desde: datetime | None = None
        self._repouso_registrado = False
        self._ultimo_sentido: str | None = None
        self._sentido_no_repouso: str | None = None
        self._unsubs: list = []
        self._rodando = False
        self._pronto = False

    # ------------------------------------------------------------------
    # ciclo de vida
    # ------------------------------------------------------------------
    async def async_iniciar(self) -> None:
        self.dados = await self._store.async_load() or {}
        self.dados.setdefault("estimativas", [])
        self.dados.setdefault("eventos", [])
        self.dados.setdefault("intervalos_teste", [])
        self.dados.setdefault("instalado", _iso(dt_util.now()))
        arquivou, ref_ant, qtd = capacidade.arquivar_se_banco_mudou(
            self.dados, self.nominal_ah, dt_util.now().isoformat()
        )
        if arquivou and ref_ant is not None:
            self._evento(
                "banco",
                f"capacidade nominal alterada ({ref_ant:.0f} → {self.nominal_ah:.0f} Ah): "
                f"{qtd} medições anteriores arquivadas",
            )
        self.teste = teste.EstadoTeste.from_dict(self.dados.get("teste"))
        self.carga_est = carga.EstadoCarga.from_dict(self.dados.get("carga"))
        self._restaurar_decisoes(self.dados.get("decisoes"))

        self._unsubs.append(
            async_track_time_interval(
                self.hass, self._ciclo_agendado, timedelta(seconds=INTERVALO_CICLO_S)
            )
        )
        self._unsubs.append(
            async_track_state_change_event(self.hass, [self.ent["sync"]], self._on_sync)
        )
        self._unsubs.append(
            async_track_state_change_event(self.hass, [self.ent["soc"]], self._on_soc)
        )
        self._unsubs.append(
            async_track_state_change_event(
                self.hass,
                [self.ent["prioridade_saida"], self.ent["fonte_carga"], self.ent["corrente_max"]],
                self._on_select_inversor,
            )
        )
        self._unsubs.append(
            async_track_state_change_event(
                self.hass,
                [self.ent["modo_operacao"], self.ent["gestao_automatica"]],
                self._on_modo_admin,
            )
        )
        self._unsubs.append(
            async_track_time_change(self.hass, self._diario, hour=12, minute=5, second=0)
        )
        self._unsubs.append(
            async_track_time_change(self.hass, self._madrugada, hour=4, minute=30, second=0)
        )
        self._unsubs.append(
            async_track_time_change(self.hass, self._de_hora_em_hora, minute=0, second=20)
        )

        if self.hass.state is CoreState.running:
            self.hass.async_create_task(self._apos_inicio())
        else:
            self._unsubs.append(
                self.hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STARTED, self._apos_inicio)
            )

    async def async_parar(self) -> None:
        for u in self._unsubs:
            u()
        self._unsubs.clear()
        await self._store.async_save(self._snapshot())

    async def _apos_inicio(self, _event: Event | None = None) -> None:
        await self.async_calcular_necessidade()
        await self.async_calcular_perfil()
        self._pronto = True
        await self._ciclo()

    # ------------------------------------------------------------------
    # persistência / eventos
    # ------------------------------------------------------------------
    def _snapshot(self) -> dict:
        self.dados["teste"] = self.teste.as_dict()
        self.dados["carga"] = self.carga_est.as_dict()
        self.dados["decisoes"] = {
            "janela": [self.janela.carga_max, self.janela.descarga_min, self.janela.motivo],
            "carga_permitida": self.carga_permitida,
            "descarga_permitida": self.descarga_permitida,
            "carregando_reserva": self.carregando_reserva,
        }
        return self.dados

    def _restaurar_decisoes(self, d: dict | None) -> None:
        """Retoma janela e permissões do último ciclo.

        Até o primeiro ciclo depois do reinício (que espera o HA terminar de
        iniciar e calcular os perfis), as automações do inversor leem estas
        decisões. Sem restaurar, valeriam os padrões (descarga permitida) e a
        casa podia ir para a bateria abaixo do piso logo no início.
        """
        if not d:
            return
        try:
            carga_max, descarga_min, motivo = d["janela"]
            self.janela = limites.Janela(float(carga_max), float(descarga_min), str(motivo))
        except (KeyError, TypeError, ValueError):
            pass
        self.carga_permitida = bool(d.get("carga_permitida", self.carga_permitida))
        self.descarga_permitida = bool(d.get("descarga_permitida", self.descarga_permitida))
        self.carregando_reserva = bool(d.get("carregando_reserva", self.carregando_reserva))

    def _salvar(self) -> None:
        self._store.async_delay_save(self._snapshot, 5)

    def _evento(self, tipo: str, texto: str) -> None:
        _LOGGER.info("[gestor_bateria] %s: %s", tipo, texto)
        ev = self.dados.setdefault("eventos", [])
        ev.append({"quando": dt_util.now().strftime("%d/%m %H:%M"), "tipo": tipo, "texto": texto})
        del ev[:-30]
        self._salvar()

    async def _notificar(self, titulo: str, mensagem: str, alexa: bool = False) -> None:
        script = self.ent.get("script_notificar")
        if not script or self.hass.states.get(script) is None:
            return
        try:
            await self.hass.services.async_call(
                "script",
                script.split(".", 1)[1],
                {"title": titulo, "message": mensagem, "alexa": alexa},
                blocking=False,
            )
        except Exception:  # noqa: BLE001 - notificação nunca derruba o gestor
            _LOGGER.exception("Falha ao notificar")

    # ------------------------------------------------------------------
    # ajustes vindos das entidades number/select/switch
    # ------------------------------------------------------------------
    def definir_ajuste(self, chave: str, valor: Any) -> None:
        if self.ajustes.get(chave) == valor:
            return
        self.ajustes[chave] = valor
        if self._pronto:
            self.hass.async_create_task(self._ciclo())

    def a(self, chave: str) -> Any:
        return self.ajustes.get(chave)

    # ------------------------------------------------------------------
    # leitura do inversor
    # ------------------------------------------------------------------
    def _estado(self, chave: str) -> str | None:
        st = self.hass.states.get(self.ent[chave])
        if st is None or st.state in ("unknown", "unavailable", ""):
            return None
        return st.state

    def _num(self, chave: str) -> float | None:
        return _f(self._estado(chave))

    def _ler(self) -> dict[str, Any]:
        ic = self._num("corrente_carga")
        idc = self._num("corrente_descarga")
        corrente = None if ic is None or idc is None else ic - idc
        return {
            "tensao": self._num("tensao"),
            "corrente": corrente,
            "corrente_carga": ic,
            "soc": self._num("soc"),
            "ah_saida": self._num("ah_saida"),
            "ah_entrada": self._num("ah_entrada"),
            "prioridade": self._estado("prioridade_saida"),
            "fonte": self._estado("fonte_carga"),
            "corrente_max": self._num("corrente_max"),
            "potencia_rede": self._num("potencia_rede"),
            "cap_vsoc": self._num("capacidade_vsoc"),
            "teto_termico": self._num("teto_termico"),
            "excedente": self._num("excedente"),
            "medidor_rede_potencia": self._num("medidor_rede_potencia"),
            "medidor_rede_direcao": self._estado("medidor_rede_direcao"),
            "temperatura": self._num("temperatura_inversor"),
            "bloqueio_termico": self._estado("bloqueio_termico") == "on",
        }

    # ------------------------------------------------------------------
    # capacidade
    # ------------------------------------------------------------------
    def estimativas(self) -> list[Estimativa]:
        limite = dt_util.now() - VALIDADE_ESTIMATIVAS
        saida = []
        for d in self.dados.get("estimativas", []):
            e = Estimativa.from_dict(d)
            if not capacidade.capacidade_plausivel(e.capacidade_ah, self.nominal_ah):
                continue
            q = _dt(e.quando)
            if q is None or q >= limite:
                saida.append(e)
        return saida

    def capacidade_combinada(self) -> tuple[float, float] | None:
        return capacidade.combinar(self.estimativas())

    def capacidade_de_trabalho(self) -> float:
        comb = self.capacidade_combinada()
        if comb:
            return comb[0]
        cap = self.leitura.get("cap_vsoc")
        return cap if cap and cap > 0 else self.nominal_ah

    async def _registrar_estimativa(self, est: Estimativa, de_teste: bool) -> None:
        if not capacidade.capacidade_plausivel(est.capacidade_ah, self.nominal_ah):
            _LOGGER.warning(
                "[gestor_bateria] estimativa implausível descartada: %.1f Ah (nominal %.1f Ah)",
                est.capacidade_ah,
                self.nominal_ah,
            )
            self._evento(
                "capacidade",
                f"estimativa descartada (fora da faixa plausível): {est.capacidade_ah:.0f} Ah",
            )
            return
        lista = self.dados.setdefault("estimativas", [])
        d = est.as_dict()
        d["teste"] = de_teste
        lista.append(d)
        del lista[:-30]
        self._evento(
            "capacidade",
            f"{est.capacidade_ah:.0f} ± {est.sigma_ah:.0f} Ah ({est.sentido}, ΔSoC "
            f"{est.delta_soc:.0f}%, {est.origem})",
        )
        await self._talvez_aplicar_capacidade(forcar_avaliacao=de_teste)

    async def _talvez_aplicar_capacidade(self, forcar_avaliacao: bool = False) -> None:
        if not self.a("aplicar_capacidade"):
            return
        ests = self.estimativas()
        tem_teste = any(d.get("teste") for d in self.dados.get("estimativas", []))
        if len(ests) < 2 and not tem_teste:
            return  # uma medição passiva sozinha não muda a configuração
        comb = capacidade.combinar(ests)
        if not comb:
            return
        cap, sigma = comb
        if sigma / cap > SIGMA_REL_MAXIMO_APLICAR:
            return
        atual = self.leitura.get("cap_vsoc") or self._num("capacidade_vsoc")
        if not atual:
            return
        novo = float(round(cap / 5.0) * 5)
        if abs(novo - atual) / atual <= 0.02:
            return
        await self._definir_numero(self.ent["capacidade_vsoc"], novo)
        self._evento("vsoc", f"capacidade do vSoC ajustada de {atual} para {novo:.0f} Ah")
        await self._notificar(
            "Bateria - Capacidade ajustada",
            f"🔋 Capacidade real medida {cap:.0f} ± {sigma:.0f} Ah. vSoC passou de "
            f"{atual:.0f} para {novo:.0f} Ah (saúde {100 * cap / self.nominal_ah:.0f}%).",
        )

    # ------------------------------------------------------------------
    # listeners
    # ------------------------------------------------------------------
    @callback
    def _on_sync(self, event: Event) -> None:
        novo = event.data.get("new_state")
        velho = event.data.get("old_state")
        if novo is None or novo.state in ("unknown", "unavailable"):
            return
        if velho is not None and velho.state == novo.state:
            return
        if velho is None or velho.state in ("unknown", "unavailable"):
            # restauração após reinício: só conta se for recente
            q = _dt(novo.state)
            if q is None or dt_util.now() - q > timedelta(minutes=2):
                return
        self._sync_evento = novo.state
        self.hass.async_create_task(self._ciclo())

    @callback
    def _on_soc(self, event: Event) -> None:
        novo = _f(getattr(event.data.get("new_state"), "state", None))
        velho = _f(getattr(event.data.get("old_state"), "state", None))
        if novo is not None and velho is not None and novo >= 99.99 and novo - velho > 0.5:
            self._soc_antes_sync = velho

    @callback
    def _on_select_inversor(self, event: Event) -> None:
        if not self.teste.ativo:
            return
        ctx = event.context
        if ctx is None or ctx.id in self._contextos or ctx.user_id is None:
            return
        novo = event.data.get("new_state")
        nome = novo.name if novo is not None else event.data.get("entity_id")
        valor = novo.state if novo is not None else "?"
        self.dados["override_manual"] = f"alteração manual de '{nome}' para {valor}"
        self._salvar()
        self.hass.async_create_task(self._ciclo())

    @callback
    def _on_modo_admin(self, _event: Event) -> None:
        if self.teste.ativo:
            self.hass.async_create_task(self._ciclo())

    async def _ciclo_agendado(self, _now: datetime) -> None:
        await self._ciclo()

    # ------------------------------------------------------------------
    # comandos do usuário (botões)
    # ------------------------------------------------------------------
    async def iniciar_teste(self, origem: str = "manual") -> None:
        if self.teste.pendente:
            return
        noite = self.em_janela_descarga()
        teste.iniciar(self.teste, dt_util.now(), float(self.a("teste_soc_alvo")), origem, noite)
        self.dados.pop("override_manual", None)
        sig = ocv.sigma_soc_em(self.teste.soc_alvo + 0.01, self.celulas)
        incerteza = 100 * capacidade.incerteza_esperada(self.teste.soc_alvo, sig)
        self._evento("teste", f"teste iniciado ({origem}), alvo {self.teste.soc_alvo:.0f}%")
        await self._notificar(
            "Bateria - Teste de saúde",
            f"🔋 Teste de saúde {'agendado' if noite else 'iniciado'} ({origem}): carga até 100% de dia, "
            f"descarga até {self.teste.soc_alvo:.0f}% só a partir das "
            f"{int(self.a('teste_hora_descarga'))}h (pausa de dia até continuar) e "
            f"{self.a('repouso_horas')} h de repouso. Precisão esperada ±{incerteza:.0f}%. "
            "As regras automáticas do inversor ficam suspensas durante o teste.",
        )
        self._salvar()
        await self._ciclo()

    async def cancelar_teste(self) -> None:
        if not self.teste.pendente:
            return
        self._fechar_intervalo_teste()
        self.teste.fase = teste.INATIVO
        self.dados.pop("override_manual", None)
        self._evento("teste", "teste cancelado pelo administrador")
        await self._notificar("Bateria - Teste cancelado",
                              "⏹️ Teste de saúde cancelado. As regras automáticas voltaram.")
        self._salvar()
        await self._ciclo()

    async def retomar_teste(self) -> None:
        if self.dados.pop("override_manual", None):
            self._evento("teste", "administrador devolveu o controle ao teste")
            self._salvar()
        await self._ciclo()

    async def sincronizar_agora(self) -> None:
        self.dados["forcar_sync"] = True
        self._evento("sync", "sincronização 100% solicitada")
        self._salvar()
        await self._ciclo()

    # ------------------------------------------------------------------
    # agenda
    # ------------------------------------------------------------------
    def em_janela_descarga(self, agora: datetime | None = None) -> bool:
        agora = agora or dt_util.now()
        return teste.dentro_da_janela(
            agora.hour + agora.minute / 60.0,
            float(self.a("teste_hora_descarga")),
            float(self.a("teste_hora_fim_descarga")),
        )

    def intervalo_sync_efetivo(self) -> float:
        base = float(self.a("intervalo_sincronizacao"))
        drift = self.dados.get("drift_sync")
        if drift is not None and drift > 5.0:
            return max(2.0, base / 2.0)
        return base

    def proxima_sync(self) -> datetime | None:
        ult = _dt(self.dados.get("ultima_sync"))
        if ult is None:
            return None
        return ult + timedelta(days=self.intervalo_sync_efetivo())

    def sync_pendente(self) -> bool:
        if self.dados.get("forcar_sync"):
            return True
        prox = self.proxima_sync()
        return prox is None or dt_util.now() >= prox

    def proximo_teste(self) -> datetime | None:
        if not self.a("teste_periodico"):
            return None
        base = _dt(self.dados.get("ultimo_teste")) or _dt(self.dados.get("instalado"))
        if base is None:
            return None
        dia = (base + timedelta(days=float(self.a("intervalo_teste")))).replace(
            hour=int(self.a("teste_hora_inicio")), minute=0, second=0, microsecond=0
        )
        return dia

    async def _de_hora_em_hora(self, now: datetime) -> None:
        prox = self.proximo_teste()
        if prox is None or self.teste.pendente:
            return
        if now >= prox and now.hour == int(self.a("teste_hora_inicio")):
            await self.iniciar_teste("periódico")

    async def _madrugada(self, _now: datetime) -> None:
        await self.async_calcular_perfil()

    async def _diario(self, _now: datetime) -> None:
        await self.async_calcular_necessidade()
        await self._ciclo()

    def _fechar_intervalo_teste(self) -> None:
        ini = self.teste.inicio
        if ini:
            self.dados.setdefault("intervalos_teste", []).append([ini, _iso(dt_util.now())])
            del self.dados["intervalos_teste"][:-20]

    # ------------------------------------------------------------------
    # histórico: quanto a casa tira da bateria por noite
    # ------------------------------------------------------------------
    async def async_calcular_necessidade(self) -> None:
        try:
            from homeassistant.components.recorder import get_instance
            from homeassistant.components.recorder.statistics import statistics_during_period
        except ImportError:  # pragma: no cover
            return
        ent = self.ent["ah_saida"]
        fim = dt_util.now()
        inicio = fim - timedelta(days=22)
        try:
            stats = await get_instance(self.hass).async_add_executor_job(
                statistics_during_period, self.hass, inicio, fim, {ent}, "hour", None, {"change"}
            )
        except Exception:  # noqa: BLE001
            _LOGGER.exception("Falha lendo estatísticas de %s", ent)
            return
        janelas: dict[str, list[float]] = {}
        for row in stats.get(ent, []):
            inicio_row = row.get("start")
            if isinstance(inicio_row, (int, float)):
                t = dt_util.as_local(dt_util.utc_from_timestamp(inicio_row))
            else:
                t = dt_util.as_local(inicio_row)
            chave = (t - timedelta(hours=12)).date().isoformat()  # meio-dia a meio-dia
            janelas.setdefault(chave, []).append(_f(row.get("change")) or 0.0)

        testes = [(_dt(a), _dt(b)) for a, b in self.dados.get("intervalos_teste", [])]
        if self.teste.ativo and self.teste.inicio:
            testes.append((_dt(self.teste.inicio), dt_util.now()))
        cap = self.capacidade_de_trabalho()
        valores: list[float] = []
        detalhes: list[dict] = []
        for chave, horas in sorted(janelas.items()):
            if len(horas) < 20:
                continue  # janela incompleta
            ini = datetime.fromisoformat(chave).replace(tzinfo=dt_util.DEFAULT_TIME_ZONE) + timedelta(hours=12)
            fim_j = ini + timedelta(days=1)
            if fim_j > dt_util.now():
                continue
            if any(a and b and a < fim_j and b > ini for a, b in testes):
                continue  # noite de teste não representa o uso normal
            ah = sum(horas)
            pct = 100.0 * ah / cap
            largura = self.janela.carga_max - self.janela.descarga_min
            censurada = pct >= 0.95 * largura
            if censurada:
                pct += 10.0  # a noite acabou no piso: a demanda real era maior
            valores.append(pct)
            detalhes.append({"noite": chave, "ah": round(ah, 1), "pct": round(pct, 1),
                             "chegou_ao_piso": censurada})
        p80 = limites.percentil(valores, 80) if len(valores) >= NOITES_MINIMAS else None
        self.dados["necessidade"] = {
            "pct": None if p80 is None else round(p80, 1),
            "ah": None if p80 is None else round(p80 * cap / 100.0, 1),
            "kwh": None if p80 is None else round(p80 * cap / 100.0 * self.v_nominal / 1000.0, 2),
            "noites": len(valores),
            "detalhes": detalhes[-21:],
            "calculado": _iso(dt_util.now()),
        }
        self._salvar()

    # ------------------------------------------------------------------
    # histórico: perfil do excedente solar por hora
    # ------------------------------------------------------------------
    async def async_calcular_perfil(self) -> None:
        try:
            from homeassistant.components.recorder import get_instance
            from homeassistant.components.recorder.statistics import statistics_during_period
        except ImportError:  # pragma: no cover
            return
        ids = {self.ent["excedente"], self.ent["producao_solar"]}
        if self.ent.get("previsao_potencia"):
            ids.add(self.ent["previsao_potencia"])
        fim = dt_util.start_of_local_day()
        inicio = fim - timedelta(days=DIAS_PERFIL)
        try:
            stats = await get_instance(self.hass).async_add_executor_job(
                statistics_during_period, self.hass, inicio, fim, ids, "hour", None, {"mean"}
            )
        except Exception:  # noqa: BLE001
            _LOGGER.exception("Falha lendo estatísticas do excedente solar")
            return

        def horas(ent: str):
            for row in stats.get(ent, []):
                t = row.get("start")
                t = dt_util.as_local(dt_util.utc_from_timestamp(t) if isinstance(t, (int, float)) else t)
                m = _f(row.get("mean"))
                if m is not None:
                    yield t, m

        self.perfil_excedente = carga.perfil_mediano([(t.hour, w) for t, w in horas(self.ent["excedente"])])
        por_dia: dict[str, list[float]] = {}
        for t, w in horas(self.ent["producao_solar"]):
            por_dia.setdefault(t.date().isoformat(), []).append(w)
        real = {d: sum(v) / 1000.0 for d, v in por_dia.items() if len(v) >= 20}
        dias = list(real.values())
        self.producao_tipica_kwh = round(sorted(dias)[len(dias) // 2], 1) if len(dias) >= 3 else None
        prev_dia: dict[str, list[float]] = {}
        if self.ent.get("previsao_potencia"):
            for t, w in horas(self.ent["previsao_potencia"]):
                prev_dia.setdefault(t.date().isoformat(), []).append(w)
        self.calibracao_previsao = carga.calibracao_previsao(
            [(real[d], sum(v) / 1000.0) for d, v in prev_dia.items() if d in real and len(v) >= 20]
        )
        self.dados["perfil_carga"] = {
            "excedente_w": {str(h): round(w) for h, w in sorted(self.perfil_excedente.items())},
            "producao_tipica_kwh": self.producao_tipica_kwh,
            "calibracao_previsao": self.calibracao_previsao,
            "dias": len(dias),
            "calculado": _iso(dt_util.now()),
        }
        self._salvar()

    def fator_previsao(self) -> float:
        return carga.fator_previsao(self._num("previsao_hoje"), self.producao_tipica_kwh, self.calibracao_previsao)

    def excedente_medio(self, agora: datetime) -> float | None:
        """Combina o excedente solar com o medidor real da entrada (quando disponível)."""
        return carga.combinar_excedentes(
            list(self._amostras_excedente),
            list(self._amostras_medidor),
            agora,
            janela_longa_min=JANELA_EXCEDENTE.total_seconds() / 60.0,
            janela_curta_min=JANELA_EXCEDENTE_RAPIDA.total_seconds() / 60.0,
            janela_import_s=JANELA_MEDIDOR_RAPIDA_S,
        )

    # ------------------------------------------------------------------
    # escrita no inversor
    # ------------------------------------------------------------------
    def _ctx(self) -> Context:
        ctx = Context()
        self._contextos.append(ctx.id)
        return ctx

    async def _selecionar(self, entity_id: str, opcao: str, numerico: bool = False) -> None:
        st = self.hass.states.get(entity_id)
        if st is None or st.state in ("unknown", "unavailable"):
            return
        if numerico:
            atual = _f(st.state)
            if atual is not None and int(atual) == int(float(opcao)):
                return
            opcoes = st.attributes.get("options") or []
            for o in opcoes:
                if _f(o) is not None and int(float(o)) == int(float(opcao)):
                    opcao = o
                    break
        elif st.state == opcao:
            return
        opcoes = st.attributes.get("options")
        if opcoes and opcao not in opcoes:
            _LOGGER.warning("Opção %s não existe em %s (%s)", opcao, entity_id, opcoes)
            return
        ultima = self._ultima_escrita.get(entity_id)
        agora = dt_util.now()
        if ultima and ultima[0] == opcao and agora - ultima[1] < INTERVALO_MIN_REESCRITA:
            return  # o inversor ainda não refletiu: não martelar a EEPROM
        self._ultima_escrita[entity_id] = (opcao, agora)
        await self.hass.services.async_call(
            "select", "select_option", {"entity_id": entity_id, "option": opcao},
            blocking=True, context=self._ctx(),
        )

    async def _definir_numero(self, entity_id: str, valor: float) -> None:
        st = self.hass.states.get(entity_id)
        if st is None or st.state in ("unknown", "unavailable"):
            return
        atual = _f(st.state)
        if atual is not None and abs(atual - valor) < 0.01:
            return
        await self.hass.services.async_call(
            "number", "set_value", {"entity_id": entity_id, "value": valor},
            blocking=True, context=self._ctx(),
        )

    async def _corrigir_soc(self, soc: float, motivo: str) -> None:
        if not self.hass.services.has_service("dess_monitor_local", "set_vsoc"):
            return
        await self.hass.services.async_call(
            "dess_monitor_local", "set_vsoc", {"entity_id": self.ent["soc"], "soc": round(soc, 1)},
            blocking=True, context=self._ctx(),
        )
        self._evento("vsoc", f"SoC corrigido para {soc:.1f}% ({motivo})")

    async def _aplicar(self, cmd: teste.Comando) -> None:
        await self._selecionar(self.ent["prioridade_saida"], cmd.prioridade_saida)
        if cmd.corrente_carga is not None:
            await self._selecionar(self.ent["corrente_max"], str(cmd.corrente_carga), numerico=True)
        await self._selecionar(self.ent["fonte_carga"], cmd.fonte_carga)

    # ------------------------------------------------------------------
    # o ciclo
    # ------------------------------------------------------------------
    def override_admin(self) -> str | None:
        modo = self._estado("modo_operacao")
        if modo and modo != self.modo_automatico:
            return f"modo do inversor em '{modo}'"
        if self._estado("gestao_automatica") == "off":
            return "gestão automática do inversor desligada"
        return self.dados.get("override_manual")

    async def _ciclo(self) -> None:
        if self._rodando or not self._pronto:
            return
        self._rodando = True
        try:
            await self._ciclo_interno()
        except Exception:  # noqa: BLE001 - o gestor não pode morrer por um erro pontual
            _LOGGER.exception("Erro no ciclo do gestor de bateria")
        finally:
            self._rodando = False
            async_dispatcher_send(self.hass, SINAL_ATUALIZAR)

    async def _ciclo_interno(self) -> None:
        agora = dt_util.now()
        L = self.leitura = self._ler()
        corrente, tensao = L["corrente"], L["tensao"]

        # sentido do último fluxo relevante (para validar a OCV de fundo)
        if corrente is not None and abs(corrente) > 2:
            self._ultimo_sentido = "descarga" if corrente < 0 else "carga"
        estava_parado = self.detector.desde is not None
        self.detector.atualizar(agora, corrente, tensao)
        if self.detector.desde is None:
            self._repouso_registrado = False
        elif not estava_parado:
            self._sentido_no_repouso = self._ultimo_sentido

        sincronizou, ancora_topo = await self._processar_sync(agora, L)
        if not self.teste.ativo:
            await self._processar_repouso_passivo(agora, L)
        await self._processar_teste(agora, L, sincronizou, ancora_topo)
        await self._processar_limites(L)
        if L["excedente"] is not None:
            self._amostras_excedente.append((agora, L["excedente"]))
        if L["prioridade"] == teste.UTILITY:
            cfg_min = _f(self._estado("corrente_min_cfg"))
            exc_med, fluxo_med = carga.excedente_pelo_medidor(
                L["medidor_rede_potencia"],
                L["potencia_rede"],
                L["medidor_rede_direcao"],
                L["corrente_carga"],
                L["tensao"] if L["tensao"] is not None else self.v_nominal,
                corrente_min_a=float(cfg_min or 5.0),
            )
            self.excedente_medidor_w = exc_med
            self.fluxo_medidor = fluxo_med
            if exc_med is not None:
                self._amostras_medidor.append((agora, exc_med, fluxo_med))
        else:
            # Em SBU o medidor enxerga a produção bruta dos microinversores sem a carga da casa.
            self._amostras_medidor.clear()
            self.excedente_medidor_w = None
            self.fluxo_medidor = "sbu"
        if not self.teste.ativo:
            await self._processar_carga(agora, L)
        self._salvar()

    async def _processar_sync(self, agora: datetime, L: dict) -> tuple[bool, dict | None]:
        if self._sync_evento is None:
            return False, None
        self._sync_evento = None
        if L["ah_saida"] is None or L["ah_entrada"] is None:
            return False, None
        topo = Ancora(TOPO, 100.0, capacidade.SIGMA_TOPO, L["ah_saida"], L["ah_entrada"],
                      agora.isoformat(), f"sync 100% {agora:%d/%m %H:%M}")
        fundo = Ancora.from_dict(self.dados.get("ancora_fundo"))
        topo_ant = Ancora.from_dict(self.dados.get("ancora_topo"))
        if fundo and (topo_ant is None or fundo.quando > topo_ant.quando):
            est, motivo = capacidade.estimar(fundo, topo, nominal_ah=self.nominal_ah)
            if est:
                await self._registrar_estimativa(est, de_teste=False)
            else:
                self._evento("capacidade", f"carga fundo→topo descartada: {motivo}")
        if self._soc_antes_sync is not None:
            self.dados["drift_sync"] = round(100.0 - self._soc_antes_sync, 1)
            self._soc_antes_sync = None
        self.dados["ancora_topo"] = topo.as_dict()
        self.dados["ultima_sync"] = agora.isoformat()
        self.dados.pop("forcar_sync", None)
        self._evento("sync", f"bateria em 100% (desvio do vSoC antes da sync: "
                             f"{self.dados.get('drift_sync', '?')}%)")
        return True, topo.as_dict()

    async def _processar_repouso_passivo(self, agora: datetime, L: dict) -> None:
        horas = float(self.a("repouso_horas"))
        if self._repouso_registrado:
            return
        v_ocv = self.detector.ocv(agora, horas)
        if v_ocv is None:
            return
        self._repouso_registrado = True
        if not ocv.tensao_valida(v_ocv, self.celulas):
            _LOGGER.warning(
                "[gestor_bateria] OCV em repouso descartada (fora da faixa LFP): %.2f V", v_ocv
            )
            self._evento("ocv", f"leitura de OCV descartada (fora da faixa LFP): {v_ocv:.2f} V")
            return
        soc_o, sig = ocv.soc_por_ocv(v_ocv, self.celulas)
        self.dados["soc_ocv"] = {"soc": soc_o, "sigma": sig, "ocv": v_ocv,
                                 "quando": agora.isoformat(),
                                 "apos": self._sentido_no_repouso}
        if self._sentido_no_repouso != "descarga" or soc_o > SOC_MAXIMO_ANCORA_FUNDO:
            return
        if L["ah_saida"] is None or L["ah_entrada"] is None:
            return
        fundo = Ancora(FUNDO, soc_o, sig, L["ah_saida"], L["ah_entrada"], agora.isoformat(),
                       f"OCV {v_ocv:.1f} V após {self.detector.horas(agora):.1f} h")
        topo = Ancora.from_dict(self.dados.get("ancora_topo"))
        fundo_ant = Ancora.from_dict(self.dados.get("ancora_fundo"))
        if topo and (fundo_ant is None or topo.quando > fundo_ant.quando):
            est, motivo = capacidade.estimar(topo, fundo, nominal_ah=self.nominal_ah)
            if est:
                await self._registrar_estimativa(est, de_teste=False)
            else:
                self._evento("capacidade", f"descarga topo→fundo descartada: {motivo}")
        self.dados["ancora_fundo"] = fundo.as_dict()
        soc_atual = L["soc"]
        if (self.a("corrigir_soc_ocv") and sig <= SIGMA_MAXIMO_CORRECAO_SOC
                and soc_atual is not None and abs(soc_atual - soc_o) > max(5.0, 2 * sig)):
            if abs(soc_atual - soc_o) > SALTO_MAXIMO_CORRECAO_SOC:
                _LOGGER.warning(
                    "[gestor_bateria] correção automática de vSoC bloqueada: salto %.1f%% → %.1f%% (OCV %.2f V)",
                    soc_atual, soc_o, v_ocv,
                )
                self._evento(
                    "vsoc",
                    f"correção automática bloqueada (salto > {SALTO_MAXIMO_CORRECAO_SOC:.0f}%): "
                    f"vSoC {soc_atual:.1f}% vs OCV {v_ocv:.1f} V ({soc_o:.1f}%)",
                )
            else:
                await self._corrigir_soc(soc_o, f"OCV {v_ocv:.1f} V em repouso; vSoC dizia {soc_atual:.1f}%")

    def _soc_contado(self, L: dict) -> float | None:
        a = Ancora.from_dict(self.teste.ancora_topo)
        if a is None or L["ah_saida"] is None or L["ah_entrada"] is None:
            return None
        removido = (L["ah_saida"] - a.ah_saida) - (L["ah_entrada"] - a.ah_entrada) * capacidade.ETA_COULOMB_CARGA
        return round(100.0 - 100.0 * removido / self.capacidade_de_trabalho(), 1)

    async def _processar_teste(self, agora: datetime, L: dict, sincronizou: bool,
                               ancora_topo: dict | None) -> None:
        if not self.teste.pendente:
            self.soc_contado_teste = None
            return
        self.soc_contado_teste = self._soc_contado(L)

        tensao, corrente = L["tensao"], L["corrente"]
        tensao_baixa = False
        if tensao is not None and corrente is not None and tensao <= self.v_seguranca and corrente < -2:
            self._tensao_baixa_desde = self._tensao_baixa_desde or agora
            tensao_baixa = agora - self._tensao_baixa_desde >= timedelta(seconds=60)
        else:
            self._tensao_baixa_desde = None
        rede = False
        if (self.teste.fase == teste.DESCARREGANDO and L["prioridade"] == teste.SBU
                and (L["potencia_rede"] or 0) > 150):
            self._rede_desde = self._rede_desde or agora
            rede = agora - self._rede_desde >= timedelta(minutes=2)
        else:
            self._rede_desde = None
        ocv_pronta = None
        if self.teste.fase == teste.REPOUSO:
            ocv_pronta = self.detector.ocv(agora, float(self.a("repouso_horas")))

        entrada = teste.Entrada(
            agora=agora,
            soc_contado=self.soc_contado_teste,
            tensao=tensao,
            corrente=corrente,
            sincronizou=sincronizou,
            ancora_topo=ancora_topo,
            override_admin=self.override_admin(),
            bloqueio_termico=L["bloqueio_termico"],
            corrente_teste=int(self.a("teste_corrente")),
            teto_termico=int(L["teto_termico"] or self.a("teste_corrente")),
            tensao_baixa=tensao_baixa,
            rede_assumiu=rede,
            ocv_pronta=ocv_pronta,
            janela_descarga=self.em_janela_descarga(agora),
        )
        saida = teste.passo(self.teste, entrada)
        for tipo, texto in saida.eventos:
            await self._evento_teste(tipo, texto, L)
        if self.teste.fase == teste.CONCLUIDO:
            await self._concluir_teste(agora, L)
            return
        if saida.comando is not None:
            cmd = saida.comando
            if (self.teste.fase == teste.CARREGANDO and not self.teste.pausado
                    and cmd.corrente_carga is not None and self.a("carga_distribuida")):
                d = self._planejar(agora, L, alvo=100.0, usar_rede=True,
                                   hora_meta=float(self.a("teste_hora_descarga")) - 0.5,
                                   maximo=min(cmd.corrente_carga, int(self.a("teste_corrente"))))
                if d is not None:
                    cmd = teste.Comando(cmd.prioridade_saida, cmd.fonte_carga,
                                        d.corrente if d.corrente is not None else None)
            await self._aplicar(cmd)

    async def _evento_teste(self, tipo: str, texto: str, L: dict) -> None:
        self._evento("teste", f"{tipo}: {texto}")
        if tipo == "pausa":
            await self._notificar(
                "Bateria - Teste pausado",
                f"⏸️ Teste de saúde pausado: {texto}. Nada será forçado no inversor até o "
                "administrador devolver o controle (modo Automático ou botão 'Retomar teste').",
            )
        elif tipo == "retoma":
            await self._notificar("Bateria - Teste retomado", "▶️ Teste de saúde retomado.")
        elif tipo == "carga":
            await self._notificar("Bateria - Teste de saúde",
                                  "🔌 Teste de saúde: carregando a bateria até 100% durante o dia.")
        elif tipo == "aguardando":
            await self._notificar(
                "Bateria - Teste de saúde",
                f"🔋 Bateria em 100%. A descarga do teste começa às {int(self.a('teste_hora_descarga'))}h; "
                "até lá a casa usa o sol/rede e a bateria fica parada.",
            )
        elif tipo == "pausa_dia":
            await self._notificar(
                "Bateria - Teste de saúde",
                f"☀️ Descarga do teste pausada durante o dia ({texto}); continua às "
                f"{int(self.a('teste_hora_descarga'))}h. A casa fica no sol/rede e a bateria parada.",
            )
        elif tipo == "retoma_descarga":
            await self._notificar("Bateria - Teste de saúde",
                                  f"🌙 Descarga do teste retomada ({texto}).")
        elif tipo == "topo":
            await self._notificar(
                "Bateria - Teste de saúde",
                f"🔋 Iniciando a descarga do teste até {self.teste.soc_alvo:.0f}% (casa na bateria; "
                f"pausa entre {int(self.a('teste_hora_fim_descarga'))}h e "
                f"{int(self.a('teste_hora_descarga'))}h para aproveitar o sol).",
            )
        elif tipo == "fim_descarga":
            await self._notificar(
                "Bateria - Teste de saúde",
                f"🔌 Descarga encerrada ({texto}). Casa na rede e bateria em repouso por "
                f"{self.a('repouso_horas')} h para medir a tensão de repouso.",
            )
        elif tipo == "expirou":
            self._fechar_intervalo_teste()
            await self._notificar(
                "Bateria - Teste expirou",
                f"⚠️ O teste de saúde passou do tempo máximo na fase '{texto}' e foi encerrado. "
                "As regras automáticas voltaram.",
            )

    async def _concluir_teste(self, agora: datetime, L: dict) -> None:
        v_ocv = self.teste.ocv
        if not ocv.tensao_valida(v_ocv, self.celulas):
            self._fechar_intervalo_teste()
            self.teste.fase = teste.INATIVO
            self._evento("teste", f"teste concluído com OCV inválida ({v_ocv} V): resultado descartado")
            await self._notificar(
                "Bateria - Teste sem resultado",
                f"⚠️ Teste de saúde descartado: leitura de OCV fora da faixa física ({v_ocv} V).",
            )
            return
        soc_o, sig = ocv.soc_por_ocv(v_ocv, self.celulas)
        topo = Ancora.from_dict(self.teste.ancora_topo)
        fundo = Ancora(FUNDO, soc_o, sig, L["ah_saida"] or 0.0, L["ah_entrada"] or 0.0,
                       agora.isoformat(), f"OCV {v_ocv:.2f} V após repouso (teste)")
        est, motivo = (capacidade.estimar(topo, fundo, delta_soc_minimo=20.0, nominal_ah=self.nominal_ah)
                       if topo else (None, "sem âncora de topo"))
        inicio = _dt(self.teste.inicio)
        resultado: dict[str, Any] = {
            "quando": agora.isoformat(),
            "inicio": self.teste.inicio,
            "ocv": v_ocv,
            "soc_fundo": soc_o,
            "sigma_soc_fundo": sig,
            "motivo_fim_descarga": self.teste.motivo_fim_descarga,
            "duracao_h": round((agora - inicio).total_seconds() / 3600.0, 1) if inicio else None,
        }
        self.dados["ancora_fundo"] = fundo.as_dict()
        self.dados["soc_ocv"] = {"soc": soc_o, "sigma": sig, "ocv": v_ocv,
                                 "quando": agora.isoformat(), "apos": "descarga"}
        self._fechar_intervalo_teste()
        self.teste.fase = teste.INATIVO
        self.dados["ultimo_teste"] = agora.isoformat()

        if est is None:
            resultado["erro"] = motivo
            self.dados["ultimo_resultado"] = resultado
            self._evento("teste", f"teste concluído sem resultado: {motivo}")
            await self._notificar("Bateria - Teste sem resultado",
                                  f"⚠️ Teste de saúde concluído sem medição válida: {motivo}.")
            return

        await self._registrar_estimativa(est, de_teste=True)
        cap, sig_cap = est.capacidade_ah, est.sigma_ah
        saude = 100.0 * cap / self.nominal_ah
        kwh = cap * self.v_nominal / 1000.0
        resultado.update({
            "capacidade_ah": cap, "sigma_ah": sig_cap, "saude_pct": round(saude, 1),
            "energia_kwh": round(kwh, 1), "ah_descarregados": est.ah_principais,
            "delta_soc": est.delta_soc,
        })
        self.dados["ultimo_resultado"] = resultado
        if self.a("corrigir_soc_ocv") and sig <= 5.0:
            await self._corrigir_soc(soc_o, f"fim do teste, OCV {v_ocv:.2f} V")

        prox = self.proximo_teste()
        persistent_notification.async_create(
            self.hass,
            (
                f"**Capacidade real:** {cap:.0f} ± {sig_cap:.0f} Ah (≈ {kwh:.1f} kWh)\n\n"
                f"**Saúde:** {saude:.0f}% da nominal ({self.nominal_ah:.0f} Ah)\n\n"
                f"**Descarga:** 100% → {soc_o:.1f}% (OCV {v_ocv:.2f} V em repouso, ±{sig:.1f}%), "
                f"{est.ah_principais:.0f} Ah líquidos. Fim da descarga: "
                f"{self.teste.motivo_fim_descarga}.\n\n"
                f"**Duração total:** {resultado['duracao_h']} h\n\n"
                f"Próximo teste: {prox.strftime('%d/%m/%Y') if prox else 'manual'}."
            ),
            title=f"🔋 Teste de saúde da bateria — {agora:%d/%m/%Y %H:%M}",
            notification_id="gestor_bateria_teste",
        )
        await self._notificar(
            "Bateria - Teste concluído",
            f"Teste da bateria concluído. Capacidade real de {cap:.0f} amperes-hora, "
            f"cerca de {kwh:.0f} quilowatts-hora, {saude:.0f} por cento da original.",
            alexa=True,
        )

    def _planejar(self, agora: datetime, L: dict, alvo: float, usar_rede: bool = False,
                  hora_meta: float | None = None, maximo: int | None = None,
                  corrente_reserva: int = 0) -> carga.DecisaoCarga | None:
        if L["soc"] is None or L["tensao"] is None:
            return None
        cfg_max = _f(self._estado("corrente_max_cfg"))
        cfg_min = _f(self._estado("corrente_min_cfg"))
        corrente_max = int(maximo if maximo is not None else (cfg_max or 40))
        teto = int(L["teto_termico"] or corrente_max)
        entrada = carga.EntradaCarga(
            agora=agora,
            soc=L["soc"],
            alvo_soc=alvo,
            capacidade_ah=self.capacidade_de_trabalho(),
            tensao=L["tensao"],
            excedente_w=self.excedente_medio(agora),
            perfil=self.perfil_excedente,
            fator=self.fator_previsao(),
            hora_meta=hora_meta if hora_meta is not None else float(self.a("carga_hora_meta")),
            corrente_min=int(cfg_min or 5),
            corrente_max=corrente_max,
            teto_termico=teto,
            temperatura=L["temperatura"],
            temp_suave=float(self.a("carga_temp_suave")),
            corrente_atual=int(L["corrente_max"]) if L["corrente_max"] is not None else None,
            fonte_atual=L["fonte"],
            margem=float(self.a("carga_margem")) / 100.0,
            distribuir=bool(self.a("carga_distribuida")),
            permitida=self.carga_permitida or usar_rede,
            usar_rede=usar_rede,
            corrente_reserva=corrente_reserva,
            importacao_critica=carga.importacao_critica_ativa(
                list(self._amostras_medidor), agora, JANELA_MEDIDOR_RAPIDA_S
            ),
        )
        d = carga.decidir(self.carga_est, entrada)
        self.decisao_carga = d
        for g in d.gravacoes:
            _LOGGER.info("[gestor_bateria] carga: %s (%s)", g, d.motivo)
        return d

    def motivo_sem_controle_carga(self, L: dict) -> str | None:
        if not self.a("controlar_carga"):
            return "controle de carga desligado"
        adm = self.override_admin()
        if adm:
            return adm
        if L["prioridade"] != teste.UTILITY:
            return "saída na bateria (SBU): sem carga AC"
        if L["bloqueio_termico"]:
            return "bloqueio térmico crítico"
        if (L["excedente"] is None and self.excedente_medidor_w is None) or L["corrente_max"] is None or L["fonte"] is None:
            return "sensores indisponíveis"
        return None

    async def _processar_carga(self, agora: datetime, L: dict) -> None:
        motivo = self.motivo_sem_controle_carga(L)
        if motivo:
            self.decisao_carga = carga.DecisaoCarga(motivo=motivo)
            return
        reserva_a = int(self.a("reserva_corrente")) if self.carregando_reserva else 0
        d = self._planejar(agora, L, alvo=self.janela.carga_max, corrente_reserva=reserva_a)
        if d is None:
            return
        if d.corrente is not None:
            await self._selecionar(self.ent["corrente_max"], str(d.corrente), numerico=True)
        if d.fonte is not None:
            await self._selecionar(self.ent["fonte_carga"], d.fonte)
            dia = agora.date().isoformat()
            if d.fonte == carga.FONTE_SO_SOL and d.motivo == "limite de carga atingido" and self._aviso_cheia_dia != dia:
                self._aviso_cheia_dia = dia
                await self._notificar(
                    "Inversor - Bateria Cheia",
                    f"🔋 Bateria em {L['soc']:.0f}% (limite de carga {self.janela.carga_max:.0f}%, "
                    f"{self.janela.motivo}). Carga AC pausada (Only PV).",
                )

    def reserva_ativa(self) -> float | None:
        """SoC da reserva para falta de energia, se ligada (o teste de saúde a suspende)."""
        if not self.a("reserva_rede") or self.teste.ativo:
            return None
        return float(self.a("reserva_soc"))

    async def _processar_reserva(self, soc: float, reserva: float | None) -> None:
        antes = self.carregando_reserva
        self.carregando_reserva = reserva is not None and limites.histerese_reserva(soc, reserva, antes)
        if antes and not self.carregando_reserva and reserva is not None:
            self._evento("reserva", f"reserva de {reserva:.0f}% atingida (SoC {soc:.0f}%)")
            await self._notificar(
                "Bateria - Reserva atingida",
                f"🔋 Bateria em {soc:.0f}%: reserva de {reserva:.0f}% para falta de energia garantida. "
                "A carga pela rede parou; o resto vem do sol.",
            )

    async def _processar_limites(self, L: dict) -> None:
        nec = (self.dados.get("necessidade") or {}).get("pct")
        modo = self.a("modo_limites") if self.a("gestao_limites") else limites.MODO_CAPACIDADE_MAXIMA
        reserva = self.reserva_ativa()
        self.janela = limites.calcular_janela(
            modo,
            manual_carga_max=float(self.a("carga_max_manual")),
            manual_descarga_min=float(self.a("descarga_min_manual")),
            soc_min_seguro=float(self.a("soc_min_seguro")),
            piso_longevidade=float(self.a("piso_longevidade")),
            teto_longevidade=float(self.a("teto_longevidade")),
            necessidade_pct=nec,
            margem_pct=float(self.a("margem_noite")),
            sincronizacao_pendente=self.sync_pendente() and not self.teste.ativo,
            reserva_pct=reserva,
        )
        self.janela = limites.aplicar_reserva(self.janela, reserva)
        soc = L["soc"]
        if soc is not None:
            self.carga_permitida = limites.histerese_carga(soc, self.janela.carga_max, self.carga_permitida)
            self.descarga_permitida = limites.histerese_descarga(
                soc, self.janela.descarga_min, self.descarga_permitida
            )
            await self._processar_reserva(soc, reserva)
        piso_atual = self._num("piso_vsoc")
        if piso_atual is not None and abs(piso_atual - self.janela.descarga_min) >= 1:
            await self._definir_numero(self.ent["piso_vsoc"], self.janela.descarga_min)
