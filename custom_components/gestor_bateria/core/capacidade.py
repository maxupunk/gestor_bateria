"""Capacidade real (Ah) a partir de duas âncoras de SoC conhecidas.

Método ("entre âncoras")
-----------------------
Capacidade = Ah líquidos que passaram entre dois instantes ÷ diferença de SoC
entre eles. Os Ah vêm da contagem de Coulomb (corrente integrada); o SoC de
cada ponta vem de um evento físico bem definido:

* âncora de TOPO  – sincronização a 100 % (tensão de absorção + corrente de
  cauda). Joelho superior do LFP: preciso (±2 %).
* âncora de FUNDO – OCV após repouso, em SoC baixo (joelho inferior), onde a
  curva tem inclinação útil. Ver ``ocv.py``.

Funciona nos dois sentidos: topo → fundo (descarga) ou fundo → topo (carga).
O "descarregar até 50 % e dobrar" é o caso particular Cap = Ah ÷ (1 − 0,5);
a diferença é que aqui a incerteza do ponto final entra na conta e mostra que
50 % (patamar plano) dá ±15–20 %, enquanto ~20 % dá ±3 %.
"""
from __future__ import annotations

import math
from dataclasses import asdict, dataclass, field

TOPO = "topo"
FUNDO = "fundo"

ETA_COULOMB_CARGA = 0.995  # LFP: fração dos Ah de carga que ficam na célula
SIGMA_MEDICAO_REL = 0.02  # erro do sensor de corrente do inversor + η (1σ relativo)
SIGMA_TOPO = 2.0  # incerteza (pontos de %) da sincronização em 100 %
DELTA_SOC_MINIMO = 40.0  # abaixo disso a estimativa é fraca demais
REFLUXO_MAXIMO = 0.15  # fluxo contrário tolerado (fração do fluxo principal)
FATOR_MIN_NOMINAL = 0.35  # abaixo disso (ex.: 81 Ah num banco de 600 Ah) é medição corrompida
FATOR_MAX_NOMINAL = 1.50
VARIACAO_BANCO_ARQUIVAR = 0.05  # mudança > 5% na capacidade nominal arquiva medições do banco antigo


def capacidade_plausivel(capacidade_ah: float, nominal_ah: float | None) -> bool:
    """True se ``capacidade_ah`` está dentro da faixa plausível em relação à nominal."""
    if not math.isfinite(capacidade_ah) or capacidade_ah <= 0:
        return False
    if nominal_ah is None or not math.isfinite(nominal_ah) or nominal_ah <= 0:
        return True
    return FATOR_MIN_NOMINAL * nominal_ah <= capacidade_ah <= FATOR_MAX_NOMINAL * nominal_ah


def arquivar_se_banco_mudou(dados: dict, nominal_ah: float, quando: str) -> tuple[bool, float | None, int]:
    """Arquiva estimativas/âncoras se a capacidade nominal do banco mudou > 5%.

    Retorna ``(arquivou, nominal_anterior, qtd_arquivadas)``.
    """
    ref = dados.get("nominal_ah_referencia")
    try:
        ref_f = float(ref) if ref is not None else None
    except (TypeError, ValueError):
        ref_f = None
    if ref_f is None or ref_f <= 0:
        dados["nominal_ah_referencia"] = nominal_ah
        return False, None, 0
    if abs(nominal_ah - ref_f) / ref_f <= VARIACAO_BANCO_ARQUIVAR:
        return False, ref_f, 0
    antigas = list(dados.get("estimativas") or [])
    if antigas:
        arq = dados.setdefault("estimativas_arquivadas", [])
        arq.append(
            {
                "arquivado_em": quando,
                "nominal_ah_anterior": ref_f,
                "nominal_ah_novo": nominal_ah,
                "estimativas": antigas,
            }
        )
        del arq[:-10]
    dados["estimativas"] = []
    dados.pop("ancora_topo", None)
    dados.pop("ancora_fundo", None)
    dados.pop("ultimo_resultado", None)
    dados["nominal_ah_referencia"] = nominal_ah
    return True, ref_f, len(antigas)


@dataclass
class Ancora:
    tipo: str  # TOPO | FUNDO
    soc: float  # %
    sigma: float  # pontos de %
    ah_saida: float  # contador acumulado de Ah descarregados no instante
    ah_entrada: float  # contador acumulado de Ah carregados no instante
    quando: str  # ISO 8601
    origem: str = ""  # texto livre: "sync vSoC", "OCV 46,5 V após 2 h" ...

    def as_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict | None) -> "Ancora | None":
        if not d:
            return None
        return cls(**{k: d[k] for k in cls.__dataclass_fields__ if k in d})


