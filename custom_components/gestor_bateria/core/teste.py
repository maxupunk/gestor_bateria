"""Teste de saúde da bateria (máquina de estados pura) e detector de repouso.

Fluxo do teste
--------------
0. AGENDADO       pedido fora do horário de carga: espera o dia (regras normais).
1. CARREGANDO     de dia, casa na rede (Utility) + carga AC (sol + rede) na
                  corrente de teste, limitada pelo teto térmico, até a
                  sincronização 100 %.
1b. AGUARDANDO    cheia antes do horário da descarga: bateria parada em 100 %
                  enquanto o sol abastece a casa.
2. DESCARREGANDO  só dentro da janela de descarga (padrão 16 h → 9 h): casa na
                  bateria (SBU), sem carga AC, até o SoC contado chegar ao alvo
                  (padrão 15 %), ou a tensão de segurança, ou o inversor passar
                  sozinho para a rede. Fora da janela a descarga PAUSA (casa no
                  sol/rede, bateria parada) e continua no fim da tarde — a
                  contagem de Ah não se perde e o sol não é desperdiçado.
3. REPOUSO        casa na rede, bateria parada (corrente ~0) pelo tempo de
                  repouso (padrão 2 h). A OCV medida no fim dá o SoC real do
                  fundo → capacidade = Ah descarregados ÷ (100 − SoC fundo).
4. CONCLUÍDO      o gestor grava o resultado e devolve o controle às regras.

Enquanto o teste roda, as outras regras ficam suspensas (o gestor publica
``binary_sensor.gestor_bateria_teste_em_andamento``). Só comandos manuais do
administrador passam por cima: o teste entra em PAUSA e não força nada até o
administrador devolver o controle. A proteção térmica continua valendo.
"""
from __future__ import annotations

from collections import deque
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta
import math
from statistics import median

INATIVO = "Inativo"
AGENDADO = "Agendado (aguardando o dia para carregar)"
CARREGANDO = "Carregando até 100%"
AGUARDANDO = "Cheia, aguardando o horário da descarga"
DESCARREGANDO = "Descarregando até o alvo"
REPOUSO = "Repouso para medir a OCV"
CONCLUIDO = "Concluído"
FASES_ATIVAS = (CARREGANDO, AGUARDANDO, DESCARREGANDO, REPOUSO)

UTILITY = "UtilityFirst"
SBU = "SBU"
CARGA_SOL_E_REDE = "SolarAndUtility"
CARGA_SO_SOL = "OnlySolar"

DURACAO_MAXIMA = {
    CARREGANDO: timedelta(days=3),
    AGUARDANDO: timedelta(days=1),
    DESCARREGANDO: timedelta(days=4),
    REPOUSO: timedelta(hours=12),
}


@dataclass
class Comando:
    prioridade_saida: str
    fonte_carga: str
    corrente_carga: int | None = None


@dataclass
class EstadoTeste:
    fase: str = INATIVO
    inicio: str | None = None
    fase_desde: str | None = None
    soc_alvo: float = 20.0
    pausado: bool = False
    motivo_pausa: str = ""
    motivo_fim_descarga: str = ""
    ancora_topo: dict | None = None
    ocv: float | None = None
    origem: str = ""
    pausa_horario: bool = False

    @property
    def ativo(self) -> bool:
        return self.fase in FASES_ATIVAS

    @property
    def pendente(self) -> bool:
        """Ativo ou agendado (cancelável)."""
        return self.ativo or self.fase == AGENDADO

    def as_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict | None) -> "EstadoTeste":
        if not d:
            return cls()
        return cls(**{k: d[k] for k in cls.__dataclass_fields__ if k in d})


@dataclass
class Entrada:
    agora: datetime
    soc_contado: float | None
    tensao: float | None
    corrente: float | None
    sincronizou: bool = False
    ancora_topo: dict | None = None
    override_admin: str | None = None
    bloqueio_termico: bool = False
    corrente_teste: int = 40
    teto_termico: int = 40
    tensao_baixa: bool = False
    rede_assumiu: bool = False
    ocv_pronta: float | None = None
    janela_descarga: bool = True  # True dentro do horário permitido para descarregar


@dataclass
class Saida:
    comando: Comando | None = None
    eventos: list[tuple[str, str]] = field(default_factory=list)


def dentro_da_janela(hora: float, inicio: float, fim: float) -> bool:
    """True se ``hora`` está em [inicio, fim), aceitando janelas que viram a meia-noite."""
    if inicio == fim:
        return True
    if inicio < fim:
        return inicio <= hora < fim
    return hora >= inicio or hora < fim


def iniciar(
    estado: EstadoTeste,
    agora: datetime,
    soc_alvo: float,
    origem: str,
    janela_descarga: bool = False,
) -> None:
    """Começa a carga agora; se for horário de descarga (noite), agenda para o dia."""
    estado.fase = AGENDADO if janela_descarga else CARREGANDO
    estado.pausa_horario = False
    estado.inicio = agora.isoformat()
    estado.fase_desde = agora.isoformat()
    estado.soc_alvo = soc_alvo
    estado.pausado = False
    estado.motivo_pausa = ""
    estado.motivo_fim_descarga = ""
    estado.ancora_topo = None
    estado.ocv = None
    estado.origem = origem


def _mudar(estado: EstadoTeste, fase: str, agora: datetime) -> None:
    estado.fase = fase
    estado.fase_desde = agora.isoformat()


