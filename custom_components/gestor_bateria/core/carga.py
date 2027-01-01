"""Carga distribuída ao longo do dia (lógica pura, sem Home Assistant).

Problema
--------
Carregar sempre na corrente máxima enche a bateria no fim da manhã. O inversor
esquenta no começo da tarde, o teto térmico corta a corrente, e depois do
meio-dia a bateria já está cheia enquanto o sol ainda produz bem. Corrente alta
também significa mais perdas (I²R no inversor, cabos e células) e mais calor.

Solução
-------
1. **Quanto falta:** Ah até o limite de carga do dia, mais uma margem.
2. **Quanto sol ainda vem:** perfil do excedente por hora (mediana dos últimos
   dias), escalado pela previsão solar de hoje e corrigido pela medição atual na
   primeira hora.
3. **Nível de água:** a menor corrente constante L tal que
   Σ min(L, excedente previsto do intervalo) × Δt ≥ falta. Assim a carga fica o
   mais baixa e uniforme possível e ainda termina até a hora meta. Nas horas de
   pouco sol o excedente é o limite; nas de muito sol, L.
4. **Corrente aplicada** = min(L, excedente medido, máximo, teto térmico), em
   degraus. Só puxa da rede no teste de saúde ou abaixo da reserva para falta de
   energia; na reserva, na corrente lenta configurada (ou mais, se o sol der).
5. **Freio térmico suave:** a partir da temperatura suave a corrente desce um
   degrau a cada 10 min e não sobe até esfriar 3 °C, antes de a proteção
   térmica dura cortar a carga.
6. **EEPROM:** só grava quando muda. Reduções por falta de sol ou por calor são
   imediatas, para não importar da rede. Reduções só porque sobra tempo esperam
   1 h. Aumentos esperam 20 min da última mudança. Cada gravação é contada.
"""
from __future__ import annotations

import math
from dataclasses import asdict, dataclass, field
from datetime import datetime
from statistics import median

FONTE_SOL_E_REDE = "SolarAndUtility"
FONTE_SO_SOL = "OnlySolar"

SLOT_H = 0.25
MINUTOS_ENTRE_AUMENTOS = 20
MINUTOS_ENTRE_REDUCOES_PLANO = 60  # reduzir só porque sobra tempo não tem pressa
HISTERESE_PLANO_A = 1.5
RESERVA_MINIMA = 0.05  # da capacidade: o ritmo recalculado não fica "correndo atrás"
MINUTOS_ENTRE_FREIOS = 10
HISTERESE_TERMICA = 3.0
TOLERANCIA_EXCEDENTE_A = 0.0  # acima do piso mínimo, nunca importar propositalmente para carregar
PISO_FATOR_LIGAR = 0.70  # inicia corrente_min (5 A) com >= 70% em sol (~3,5 A DC ≈ 175 W)
PISO_FATOR_MANTER = 0.40  # mantém corrente_min (5 A) enquanto >= 40% em sol (~2,0 A DC ≈ 100 W)
AMOSTRAS_MINIMAS_HORA = 3

# Controle em malha fechada pelo medidor real da entrada (zero-export / anti-importação)
EFICIENCIA_CARREGADOR_AC = 0.89
MARGEM_INVARIANTE_EXPORT_W = 100.0  # |P_medidor| > P_anenji_grid_in + 100 W garante exportação física
MARGEM_ANTI_IMPORT_W = 0.0  # acima do piso, o arredondamento para baixo já zera importação sem cortar 10→5 A à toa
LIMIAR_IMPORTACAO_CRITICA_W = 150.0  # acima do piso (> corrente_min): desce degrau rápido até 5 A
IMPORTACAO_CRITICA_PISO_W = 250.0  # já no piso mínimo (5 A): acima disso o sol sumiu e corta para OnlySolar


def _normalizar_direcao(direcao: str | None) -> str | None:
    """Interpreta texto ('exporting'/'importing') ou potência líquida assinada (>0 export, <0 import)."""
    if direcao is None:
        return None
    s = str(direcao).strip().lower()
    if not s:
        return None
    if s in ("exporting", "exportando", "export"):
        return "exportando"
    if s in ("importing", "importando", "import"):
        return "importando"
    if s in ("balanced", "equilibrado", "idle", "zero"):
        return "equilibrado"
    try:
        v = float(s)
    except ValueError:
        return None
    if not math.isfinite(v):
        return None
    if v > 50.0:
        return "exportando"
    if v < -50.0:
        return "importando"
    return "equilibrado"