@dataclass
class Estimativa:
    capacidade_ah: float
    sigma_ah: float
    delta_soc: float
    sentido: str  # "descarga" | "carga"
    ah_principais: float
    quando: str
    origem: str = ""
    detalhes: dict = field(default_factory=dict)

    @property
    def sigma_rel(self) -> float:
        return self.sigma_ah / self.capacidade_ah if self.capacidade_ah else 1.0

    def as_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "Estimativa":
        return cls(**{k: d[k] for k in cls.__dataclass_fields__ if k in d})


def estimar(
    inicio: Ancora,
    fim: Ancora,
    eta_carga: float = ETA_COULOMB_CARGA,
    delta_soc_minimo: float = DELTA_SOC_MINIMO,
    nominal_ah: float | None = None,
) -> tuple[Estimativa | None, str]:
    """Estimativa de capacidade entre duas âncoras, ou (None, motivo)."""
    d_saida = fim.ah_saida - inicio.ah_saida
    d_entrada = fim.ah_entrada - inicio.ah_entrada
    if d_saida < -0.5 or d_entrada < -0.5:
        return None, "contadores de Ah reiniciaram entre as âncoras"
    delta_soc = inicio.soc - fim.soc  # > 0 descarga, < 0 carga
    if abs(delta_soc) < delta_soc_minimo:
        return None, f"variação de SoC pequena demais ({abs(delta_soc):.0f} pontos)"

    if delta_soc > 0:
        sentido, principal, contrario = "descarga", d_saida, d_entrada * eta_carga
    else:
        sentido, principal, contrario = "carga", d_entrada * eta_carga, d_saida
    if principal <= 0:
        return None, "sem fluxo de Ah no sentido esperado"
    if contrario > REFLUXO_MAXIMO * principal:
        return None, (
            f"fluxo contrário alto ({contrario:.0f} Ah contra {principal:.0f} Ah)"
        )

    liquido = principal - contrario
    capacidade = liquido / (abs(delta_soc) / 100.0)
    if not capacidade_plausivel(capacidade, nominal_ah):
        return None, (
            f"capacidade fora da faixa plausível ({capacidade:.0f} Ah para banco "
            f"nominal de {nominal_ah:.0f} Ah)"
        )
    sigma_rel = math.hypot(
        math.hypot(inicio.sigma, fim.sigma) / abs(delta_soc), SIGMA_MEDICAO_REL
    )
    est = Estimativa(
        capacidade_ah=round(capacidade, 1),
        sigma_ah=round(capacidade * sigma_rel, 1),
        delta_soc=round(abs(delta_soc), 1),
        sentido=sentido,
        ah_principais=round(liquido, 1),
        quando=fim.quando,
        origem=f"{inicio.origem} → {fim.origem}",
        detalhes={
            "soc_inicio": inicio.soc,
            "soc_fim": fim.soc,
            "sigma_inicio": inicio.sigma,
            "sigma_fim": fim.sigma,
            "ah_contrarios": round(contrario, 1),
        },
    )
    return est, "ok"


def incerteza_esperada(soc_final: float, sigma_soc_final: float) -> float:
    """Incerteza relativa (1σ) esperada de um teste 100 % → ``soc_final``."""
    delta = 100.0 - soc_final
    if delta <= 0:
        return 1.0
    return math.hypot(math.hypot(SIGMA_TOPO, sigma_soc_final) / delta, SIGMA_MEDICAO_REL)


def combinar(estimativas: list[Estimativa]) -> tuple[float, float] | None:
    """Média ponderada pelo inverso da variância → (capacidade, sigma).

    Descarta valores a mais de 3σ da mediana (medições corrompidas).
    """
    validas = [e for e in estimativas if e.capacidade_ah > 0 and e.sigma_ah > 0]
    if not validas:
        return None
    caps = sorted(e.capacidade_ah for e in validas)
    mediana = caps[len(caps) // 2] if len(caps) % 2 else (
        caps[len(caps) // 2 - 1] + caps[len(caps) // 2]
    ) / 2.0
    filtradas = [
        e for e in validas
        if abs(e.capacidade_ah - mediana) <= max(3.0 * e.sigma_ah, 0.15 * mediana)
    ] or validas
    pesos = [1.0 / (e.sigma_ah ** 2) for e in filtradas]
    soma = sum(pesos)
    media = sum(p * e.capacidade_ah for p, e in zip(pesos, filtradas)) / soma
    sigma = math.sqrt(1.0 / soma)
    # O erro de calibração do sensor de corrente é sistemático: não cai com N.
    sigma = max(sigma, media * SIGMA_MEDICAO_REL / 2.0)
    return round(media, 1), round(sigma, 1)