def passo(estado: EstadoTeste, e: Entrada) -> Saida:
    """Avança o teste um ciclo. Muta ``estado`` e devolve o comando desejado."""
    s = Saida()
    if estado.fase == AGENDADO:
        if e.janela_descarga:
            return s
        _mudar(estado, CARREGANDO, e.agora)
        s.eventos.append(("carga", "início da carga até 100%"))
    if not estado.ativo:
        return s

    # ---- comando manual do administrador tem prioridade ----
    if e.override_admin:
        if not estado.pausado:
            estado.pausado = True
            estado.motivo_pausa = e.override_admin
            s.eventos.append(("pausa", e.override_admin))
        return s
    if estado.pausado:
        estado.pausado = False
        s.eventos.append(("retoma", estado.motivo_pausa))
        estado.motivo_pausa = ""

    # ---- tempo máximo por fase ----
    desde = datetime.fromisoformat(estado.fase_desde) if estado.fase_desde else e.agora
    limite = DURACAO_MAXIMA.get(estado.fase)
    if limite and e.agora - desde > limite:
        s.eventos.append(("expirou", estado.fase))
        _mudar(estado, INATIVO, e.agora)
        return s

    if estado.fase == CARREGANDO:
        if e.sincronizou and e.ancora_topo:
            estado.ancora_topo = e.ancora_topo
            if e.janela_descarga:
                _mudar(estado, DESCARREGANDO, e.agora)
                s.eventos.append(("topo", "bateria sincronizada em 100%"))
            else:
                _mudar(estado, AGUARDANDO, e.agora)
                s.eventos.append(("aguardando", "bateria em 100%, descarga no horário programado"))
                s.comando = Comando(UTILITY, CARGA_SO_SOL)
                return s
        else:
            corrente = max(1, min(e.corrente_teste, e.teto_termico))
            s.comando = Comando(
                UTILITY,
                CARGA_SO_SOL if e.bloqueio_termico else CARGA_SOL_E_REDE,
                None if e.bloqueio_termico else corrente,
            )
            return s

    if estado.fase == AGUARDANDO:
        if not e.janela_descarga:
            s.comando = Comando(UTILITY, CARGA_SO_SOL)
            return s
        _mudar(estado, DESCARREGANDO, e.agora)
        s.eventos.append(("topo", "horário da descarga: casa na bateria"))

    if estado.fase == DESCARREGANDO:
        motivo = ""
        if e.soc_contado is not None and e.soc_contado <= estado.soc_alvo:
            motivo = f"SoC contado chegou a {e.soc_contado:.1f}%"
        elif e.tensao_baixa:
            motivo = f"tensão de segurança atingida ({e.tensao} V)"
        elif e.rede_assumiu:
            motivo = "o inversor passou sozinho para a rede (corte por tensão)"
        if motivo:
            estado.motivo_fim_descarga = motivo
            estado.pausa_horario = False
            _mudar(estado, REPOUSO, e.agora)
            s.eventos.append(("fim_descarga", motivo))
        elif not e.janela_descarga:
            if not estado.pausa_horario:
                estado.pausa_horario = True
                s.eventos.append(("pausa_dia", f"SoC {e.soc_contado}%"))
            s.comando = Comando(UTILITY, CARGA_SO_SOL)
            return s
        else:
            if estado.pausa_horario:
                estado.pausa_horario = False
                s.eventos.append(("retoma_descarga", f"SoC {e.soc_contado}%"))
            s.comando = Comando(SBU, CARGA_SO_SOL)
            return s

    if estado.fase == REPOUSO:
        if e.ocv_pronta is not None:
            estado.ocv = e.ocv_pronta
            _mudar(estado, CONCLUIDO, e.agora)
            s.eventos.append(("ocv", f"{e.ocv_pronta:.2f} V"))
            return s
        s.comando = Comando(UTILITY, CARGA_SO_SOL)
    return s


class DetectorRepouso:
    """Detecta bateria parada (|I| <= limite) e mede a OCV ao fim do repouso."""

    def __init__(
        self,
        limite_a: float = 1.0,
        janela_ocv_min: float = 10.0,
        v_min: float | None = None,
        v_max: float | None = None,
    ) -> None:
        self.limite_a = limite_a
        self.janela_ocv = timedelta(minutes=janela_ocv_min)
        self.v_min = v_min
        self.v_max = v_max
        self.desde: datetime | None = None
        self._amostras: deque[tuple[datetime, float]] = deque(maxlen=2000)

    def atualizar(self, agora: datetime, corrente: float | None, tensao: float | None) -> None:
        if corrente is None or tensao is None:
            return
        if not math.isfinite(corrente) or not math.isfinite(tensao):
            return
        if (self.v_min is not None and tensao < self.v_min) or (
            self.v_max is not None and tensao > self.v_max
        ):
            return
        if abs(corrente) <= self.limite_a:
            if self.desde is None:
                self.desde = agora
                self._amostras.clear()
            self._amostras.append((agora, tensao))
        else:
            self.desde = None
            self._amostras.clear()

    def horas(self, agora: datetime) -> float:
        if self.desde is None:
            return 0.0
        return (agora - self.desde).total_seconds() / 3600.0

    def ocv(self, agora: datetime, horas_minimas: float) -> float | None:
        """Mediana da tensão nos últimos minutos, se o repouso já durou o mínimo."""
        if self.desde is None or self.horas(agora) < horas_minimas:
            return None
        recentes = [v for t, v in self._amostras if agora - t <= self.janela_ocv]
        if len(recentes) < 3:
            return None
        return round(median(recentes), 2)
