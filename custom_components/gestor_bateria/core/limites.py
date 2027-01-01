"""Janela de operação da bateria (até onde carregar / descarregar).

Modos
-----
* Manual             – o administrador define carga máxima e descarga mínima.
* Longevidade        – janela calculada pelo histórico: piso fixo (padrão 20 %)
  e teto só o necessário para a demanda típica da noite + margem, limitado a
  80 %. LFP envelhece menos ciclando no meio (≈20–80 %) e ficando menos tempo
  em SoC alto (envelhecimento calendárico).
* Capacidade máxima  – 100 % até o mínimo seguro.

Por cima de qualquer modo, a cada N dias o teto sobe para 100 % até a
sincronização acontecer (recalibra o vSoC e equaliza as células pelo BMS).

Reserva para falta de energia (opcional): o piso sobe até a reserva, para a
casa não gastar essa energia à noite, e abaixo dela a carga pode vir da rede,
devagar (ver ``core.carga``).
"""
from __future__ import annotations

import math
from dataclasses import dataclass

MODO_MANUAL = "Manual"
MODO_LONGEVIDADE = "Longevidade (automático)"
MODO_CAPACIDADE_MAXIMA = "Capacidade máxima (automático)"
MODOS = (MODO_LONGEVIDADE, MODO_CAPACIDADE_MAXIMA, MODO_MANUAL)

TETO_LONGEVIDADE_PADRAO = 80.0
TETO_LONGEVIDADE_MINIMO = 50.0
FOLGA_MINIMA_JANELA = 15.0  # teto - piso nunca menor que isso


@dataclass
class Janela:
    carga_max: float
    descarga_min: float
    motivo: str


def _arred5_cima(x: float) -> float:
    return float(math.ceil(x / 5.0) * 5)


def percentil(valores: list[float], p: float) -> float | None:
    """Percentil com interpolação linear (p em 0..100)."""
    v = sorted(x for x in valores if x is not None)
    if not v:
        return None
    if len(v) == 1:
        return v[0]
    k = (len(v) - 1) * p / 100.0
    lo = math.floor(k)
    hi = math.ceil(k)
    return v[lo] + (v[hi] - v[lo]) * (k - lo)


def calcular_janela(
    modo: str,
    *,
    manual_carga_max: float,
    manual_descarga_min: float,
    soc_min_seguro: float,
    piso_longevidade: float,
    teto_longevidade: float = TETO_LONGEVIDADE_PADRAO,
    necessidade_pct: float | None = None,
    margem_pct: float = 10.0,
    sincronizacao_pendente: bool = False,
    reserva_pct: float | None = None,
) -> Janela:
    soc_min_seguro = min(max(soc_min_seguro, 5.0), 40.0)

    if modo == MODO_MANUAL:
        carga = min(max(manual_carga_max, 30.0), 100.0)
        desc = min(max(manual_descarga_min, soc_min_seguro), 90.0)
        if carga - desc < FOLGA_MINIMA_JANELA:
            desc = max(soc_min_seguro, carga - FOLGA_MINIMA_JANELA)
        motivo = f"manual: {desc:.0f}–{carga:.0f}%"
    elif modo == MODO_CAPACIDADE_MAXIMA:
        carga, desc = 100.0, soc_min_seguro
        motivo = f"capacidade máxima: {desc:.0f}–100%"
    else:
        piso_base = max(piso_longevidade, soc_min_seguro)
        reserva_ativa = (
            min(max(reserva_pct, 0.0), 100.0 - FOLGA_MINIMA_JANELA)
            if reserva_pct is not None and reserva_pct > piso_base
            else None
        )
        piso = reserva_ativa if reserva_ativa is not None else piso_base
        teto_max = min(max(teto_longevidade, TETO_LONGEVIDADE_MINIMO), 100.0)
        if necessidade_pct is None:
            carga = max(teto_max, min(100.0, piso + FOLGA_MINIMA_JANELA))
            desc = piso
            motivo = (
                f"longevidade: histórico insuficiente, janela padrão {desc:.0f}–{carga:.0f}%"
            )
        else:
            alvo = _arred5_cima(piso + necessidade_pct + margem_pct)
            carga = min(max(alvo, TETO_LONGEVIDADE_MINIMO), teto_max)
            desc = piso
            if piso + necessidade_pct + margem_pct > teto_max and reserva_ativa is None:
                # Demanda maior que a janela confortável (sem reserva travando o piso):
                # desce o piso até o mínimo seguro + 5 antes de abrir mão da noite na bateria.
                desc = max(soc_min_seguro + 5.0, carga - necessidade_pct - margem_pct)
                desc = float(math.floor(desc))
            motivo = (
                f"longevidade: noite típica usa {necessidade_pct:.0f}% (+{margem_pct:.0f}% "
                f"de margem) → {desc:.0f}–{carga:.0f}%"
            )
        if carga - desc < FOLGA_MINIMA_JANELA:
            carga = min(100.0, desc + FOLGA_MINIMA_JANELA)
        if reserva_ativa is not None:
            motivo += f" · reserva de {reserva_ativa:.0f}% para falta de energia"

    if sincronizacao_pendente and carga < 100.0:
        carga = 100.0
        motivo += " · hoje sobe a 100% para sincronizar/equalizar"
    return Janela(round(carga, 1), round(desc, 1), motivo)


def histerese_carga(soc: float, carga_max: float, anterior: bool, banda: float = 3.0) -> bool:
    """True = pode carregar. Desliga ao atingir o teto; religa só abaixo do teto − banda."""
    if carga_max >= 100.0:
        return soc < 99.9 if anterior else soc <= 100.0 - banda
    if anterior:
        return soc < carga_max
    return soc <= carga_max - banda


def histerese_descarga(soc: float, descarga_min: float, anterior: bool, banda: float = 5.0) -> bool:
    """True = pode descarregar. Desliga no piso; religa só acima do piso + banda."""
    if anterior:
        return soc > descarga_min
    return soc >= descarga_min + banda


def aplicar_reserva(janela: Janela, reserva_pct: float | None) -> Janela:
    """Sobe o piso até a reserva (e o teto, se preciso, para manter a folga mínima)."""
    if reserva_pct is None or reserva_pct <= janela.descarga_min:
        return janela
    reserva = min(max(reserva_pct, 0.0), 100.0 - FOLGA_MINIMA_JANELA)
    carga = max(janela.carga_max, min(100.0, reserva + FOLGA_MINIMA_JANELA))
    motivo = f"{janela.motivo} · reserva de {reserva:.0f}% para falta de energia"
    return Janela(round(carga, 1), round(reserva, 1), motivo)


def histerese_reserva(soc: float, reserva_pct: float, anterior: bool, banda: float = 2.0) -> bool:
    """True = abaixo da reserva, carregar pela rede. Para na reserva; volta só abaixo de reserva − banda."""
    if anterior:
        return soc < reserva_pct
    return soc <= reserva_pct - banda