def excedente_pelo_medidor(
    medidor_w: float | None,
    anenji_grid_in_w: float | None,
    direcao: str | None,
    corrente_carga_real_a: float | None,
    tensao_v: float,
    eficiencia: float = EFICIENCIA_CARREGADOR_AC,
    margem_w: float = MARGEM_ANTI_IMPORT_W,
    corrente_min_a: float = 5.0,
) -> tuple[float | None, str]:
    """Calcula o excedente DC disponível para a bateria a partir do medidor da entrada.

    Invariante física (microinversores antes da entrada AC do Anenji):
    * Se ``|P_medidor| > P_anenji_grid_in + 100 W``, é fisicamente impossível
      estar importando: todo o excesso está sendo exportado, mesmo que o sensor
      de direção esteja defasado pelo ``solarman``.
    * Na zona ``|P_medidor| <= P_anenji_grid_in + 100 W``, usa a direção
      confirmada: acima do piso mínimo (``> corrente_min_a``), importação
      ``> 150 W`` sinaliza ``importando_critico`` para descer degrau rápido;
      já no piso mínimo (``<= corrente_min_a``), tolera complemento leve até
      ``IMPORTACAO_CRITICA_PISO_W`` (250 W) antes de sinalizar corte rápido.
    """
    if medidor_w is None or not math.isfinite(medidor_w):
        return None, "indisponivel"
    p_med = abs(medidor_w)
    tensao = max(tensao_v, 40.0)
    i_real = max(0.0, corrente_carga_real_a or 0.0)
    p_bat_dc = i_real * tensao
    p_bat_ac = p_bat_dc / eficiencia

    # Invariante física: exportação garantida independente do sensor de direção
    if (
        anenji_grid_in_w is not None
        and math.isfinite(anenji_grid_in_w)
        and p_med > max(0.0, anenji_grid_in_w) + MARGEM_INVARIANTE_EXPORT_W
    ):
        excedente_ac = p_bat_ac + p_med - margem_w
        return round(max(0.0, excedente_ac * eficiencia), 1), "exportando_invariante"

    dir_norm = _normalizar_direcao(direcao)
    if dir_norm == "importando":
        excedente_ac = p_bat_ac - p_med - margem_w
        no_piso = i_real <= corrente_min_a + 0.5
        limiar = IMPORTACAO_CRITICA_PISO_W if no_piso else LIMIAR_IMPORTACAO_CRITICA_W
        fluxo = "importando_critico" if p_med > limiar else "importando"
        return round(max(0.0, excedente_ac * eficiencia), 1), fluxo
    if dir_norm == "exportando":
        excedente_ac = p_bat_ac + p_med - margem_w
        return round(max(0.0, excedente_ac * eficiencia), 1), "exportando"
    if dir_norm == "equilibrado":
        excedente_ac = p_bat_ac - margem_w
        return round(max(0.0, excedente_ac * eficiencia), 1), "equilibrado"
    return None, "ambiguo"


def importacao_critica_ativa(
    amostras_medidor: list[tuple[datetime, float, str]],
    agora: datetime,
    janela_import_s: float = 65.0,
) -> bool:
    """True se há 2 leituras consecutivas de importação crítica na janela rápida."""
    rapidas = [
        s for s in amostras_medidor if (agora - s[0]).total_seconds() <= janela_import_s
    ]
    return len(rapidas) >= 2 and all(s[2] == "importando_critico" for s in rapidas[-2:])


def combinar_excedentes(
    amostras_solar: list[tuple[datetime, float]],
    amostras_medidor: list[tuple[datetime, float, str]],
    agora: datetime,
    janela_longa_min: float = 10.0,
    janela_curta_min: float = 3.0,
    janela_import_s: float = 65.0,
) -> float | None:
    """Combina o excedente solar (feedforward) com o medidor real (malha fechada).

    * Sem amostras recentes do medidor: comportamento 100% igual ao anterior.
    * Importação crítica confirmada (2 amostras consecutivas na janela rápida):
      reduz/corta imediatamente sem esperar a média de 3 min.
    * Exportação garantida pela invariante física: confia no medidor mesmo acima
      do ``solarman`` defasado.
    * Zona não-invariante: usa ``min(medidor, solar)`` para nunca acelerar carga
      por um falso flip de direção durante nuvens.
    """
    medias_solar = []
    for mins in (janela_longa_min, janela_curta_min):
        v = [w for t, w in amostras_solar if (agora - t).total_seconds() <= mins * 60.0]
        if v:
            medias_solar.append(sum(v) / len(v))
    exc_solar = min(medias_solar) if medias_solar else None

    med_curtas = [
        s for s in amostras_medidor if (agora - s[0]).total_seconds() <= janela_curta_min * 60.0
    ]
    if not med_curtas:
        return exc_solar

    # Corte rápido em importação crítica confirmada (2 leituras consecutivas ~30–60 s)
    if importacao_critica_ativa(med_curtas, agora, janela_import_s):
        rapidas = [s for s in med_curtas if (agora - s[0]).total_seconds() <= janela_import_s]
        w_med = min(s[1] for s in rapidas[-2:])
        return min(w_med, exc_solar) if exc_solar is not None else w_med

    med_longas = [
        s[1] for s in amostras_medidor if (agora - s[0]).total_seconds() <= janela_longa_min * 60.0
    ]
    exc_med = min(
        sum(s[1] for s in med_curtas) / len(med_curtas),
        sum(med_longas) / len(med_longas),
    )
    if med_curtas[-1][2] == "exportando_invariante":
        return exc_med
    return min(exc_med, exc_solar) if exc_solar is not None else exc_med


