"""SoC pela tensão de circuito aberto (OCV) de células LiFePO4.

Por que a OCV e não a tensão sob carga
--------------------------------------
Sob corrente, a tensão do banco inclui a queda na resistência interna e a
polarização; num LFP isso vale dezenas de mV por célula, o que no patamar
plano equivale a dezenas de % de SoC. Por isso a leitura só é usada depois de
um repouso (corrente ~0 por >= 1–2 h), quando a célula relaxa até a OCV.

Onde a OCV informa algo
-----------------------
A curva do LFP é quase plana entre ~20 % e ~85 % (≈ 1 mV por % de SoC por
célula). Com a resolução de 0,1 V do inversor (≈ 6,7 mV/célula em 15S) e a
histerese de ~10 mV do LFP, um ponto em 50 % tem incerteza de ±8–10 % de SoC.
Abaixo de ~25 % a curva inclina (4–45 mV/%) e a incerteza cai para ±1–3 %.
É por isso que o ponto de fundo do teste deve ficar perto de 20 % ou abaixo.

A tabela abaixo é o ramo de DESCARGA (OCV após descarregar e repousar) a
~25 °C, típica de células LFP prismáticas. O ramo de carga fica ~10–20 mV
acima; ele não é usado porque as âncoras de fundo vêm sempre após descarga.
"""
from __future__ import annotations

import math

# (SoC %, OCV por célula em V) — ramo de descarga, repouso >= 1 h, ~25 °C.
LFP_OCV_DESCARGA: tuple[tuple[float, float], ...] = (
    (0.0, 2.900),
    (3.0, 3.050),
    (5.0, 3.140),
    (8.0, 3.180),
    (10.0, 3.200),
    (15.0, 3.225),
    (20.0, 3.245),
    (30.0, 3.265),
    (40.0, 3.280),
    (50.0, 3.290),
    (60.0, 3.300),
    (70.0, 3.315),
    (80.0, 3.330),
    (90.0, 3.340),
    (95.0, 3.350),
    (100.0, 3.400),
)

# Incertezas (1 desvio-padrão) usadas no cálculo.
SIGMA_MODELO_V_CELULA = 0.008  # histerese + temperatura + dispersão entre células
SIGMA_SOC_MINIMO = 1.5  # piso: a curva real de cada banco difere da tabela
RESOLUCAO_PADRAO_V = 0.1  # resolução da tensão do banco lida no inversor


def _interp_soc(v_cel: float) -> float:
    tabela = LFP_OCV_DESCARGA
    if v_cel <= tabela[0][1]:
        return tabela[0][0]
    if v_cel >= tabela[-1][1]:
        return tabela[-1][0]
    for (s0, v0), (s1, v1) in zip(tabela, tabela[1:]):
        if v0 <= v_cel <= v1:
            if v1 == v0:
                return (s0 + s1) / 2.0
            return s0 + (v_cel - v0) * (s1 - s0) / (v1 - v0)
    return tabela[-1][0]  # pragma: no cover - inalcançável


def inclinacao_mv_por_pct(soc: float) -> float:
    """dV/dSoC da célula (mV por %) no trecho da tabela que contém ``soc``."""
    tabela = LFP_OCV_DESCARGA
    soc = min(max(soc, tabela[0][0]), tabela[-1][0])
    for (s0, v0), (s1, v1) in zip(tabela, tabela[1:]):
        if s0 <= soc <= s1:
            return (v1 - v0) * 1000.0 / (s1 - s0)
    return 0.0  # pragma: no cover


def sigma_soc_em(soc: float, celulas: int, resolucao_v: float = RESOLUCAO_PADRAO_V) -> float:
    """Incerteza (1σ, em pontos de %) do SoC lido pela OCV perto de ``soc``.

    Combina meia resolução do medidor (por célula) com o erro de modelo, e
    converte pela inclinação local da curva.
    """
    sigma_v_cel = math.hypot(resolucao_v / 2.0 / celulas, SIGMA_MODELO_V_CELULA)
    inclinacao_v = inclinacao_mv_por_pct(soc) / 1000.0
    if inclinacao_v <= 0:
        return 50.0
    return max(SIGMA_SOC_MINIMO, sigma_v_cel / inclinacao_v)


def soc_por_ocv(
    v_banco: float, celulas: int, resolucao_v: float = RESOLUCAO_PADRAO_V
) -> tuple[float, float]:
    """Converte a OCV do banco em (SoC %, incerteza 1σ em pontos de %)."""
    if celulas <= 0:
        raise ValueError("celulas deve ser > 0")
    soc = _interp_soc(v_banco / celulas)
    return round(soc, 2), round(sigma_soc_em(soc, celulas, resolucao_v), 2)


def ocv_por_soc(soc: float, celulas: int) -> float:
    """Inverso aproximado: OCV esperada do banco para um SoC (para relatórios)."""
    tabela = LFP_OCV_DESCARGA
    soc = min(max(soc, tabela[0][0]), tabela[-1][0])
    for (s0, v0), (s1, v1) in zip(tabela, tabela[1:]):
        if s0 <= soc <= s1:
            return round((v0 + (soc - s0) * (v1 - v0) / (s1 - s0)) * celulas, 2)
    return round(tabela[-1][1] * celulas, 2)  # pragma: no cover