def perfil_mediano(amostras: list[tuple[int, float]]) -> dict[int, float]:
    """Mediana do excedente (W) por hora do dia, a partir de (hora, média da hora)."""
    por_hora: dict[int, list[float]] = {}
    for hora, w in amostras:
        por_hora.setdefault(int(hora), []).append(max(0.0, float(w)))
    return {h: median(v) for h, v in por_hora.items() if len(v) >= AMOSTRAS_MINIMAS_HORA}


def fator_previsao(previsto_kwh: float | None, tipico_kwh: float | None, calibracao: float | None = None) -> float:
    """Quanto o dia de hoje deve render em relação a um dia típico recente.

    ``calibracao`` = produção real ÷ previsão nos dias recentes: a previsão
    costuma ter outra escala que a medição (ex.: 48 kWh previstos em dia limpo
    para 32 kWh medidos), e sem corrigir o fator satura otimista.
    """
    if not previsto_kwh or not tipico_kwh or previsto_kwh <= 0 or tipico_kwh <= 0:
        return 1.0
    return max(0.2, min(1.5, previsto_kwh * (calibracao or 1.0) / tipico_kwh))


def calibracao_previsao(pares: list[tuple[float, float]]) -> float | None:
    """Mediana de produção real ÷ previsão, de (real_kwh, previsto_kwh) por dia."""
    r = [real / prev for real, prev in pares if prev > 1.0 and real > 0.0]
    if len(r) < 3:
        return None
    return round(max(0.3, min(2.0, median(r))), 3)


def slots_excedente(
    perfil: dict[int, float],
    hora_agora: float,
    hora_meta: float,
    fator: float,
    excedente_agora_w: float | None,
    tensao: float,
) -> list[tuple[float, float]]:
    """Excedente previsto de agora até a hora meta: lista de (A, duração em h).

    Intervalos alinhados aos quartos de hora; cada um usa o perfil da hora em que
    cai. Na primeira hora mistura a medição atual com o perfil (peso decrescente),
    para reagir a um dia mais nublado ou mais limpo que a previsão.
    """
    slots: list[tuple[float, float]] = []
    a = hora_agora
    while a < hora_meta - 1e-9:
        b = min(hora_meta, (math.floor(a / SLOT_H + 1e-9) + 1) * SLOT_H)
        meio = (a + b) / 2
        previsto = perfil.get(int(meio), 0.0) * fator
        if excedente_agora_w is not None:
            peso = max(0.0, 1.0 - (meio - hora_agora))
            previsto = peso * excedente_agora_w + (1.0 - peso) * previsto
        slots.append((max(0.0, previsto) / tensao, b - a))
        a = b
    return slots


def nivel_agua(slots: list[tuple[float, float]], necessidade_ah: float,
               maximo_a: float) -> tuple[float, bool]:
    """Menor corrente constante que entrega ``necessidade_ah`` dentro do excedente.

    ``slots`` é uma lista de (excedente em A, duração em h). Retorna (corrente,
    viável). Se nem o máximo dá conta, retorna (máximo, False).
    """
    if necessidade_ah <= 0:
        return 0.0, True

    def entrega(nivel: float) -> float:
        return sum(min(nivel, amp) * dur for amp, dur in slots)

    if entrega(maximo_a) < necessidade_ah:
        return float(maximo_a), False
    lo, hi = 0.0, float(maximo_a)
    for _ in range(40):
        meio = (lo + hi) / 2
        if entrega(meio) >= necessidade_ah:
            hi = meio
        else:
            lo = meio
    return hi, True


def _degrau_abaixo(a: float, passo: int) -> int:
    return int(math.floor(a / passo + 1e-9) * passo)


def _degrau_acima(a: float, passo: int) -> int:
    return int(math.ceil(a / passo - 1e-9) * passo)


@dataclass
class EntradaCarga:
    agora: datetime
    soc: float
    alvo_soc: float
    capacidade_ah: float
    tensao: float
    excedente_w: float | None  # média recente (DC disponível)
    perfil: dict[int, float]
    fator: float
    hora_meta: float
    corrente_min: int
    corrente_max: int
    teto_termico: int
    temperatura: float | None
    temp_suave: float
    corrente_atual: int | None  # o que o inversor está usando agora
    fonte_atual: str | None
    margem: float = 0.15
    distribuir: bool = True
    permitida: bool = True
    usar_rede: bool = False  # só no teste de saúde: carga garantida mesmo sem sol
    corrente_reserva: int = 0  # > 0: abaixo da reserva, carrega pela rede ao menos nesta corrente
    importacao_critica: bool = False  # 2 leituras consecutivas de importação crítica no medidor
    passo: int = 5


@dataclass
class EstadoCarga:
    ultima_mudanca: str | None = None
    freio_termico: bool = False
    gravacoes: int = 0
    dia: str | None = None
    historico: list = field(default_factory=list)

    def as_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict | None) -> "EstadoCarga":
        if not d:
            return cls()
        return cls(**{k: d[k] for k in cls.__dataclass_fields__ if k in d})


@dataclass
class DecisaoCarga:
    corrente: int | None = None  # None = não mexer
    fonte: str | None = None
    alvo_a: int = 0
    plano_a: float = 0.0
    falta_ah: float = 0.0
    horas: float = 0.0
    excedente_a: float | None = None
    viavel: bool = True
    pela_reserva: bool = False  # a corrente vem da reserva (pode puxar da rede)
    motivo: str = ""
    gravacoes: list[str] = field(default_factory=list)


def _minutos_desde(est: EstadoCarga, agora: datetime) -> float:
    if not est.ultima_mudanca:
        return 1e9
    try:
        t = datetime.fromisoformat(est.ultima_mudanca)
    except ValueError:
        return 1e9
    return (agora - t).total_seconds() / 60.0


def decidir(est: EstadoCarga, e: EntradaCarga) -> DecisaoCarga:
    """Calcula a corrente de carga e decide o que gravar no inversor."""
    dia = e.agora.date().isoformat()
    if est.dia != dia:
        est.dia, est.gravacoes = dia, 0

    hora = e.agora.hour + e.agora.minute / 60.0
    d = DecisaoCarga(horas=round(max(0.0, e.hora_meta - hora), 2))
    base = max(0.0, (e.alvo_soc - e.soc) / 100.0 * e.capacidade_ah)
    d.falta_ah = round(max(base * (1.0 + e.margem), base + RESERVA_MINIMA * e.capacidade_ah) if base > 0 else 0.0, 1)
    tensao = max(e.tensao, 40.0)
    d.excedente_a = None if e.excedente_w is None else round(e.excedente_w / tensao, 1)
    teto = min(e.corrente_max, e.teto_termico)

    # freio térmico suave (antes da proteção dura)
    if e.temperatura is not None:
        if e.temperatura >= e.temp_suave:
            est.freio_termico = True
        elif e.temperatura <= e.temp_suave - HISTERESE_TERMICA:
            est.freio_termico = False
    minutos = _minutos_desde(est, e.agora)
    if est.freio_termico and e.corrente_atual:
        if e.temperatura is not None and e.temperatura >= e.temp_suave and minutos >= MINUTOS_ENTRE_FREIOS:
            teto = min(teto, e.corrente_atual - e.passo)
        else:
            teto = min(teto, e.corrente_atual)

    if not e.permitida or d.falta_ah <= 0:
        d.motivo = "limite de carga atingido"
        alvo = 0
    else:
        if e.usar_rede:
            # teste: corrente uniforme até a meta, sol ou rede
            if d.horas > SLOT_H:
                d.plano_a = d.falta_ah / d.horas
            else:
                d.plano_a = float(teto)
            d.motivo = "teste de saúde: ritmo uniforme até a meta"
            alvo = min(_degrau_acima(d.plano_a, e.passo), _degrau_abaixo(teto, e.passo))
        else:
            if e.distribuir and d.horas > SLOT_H:
                slots = slots_excedente(e.perfil, hora, e.hora_meta, e.fator, e.excedente_w, tensao)
                d.plano_a, d.viavel = nivel_agua(slots, d.falta_ah, teto)
                d.motivo = ("ritmo distribuído até a meta" if d.viavel
                            else "previsão não alcança a meta: todo o excedente")
            else:
                d.plano_a = float(teto)
                d.motivo = "seguindo o excedente" if not e.distribuir else "passou da hora meta: todo o excedente"
            limite_exc = (e.excedente_w / tensao + TOLERANCIA_EXCEDENTE_A) if e.excedente_w is not None else 0.0
            teto_degrau = _degrau_abaixo(teto, e.passo)
            limite_fisico = min(_degrau_abaixo(limite_exc, e.passo), teto_degrau)
            # Histerese exclusiva do piso mínimo (ex.: 5 A): o inversor não tem
            # degrau entre 0 e corrente_min, então evita cortar em quedas leves
            # de sol sem permitir importação nos degraus maiores (>= 10 A).
            carregando_agora = e.fonte_atual == FONTE_SOL_E_REDE
            no_piso_critico = e.importacao_critica and (
                e.corrente_atual is None or e.corrente_atual <= e.corrente_min
            )
            if limite_fisico < e.corrente_min <= teto_degrau and not no_piso_critico:
                limiar_piso = e.corrente_min * (
                    PISO_FATOR_MANTER if carregando_agora else PISO_FATOR_LIGAR
                )
                if limite_exc >= limiar_piso:
                    limite_fisico = e.corrente_min
                    d.motivo = (
                        "piso mínimo mantido (pequeno complemento da rede)"
                        if carregando_agora
                        else "piso mínimo iniciado (>= 70% em excedente solar)"
                    )
            degrau_plano = _degrau_acima(d.plano_a, e.passo)
            atual = e.corrente_atual
            if atual and atual <= limite_fisico:
                # histerese: o ritmo oscila perto da fronteira de um degrau
                if degrau_plano > atual and d.plano_a <= atual + HISTERESE_PLANO_A:
                    degrau_plano = atual
                elif degrau_plano < atual and (d.plano_a > atual - e.passo - HISTERESE_PLANO_A
                                               or minutos < MINUTOS_ENTRE_REDUCOES_PLANO):
                    degrau_plano = atual  # sobra tempo, mas sem pressa para gravar
            alvo = min(degrau_plano, limite_fisico)
        if est.freio_termico:
            d.motivo += f"; freio térmico ({e.temperatura:.0f} °C)"
        if alvo < e.corrente_min:
            if e.usar_rede:
                alvo = e.corrente_min
            else:
                d.motivo = "excedente insuficiente" if d.falta_ah > 0 else d.motivo
                alvo = 0
        reserva = min(e.corrente_reserva, int(teto)) if e.corrente_reserva > 0 else 0
        if reserva > alvo:
            alvo = reserva
            d.pela_reserva = True
            d.motivo = f"abaixo da reserva: carga lenta pela rede ({reserva} A)"
            if est.freio_termico:
                d.motivo += f"; freio térmico ({e.temperatura:.0f} °C)"
    d.plano_a = round(d.plano_a, 1)
    d.alvo_a = alvo

    # o que gravar
    if alvo == 0:
        if e.fonte_atual != FONTE_SO_SOL:
            d.fonte = FONTE_SO_SOL
    elif (e.fonte_atual == FONTE_SO_SOL and minutos < MINUTOS_ENTRE_FREIOS
          and not e.usar_rede and e.corrente_reserva <= 0):
        d.motivo += "; aguardando para retomar (evita liga/desliga com nuvens)"
    else:
        atual = e.corrente_atual
        pausada = e.fonte_atual != FONTE_SOL_E_REDE
        if atual is None or alvo < atual or (alvo > atual and (pausada or minutos >= MINUTOS_ENTRE_AUMENTOS)):
            if atual != alvo:
                d.corrente = alvo
        if pausada:
            d.fonte = FONTE_SOL_E_REDE
    if d.corrente is not None:
        d.gravacoes.append(f"corrente {e.corrente_atual}→{d.corrente} A")
    if d.fonte is not None:
        d.gravacoes.append(f"fonte {e.fonte_atual}→{d.fonte}")
    if d.gravacoes:
        est.ultima_mudanca = e.agora.isoformat()
        est.gravacoes += len(d.gravacoes)
        est.historico.append(f"{e.agora:%d/%m %H:%M} " + ", ".join(d.gravacoes) + f" ({d.motivo})")
        del est.historico[:-20]
    return d
