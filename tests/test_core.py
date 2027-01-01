"""Testes do núcleo puro. Rodar na raiz do repositório:

    python -m unittest discover -s tests -v
"""
from __future__ import annotations

import os
import sys
import unittest
from datetime import datetime, timedelta, timezone

sys.path.insert(
    0,
    os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "custom_components", "gestor_bateria"),
)

from core import capacidade, carga, limites, ocv, teste  # noqa: E402
from core.capacidade import FUNDO, TOPO, Ancora  # noqa: E402

T0 = datetime(2026, 12, 9, 3, 35, tzinfo=timezone(timedelta(hours=-3)))


class TestOCV(unittest.TestCase):
    def test_fundo_real_09_12(self):
        # 46,5 V em repouso por 3 h 40 min após o corte do inversor (15S).
        soc, sigma = ocv.soc_por_ocv(46.5, 15)
        self.assertAlmostEqual(soc, 4.1, delta=0.3)
        self.assertLessEqual(sigma, 2.0)

    def test_patamar_e_impreciso(self):
        _, sigma50 = ocv.soc_por_ocv(ocv.ocv_por_soc(50, 15), 15)
        _, sigma20 = ocv.soc_por_ocv(ocv.ocv_por_soc(20, 15), 15)
        _, sigma15 = ocv.soc_por_ocv(ocv.ocv_por_soc(15, 15), 15)
        self.assertGreater(sigma50, 1.5 * sigma20)
        self.assertGreater(sigma50, 3.5 * sigma15)
        self.assertGreater(sigma50, 6.0)

    def test_monotonica(self):
        anterior = -1.0
        for mv in range(2900, 3401, 5):
            soc, _ = ocv.soc_por_ocv(mv / 1000 * 15, 15)
            self.assertGreaterEqual(soc, anterior)
            anterior = soc

    def test_rejeita_ocv_fora_da_faixa_fisica(self):
        # Bug real de 30/12: leitura espúria de 8,8 V não pode virar SoC 0%.
        self.assertFalse(ocv.tensao_valida(8.8, 15))
        self.assertFalse(ocv.tensao_valida(0.0, 15))
        self.assertFalse(ocv.tensao_valida(60.0, 15))
        self.assertTrue(ocv.tensao_valida(46.5, 15))
        with self.assertRaises(ValueError):
            ocv.soc_por_ocv(8.8, 15)
        with self.assertRaises(ValueError):
            ocv.soc_por_ocv(60.0, 15)

    def test_ocv_abaixo_de_290v_por_celula_nao_tem_alta_confianca(self):
        # 42,0 V em 15S = 2,80 V/cél (dentro da faixa física, mas saturada abaixo da tabela).
        soc, sigma = ocv.soc_por_ocv(42.0, 15)
        self.assertEqual(soc, 0.0)
        self.assertGreaterEqual(sigma, ocv.SIGMA_FORA_TABELA)


class TestCapacidade(unittest.TestCase):
    def test_carga_entre_joelhos_09_12(self):
        soc_f, sig_f = ocv.soc_por_ocv(46.5, 15)
        fundo = Ancora(FUNDO, soc_f, sig_f, 0.0, 0.0, T0.isoformat(), "OCV 46,5 V")
        topo = Ancora(TOPO, 100.0, capacidade.SIGMA_TOPO, 0.0, 564.0,
                      (T0 + timedelta(hours=20)).isoformat(), "sync")
        est, motivo = capacidade.estimar(fundo, topo)
        self.assertEqual(motivo, "ok")
        self.assertEqual(est.sentido, "carga")
        self.assertAlmostEqual(est.capacidade_ah, 585, delta=5)
        self.assertLess(est.sigma_rel, 0.04)

    def test_descarga_ate_20(self):
        topo = Ancora(TOPO, 100.0, 2.0, 100.0, 50.0, T0.isoformat(), "sync")
        soc_f, sig_f = ocv.soc_por_ocv(ocv.ocv_por_soc(20, 15), 15)
        fundo = Ancora(FUNDO, soc_f, sig_f, 100.0 + 480.0, 50.0, T0.isoformat(), "ocv")
        est, _ = capacidade.estimar(topo, fundo)
        self.assertAlmostEqual(est.capacidade_ah, 600, delta=8)
        self.assertLess(est.sigma_rel, 0.07)

    def test_descarga_ate_50_e_fraca(self):
        topo = Ancora(TOPO, 100.0, 2.0, 0.0, 0.0, T0.isoformat(), "sync")
        soc_f, sig_f = ocv.soc_por_ocv(ocv.ocv_por_soc(50, 15), 15)
        fundo = Ancora(FUNDO, soc_f, sig_f, 300.0, 0.0, T0.isoformat(), "ocv")
        est, _ = capacidade.estimar(topo, fundo)
        self.assertAlmostEqual(est.capacidade_ah, 600, delta=10)
        self.assertGreater(est.sigma_rel, 0.12)

    def test_rejeita_refluxo(self):
        topo = Ancora(TOPO, 100.0, 2.0, 0.0, 0.0, T0.isoformat(), "sync")
        fundo = Ancora(FUNDO, 20.0, 2.0, 600.0, 200.0, T0.isoformat(), "ocv")
        est, motivo = capacidade.estimar(topo, fundo)
        self.assertIsNone(est)
        self.assertIn("contrário", motivo)

    def test_rejeita_delta_pequeno(self):
        a = Ancora(TOPO, 100.0, 2.0, 0.0, 0.0, T0.isoformat(), "")
        b = Ancora(FUNDO, 75.0, 8.0, 150.0, 0.0, T0.isoformat(), "")
        est, _ = capacidade.estimar(a, b)
        self.assertIsNone(est)

    def test_combinar_descarta_outlier(self):
        e = capacidade.Estimativa
        lista = [e(600, 15, 80, "d", 480, "x"), e(590, 15, 80, "d", 470, "x"),
                 e(605, 20, 80, "d", 480, "x"), e(900, 15, 80, "d", 700, "x")]
        cap, sigma = capacidade.combinar(lista)
        self.assertAlmostEqual(cap, 598, delta=6)
        self.assertGreater(sigma, 0)

    def test_combinar_descarta_outlier_com_sigma_pequeno(self):
        # Amostra corrompida 81 ± 3 Ah (sigma artificialmente baixo) não pode dominar 1/sigma².
        e = capacidade.Estimativa
        lista = [e(560, 20, 80, "d", 448, "x"), e(558, 18, 80, "d", 446, "x"),
                 e(81, 3, 100, "d", 81, "ocv_bug")]
        cap, _ = capacidade.combinar(lista)
        self.assertAlmostEqual(cap, 559, delta=5)

    def test_estimar_rejeita_capacidade_implausivel_frente_nominal(self):
        topo = Ancora(TOPO, 100.0, 2.0, 0.0, 0.0, T0.isoformat(), "sync")
        fundo = Ancora(FUNDO, 0.0, 1.5, 81.0, 0.0, T0.isoformat(), "ocv_bug")
        est, motivo = capacidade.estimar(topo, fundo, nominal_ah=600.0)
        self.assertIsNone(est)
        self.assertIn("plausível", motivo)
        self.assertFalse(capacidade.capacidade_plausivel(81.0, 600.0))
        self.assertFalse(capacidade.capacidade_plausivel(1200.0, 600.0))
        self.assertTrue(capacidade.capacidade_plausivel(558.2, 600.0))
        self.assertTrue(capacidade.capacidade_plausivel(720.0, 800.0))

    def test_arquivar_se_banco_mudou(self):
        dados = {
            "nominal_ah_referencia": 600.0,
            "estimativas": [{"capacidade_ah": 558.2, "sigma_ah": 15.0}],
            "ancora_topo": {"soc": 100.0},
            "ancora_fundo": {"soc": 15.0},
            "ultimo_resultado": {"capacidade_ah": 558.2},
        }
        # Variação <= 5% não arquiva
        arq, _, _ = capacidade.arquivar_se_banco_mudou(dados, 620.0, T0.isoformat())
        self.assertFalse(arq)
        self.assertEqual(len(dados["estimativas"]), 1)
        # Expansão 600 -> 800 Ah arquiva e limpa estimativas/âncoras
        arq, ref_ant, qtd = capacidade.arquivar_se_banco_mudou(dados, 800.0, T0.isoformat())
        self.assertTrue(arq)
        self.assertEqual(ref_ant, 600.0)
        self.assertEqual(qtd, 1)
        self.assertEqual(dados["estimativas"], [])
        self.assertNotIn("ancora_topo", dados)
        self.assertNotIn("ancora_fundo", dados)
        self.assertNotIn("ultimo_resultado", dados)
        self.assertEqual(dados["nominal_ah_referencia"], 800.0)
        self.assertEqual(len(dados["estimativas_arquivadas"]), 1)

    def test_incerteza_esperada(self):
        s20 = capacidade.incerteza_esperada(20, ocv.sigma_soc_em(20, 15))
        s50 = capacidade.incerteza_esperada(50, ocv.sigma_soc_em(50, 15))
        s15 = capacidade.incerteza_esperada(15, ocv.sigma_soc_em(15, 15))
        self.assertLess(s15, 0.045)
        self.assertLess(s20, 0.07)
        self.assertGreater(s50, 0.12)


class TestLimites(unittest.TestCase):
    def kw(self, **extra):
        base = dict(manual_carga_max=80, manual_descarga_min=20, soc_min_seguro=10,
                    piso_longevidade=20)
        base.update(extra)
        return base

    def test_capacidade_maxima(self):
        j = limites.calcular_janela(limites.MODO_CAPACIDADE_MAXIMA, **self.kw())
        self.assertEqual((j.carga_max, j.descarga_min), (100.0, 10.0))

    def test_longevidade_sem_historico(self):
        j = limites.calcular_janela(limites.MODO_LONGEVIDADE, **self.kw())
        self.assertEqual((j.carga_max, j.descarga_min), (80.0, 20.0))

    def test_longevidade_noite_leve(self):
        j = limites.calcular_janela(limites.MODO_LONGEVIDADE, **self.kw(necessidade_pct=22))
        self.assertEqual((j.carga_max, j.descarga_min), (55.0, 20.0))

    def test_longevidade_noite_pesada(self):
        j = limites.calcular_janela(limites.MODO_LONGEVIDADE, **self.kw(necessidade_pct=70))
        self.assertEqual(j.carga_max, 80.0)
        self.assertEqual(j.descarga_min, 15.0)

    def test_longevidade_com_reserva_sobe_teto_e_preserva_autonomia(self):
        # Antes: 20 + 35 + 10 = 65%, depois reserva subia piso para 35% -> 35–65% (só 30% útil).
        # Agora: piso_efetivo = 35% entra no cálculo do teto -> 35 + 35 + 10 = 80% (35–80%).
        j = limites.calcular_janela(
            limites.MODO_LONGEVIDADE, **self.kw(necessidade_pct=35, reserva_pct=35)
        )
        self.assertEqual((j.carga_max, j.descarga_min), (80.0, 35.0))
        self.assertIn("reserva de 35%", j.motivo)
        # Com demanda pesada e reserva ativa, o piso não desce abaixo da reserva.
        j2 = limites.calcular_janela(
            limites.MODO_LONGEVIDADE, **self.kw(necessidade_pct=60, reserva_pct=35)
        )
        self.assertEqual((j2.carga_max, j2.descarga_min), (80.0, 35.0))

    def test_sincronizacao_sobe_teto(self):
        j = limites.calcular_janela(limites.MODO_LONGEVIDADE, sincronizacao_pendente=True,
                                    **self.kw(necessidade_pct=22))
        self.assertEqual(j.carga_max, 100.0)

    def test_manual_saneia(self):
        j = limites.calcular_janela(limites.MODO_MANUAL, **self.kw(manual_carga_max=40,
                                                                    manual_descarga_min=35))
        self.assertGreaterEqual(j.carga_max - j.descarga_min, limites.FOLGA_MINIMA_JANELA)

    def test_histerese(self):
        self.assertFalse(limites.histerese_carga(80, 80, True))
        self.assertFalse(limites.histerese_carga(78, 80, False))
        self.assertTrue(limites.histerese_carga(77, 80, False))
        self.assertFalse(limites.histerese_descarga(20, 20, True))
        self.assertFalse(limites.histerese_descarga(23, 20, False))
        self.assertTrue(limites.histerese_descarga(25, 20, False))

    def test_percentil(self):
        self.assertAlmostEqual(limites.percentil([10, 20, 30, 40, 50], 80), 42.0)
        self.assertIsNone(limites.percentil([], 80))


class TestMaquinaTeste(unittest.TestCase):
    def entrada(self, agora, **kw):
        return teste.Entrada(agora=agora, soc_contado=kw.pop("soc", 60.0),
                             tensao=kw.pop("v", 50.0), corrente=kw.pop("i", 10.0), **kw)

    def test_fluxo_completo(self):
        est = teste.EstadoTeste()
        teste.iniciar(est, T0, 20, "manual")
        s = teste.passo(est, self.entrada(T0, teto_termico=30))
        self.assertEqual(s.comando.prioridade_saida, teste.UTILITY)
        self.assertEqual(s.comando.corrente_carga, 30)

        t = T0 + timedelta(hours=10)
        s = teste.passo(est, self.entrada(t, sincronizou=True, ancora_topo={"soc": 100}))
        self.assertEqual(est.fase, teste.DESCARREGANDO)
        self.assertEqual(s.comando.prioridade_saida, teste.SBU)

        t += timedelta(hours=12)
        s = teste.passo(est, self.entrada(t, soc=19.8))
        self.assertEqual(est.fase, teste.REPOUSO)
        self.assertEqual(s.comando.prioridade_saida, teste.UTILITY)
        self.assertEqual(s.comando.fonte_carga, teste.CARGA_SO_SOL)

        t += timedelta(hours=2)
        teste.passo(est, self.entrada(t, ocv_pronta=48.4))
        self.assertEqual(est.fase, teste.CONCLUIDO)
        self.assertEqual(est.ocv, 48.4)

    def test_bloqueio_termico_respeitado(self):
        est = teste.EstadoTeste()
        teste.iniciar(est, T0, 20, "manual")
        s = teste.passo(est, self.entrada(T0, bloqueio_termico=True))
        self.assertEqual(s.comando.fonte_carga, teste.CARGA_SO_SOL)

    def test_override_admin_pausa_e_retoma(self):
        est = teste.EstadoTeste()
        teste.iniciar(est, T0, 20, "manual")
        s = teste.passo(est, self.entrada(T0, override_admin="Forçar Rede"))
        self.assertIsNone(s.comando)
        self.assertTrue(est.pausado)
        s = teste.passo(est, self.entrada(T0 + timedelta(minutes=5)))
        self.assertFalse(est.pausado)
        self.assertIsNotNone(s.comando)

    def test_expira(self):
        est = teste.EstadoTeste()
        teste.iniciar(est, T0, 20, "manual")
        s = teste.passo(est, self.entrada(T0 + timedelta(days=4)))
        self.assertEqual(est.fase, teste.INATIVO)
        self.assertEqual(s.eventos[0][0], "expirou")

    def test_tensao_seguranca(self):
        est = teste.EstadoTeste()
        teste.iniciar(est, T0, 20, "manual")
        est.fase = teste.DESCARREGANDO
        teste.passo(est, self.entrada(T0, soc=40, tensao_baixa=True))
        self.assertEqual(est.fase, teste.REPOUSO)


class TestJanelaHorario(unittest.TestCase):
    def entrada(self, agora, janela, **kw):
        return teste.Entrada(agora=agora, soc_contado=kw.pop("soc", 60.0), tensao=50.0,
                             corrente=kw.pop("i", -10.0), janela_descarga=janela, **kw)

    def test_dentro_da_janela(self):
        self.assertTrue(teste.dentro_da_janela(17, 16, 9))
        self.assertTrue(teste.dentro_da_janela(3, 16, 9))
        self.assertFalse(teste.dentro_da_janela(12, 16, 9))
        self.assertFalse(teste.dentro_da_janela(9, 16, 9))
        self.assertTrue(teste.dentro_da_janela(10, 8, 12))

    def test_iniciado_a_noite_fica_agendado(self):
        est = teste.EstadoTeste()
        teste.iniciar(est, T0, 15, "manual", janela_descarga=True)
        self.assertEqual(est.fase, teste.AGENDADO)
        self.assertFalse(est.ativo)
        self.assertTrue(est.pendente)
        s = teste.passo(est, self.entrada(T0, True))
        self.assertIsNone(s.comando)
        s = teste.passo(est, self.entrada(T0 + timedelta(hours=6), False))
        self.assertEqual(est.fase, teste.CARREGANDO)
        self.assertEqual(s.comando.fonte_carga, teste.CARGA_SOL_E_REDE)

    def test_cheia_de_dia_aguarda_16h(self):
        est = teste.EstadoTeste()
        teste.iniciar(est, T0, 15, "manual")
        s = teste.passo(est, self.entrada(T0, False, sincronizou=True, ancora_topo={"soc": 100}))
        self.assertEqual(est.fase, teste.AGUARDANDO)
        self.assertEqual(s.comando.prioridade_saida, teste.UTILITY)
        self.assertEqual(s.comando.fonte_carga, teste.CARGA_SO_SOL)
        s = teste.passo(est, self.entrada(T0 + timedelta(hours=4), True))
        self.assertEqual(est.fase, teste.DESCARREGANDO)
        self.assertEqual(s.comando.prioridade_saida, teste.SBU)

    def test_descarga_pausa_de_dia_e_retoma(self):
        est = teste.EstadoTeste()
        teste.iniciar(est, T0, 15, "manual")
        est.fase = teste.DESCARREGANDO
        s = teste.passo(est, self.entrada(T0, False, soc=40))
        self.assertEqual(s.comando.prioridade_saida, teste.UTILITY)
        self.assertTrue(est.pausa_horario)
        self.assertEqual(s.eventos[0][0], "pausa_dia")
        s = teste.passo(est, self.entrada(T0 + timedelta(minutes=1), False, soc=40))
        self.assertEqual(s.eventos, [])
        s = teste.passo(est, self.entrada(T0 + timedelta(hours=7), True, soc=40))
        self.assertEqual(s.comando.prioridade_saida, teste.SBU)
        self.assertEqual(s.eventos[0][0], "retoma_descarga")

    def test_alvo_atingido_mesmo_fora_da_janela(self):
        est = teste.EstadoTeste()
        teste.iniciar(est, T0, 15, "manual")
        est.fase = teste.DESCARREGANDO
        teste.passo(est, self.entrada(T0, False, soc=14.9))
        self.assertEqual(est.fase, teste.REPOUSO)


class TestDetectorRepouso(unittest.TestCase):
    def test_repouso_e_ocv(self):
        d = teste.DetectorRepouso()
        t = T0
        for _ in range(130):
            d.atualizar(t, 0.0, 46.5)
            t += timedelta(minutes=1)
        self.assertGreater(d.horas(t), 2.0)
        self.assertEqual(d.ocv(t, 2.0), 46.5)

    def test_corrente_interrompe(self):
        d = teste.DetectorRepouso()
        d.atualizar(T0, 0.0, 48.0)
        d.atualizar(T0 + timedelta(hours=1), 12.0, 47.0)
        self.assertEqual(d.horas(T0 + timedelta(hours=2)), 0.0)

    def test_ignora_tensao_fora_da_faixa_fisica(self):
        v_min, v_max = ocv.faixa_tensao_valida(15)
        d = teste.DetectorRepouso(v_min=v_min, v_max=v_max)
        t = T0
        # Só leituras inválidas (8,8 V) jamais geram OCV ou iniciam repouso.
        for _ in range(130):
            d.atualizar(t, 0.0, 8.8)
            t += timedelta(minutes=1)
        self.assertEqual(d.horas(t), 0.0)
        self.assertIsNone(d.ocv(t, 2.0))
        # Leituras válidas com glitches pontuais de 8,8 V no meio mantêm a OCV correta.
        for i in range(130):
            v = 8.8 if i % 20 == 0 else 48.4
            d.atualizar(t, 0.0, v)
            t += timedelta(minutes=1)
        self.assertEqual(d.ocv(t, 2.0), 48.4)


# excedente típico medido (W médios por hora), dezembro/2026
PERFIL = {7: 800, 8: 1600, 9: 2350, 10: 2650, 11: 2700, 12: 2750, 13: 2550, 14: 1050, 15: 70, 16: 30}


class TestCargaDistribuida(unittest.TestCase):
    def entrada(self, hora, soc, **kw):
        base = dict(
            agora=T0.replace(hour=int(hora), minute=int(60 * (hora % 1))), soc=soc, alvo_soc=80.0,
            capacidade_ah=585.0, tensao=51.0, excedente_w=PERFIL.get(int(hora), 0), perfil=PERFIL,
            fator=1.0, hora_meta=16.0, corrente_min=5, corrente_max=40, teto_termico=40,
            temperatura=40.0, temp_suave=50.0, corrente_atual=40, fonte_atual=carga.FONTE_SOL_E_REDE,
            margem=0.10,
        )
        base.update(kw)
        return carga.EntradaCarga(**base)

    def test_nivel_agua(self):
        q = carga.SLOT_H
        nivel, ok = carga.nivel_agua([(10, q), (10, q), (50, q), (50, q)], 30 * q * 2 + 10 * q * 2, 40)
        self.assertTrue(ok)
        self.assertAlmostEqual(nivel, 30, delta=0.01)
        nivel, ok = carga.nivel_agua([(10, q), (10, q)], 100, 40)
        self.assertFalse(ok)
        self.assertEqual(nivel, 40)

    def test_pouca_necessidade_carrega_devagar(self):
        d = carga.decidir(carga.EstadoCarga(), self.entrada(9, 60))
        self.assertTrue(d.viavel)
        self.assertLess(d.plano_a, 30)
        self.assertEqual(d.corrente, carga.math.ceil(d.plano_a / 5) * 5)

    def test_muita_necessidade_usa_o_maximo(self):
        d = carga.decidir(carga.EstadoCarga(), self.entrada(8, 30))
        self.assertFalse(d.viavel)
        self.assertEqual(d.alvo_a, 30)  # limitado pelo excedente das 8h (1600 W ≈ 31 A)

    def test_reducao_imediata_aumento_espera(self):
        est = carga.EstadoCarga()
        d = carga.decidir(est, self.entrada(9, 60, corrente_atual=40))
        self.assertIsNotNone(d.corrente)
        baixo = d.corrente
        d = carga.decidir(est, self.entrada(9.25, 30, corrente_atual=baixo))
        self.assertIsNone(d.corrente)  # aumento antes de 20 min
        d = carga.decidir(est, self.entrada(9.75, 30, corrente_atual=baixo))
        self.assertGreater(d.corrente, baixo)

    def test_nuvem_reduz_ao_excedente(self):
        d = carga.decidir(carga.EstadoCarga(), self.entrada(11, 30, excedente_w=900))
        self.assertEqual(d.corrente, 15)  # 900 W / 51 V = 17,6 A (+2 de tolerância) → 15

    def test_sem_excedente_pausa_e_retoma_com_atraso(self):
        est = carga.EstadoCarga()
        d = carga.decidir(est, self.entrada(11, 30, excedente_w=50))
        self.assertEqual(d.fonte, carga.FONTE_SO_SOL)
        d = carga.decidir(est, self.entrada(11.05, 30, excedente_w=2700, fonte_atual=carga.FONTE_SO_SOL))
        self.assertIsNone(d.fonte)
        d = carga.decidir(est, self.entrada(11.25, 30, excedente_w=2700, fonte_atual=carga.FONTE_SO_SOL))
        self.assertEqual(d.fonte, carga.FONTE_SOL_E_REDE)

    def test_limite_atingido(self):
        d = carga.decidir(carga.EstadoCarga(), self.entrada(12, 80))
        self.assertEqual(d.fonte, carga.FONTE_SO_SOL)
        self.assertEqual(d.alvo_a, 0)

    def test_freio_termico_suave(self):
        est = carga.EstadoCarga()
        d = carga.decidir(est, self.entrada(13, 30, temperatura=51.0, corrente_atual=40))
        self.assertEqual(d.corrente, 35)
        d = carga.decidir(est, self.entrada(13.1, 30, temperatura=51.0, corrente_atual=35))
        self.assertIsNone(d.corrente)  # espera 10 min entre degraus
        d = carga.decidir(est, self.entrada(13.5, 30, temperatura=48.5, corrente_atual=35))
        self.assertIsNone(d.corrente)  # não sobe até esfriar 3 °C
        d = carga.decidir(est, self.entrada(13.9, 30, temperatura=46.0, corrente_atual=35))
        self.assertEqual(d.corrente, 40)

    def test_teste_de_saude_usa_ritmo_uniforme_com_rede(self):
        d = carga.decidir(carga.EstadoCarga(), self.entrada(12, 85, alvo_soc=100, hora_meta=15.5,
                                                            excedente_w=0, usar_rede=True))
        # 15% de 585 Ah = 87,8 Ah + reserva de 5% (29,3 Ah) = 117 Ah em 3,5 h = 33,4 A → 35 A
        self.assertEqual(d.alvo_a, 35)

    def test_seguir_excedente_sem_distribuir(self):
        d = carga.decidir(carga.EstadoCarga(), self.entrada(10, 60, distribuir=False, corrente_atual=20))
        self.assertEqual(d.alvo_a, 40)

    def test_sem_vies_de_importacao_tolerancia_zero(self):
        # Acima do piso mínimo: 700 W / 51 V = 13,7 A -> 10 A (nunca sobe para 15 A importando).
        # 480 W / 51 V = 9,4 A -> 5 A (nunca sobe para 10 A importando).
        self.assertEqual(carga.TOLERANCIA_EXCEDENTE_A, 0.0)
        d = carga.decidir(carga.EstadoCarga(), self.entrada(11, 30, excedente_w=700, distribuir=False))
        self.assertEqual(d.alvo_a, 10)
        d2 = carga.decidir(carga.EstadoCarga(), self.entrada(11, 30, excedente_w=480, distribuir=False))
        self.assertEqual(d2.alvo_a, 5)

    def test_histerese_piso_minimo_5a(self):
        # Saindo de OnlySolar: precisa >= 70% de 5 A (3,5 A ≈ 178,5 W em 51 V) para iniciar 5 A.
        d_nao_liga = carga.decidir(
            carga.EstadoCarga(),
            self.entrada(11, 30, excedente_w=150, distribuir=False, fonte_atual=carga.FONTE_SO_SOL),
        )
        self.assertEqual(d_nao_liga.alvo_a, 0)
        self.assertIsNone(d_nao_liga.fonte)

        d_liga = carga.decidir(
            carga.EstadoCarga(),
            self.entrada(11, 30, excedente_w=185, distribuir=False, fonte_atual=carga.FONTE_SO_SOL),
        )
        self.assertEqual(d_liga.alvo_a, 5)
        self.assertEqual(d_liga.fonte, carga.FONTE_SOL_E_REDE)

        # Já carregando em SolarAndUtility: mantém 5 A até >= 40% (2,0 A ≈ 102 W em 51 V).
        d_mantem = carga.decidir(
            carga.EstadoCarga(),
            self.entrada(11, 30, excedente_w=120, distribuir=False, corrente_atual=5,
                         fonte_atual=carga.FONTE_SOL_E_REDE),
        )
        self.assertEqual(d_mantem.alvo_a, 5)
        self.assertIsNone(d_mantem.fonte)

        # Abaixo de 40% (< 2,0 A ≈ 102 W): corta para OnlySolar.
        d_corta_sol = carga.decidir(
            carga.EstadoCarga(),
            self.entrada(11, 30, excedente_w=90, distribuir=False, corrente_atual=5,
                         fonte_atual=carga.FONTE_SOL_E_REDE),
        )
        self.assertEqual(d_corta_sol.alvo_a, 0)
        self.assertEqual(d_corta_sol.fonte, carga.FONTE_SO_SOL)

        # No piso 5 A com importação crítica confirmada (> 250 W): corta mesmo se excedente_w >= 2 A.
        d_corta_imp = carga.decidir(
            carga.EstadoCarga(),
            self.entrada(11, 30, excedente_w=130, distribuir=False, corrente_atual=5,
                         fonte_atual=carga.FONTE_SOL_E_REDE, importacao_critica=True),
        )
        self.assertEqual(d_corta_imp.alvo_a, 0)
        self.assertEqual(d_corta_imp.fonte, carga.FONTE_SO_SOL)

        # Acima do piso (15 A) com importação crítica e excedente de 130 W (~2,5 A): desce para 5 A antes de desligar.
        d_desce = carga.decidir(
            carga.EstadoCarga(),
            self.entrada(11, 30, excedente_w=130, distribuir=False, corrente_atual=15,
                         fonte_atual=carga.FONTE_SOL_E_REDE, importacao_critica=True),
        )
        self.assertEqual(d_desce.alvo_a, 5)
        self.assertEqual(d_desce.corrente, 5)
        self.assertIsNone(d_desce.fonte)

    def test_medidor_limiar_importacao_piso_vs_degraus_altos(self):
        # No piso 5 A (~281 W AC), importando 150 W (<= 250 W): NÃO é importação crítica e mantém ~116 W DC (> 2 A).
        exc_piso, fluxo_piso = carga.excedente_pelo_medidor(
            medidor_w=150.0,
            anenji_grid_in_w=600.0,
            direcao="importing",
            corrente_carga_real_a=5.0,
            tensao_v=50.0,
            corrente_min_a=5.0,
        )
        self.assertEqual(fluxo_piso, "importando")
        self.assertGreater(exc_piso, 100.0)

        # No piso 5 A, importando 280 W (> 250 W): é importação crítica e zera excedente.
        exc_crit, fluxo_crit = carga.excedente_pelo_medidor(
            medidor_w=280.0,
            anenji_grid_in_w=600.0,
            direcao="importing",
            corrente_carga_real_a=5.0,
            tensao_v=50.0,
            corrente_min_a=5.0,
        )
        self.assertEqual(fluxo_crit, "importando_critico")
        self.assertAlmostEqual(exc_crit, 0.8, delta=1.5)

        # Em 15 A (acima do piso), importando 180 W (> 150 W): já é importação crítica para descer degrau rápido.
        _, fluxo_alto = carga.excedente_pelo_medidor(
            medidor_w=180.0,
            anenji_grid_in_w=1200.0,
            direcao="importing",
            corrente_carga_real_a=15.0,
            tensao_v=50.0,
            corrente_min_a=5.0,
        )
        self.assertEqual(fluxo_alto, "importando_critico")

        # Em 10 A exportando 50 W: não derruba para 5 A (excedente real continua >= 10 A).
        exc_10a, fluxo_10a = carga.excedente_pelo_medidor(
            medidor_w=50.0,
            anenji_grid_in_w=900.0,
            direcao="exporting",
            corrente_carga_real_a=10.0,
            tensao_v=51.0,
            corrente_min_a=5.0,
        )
        self.assertEqual(fluxo_10a, "exportando")
        self.assertGreaterEqual(exc_10a / 51.0, 10.0)

    def test_medidor_invariante_exportacao_ignora_direcao_errada(self):
        # |P_medidor| = 2170 W > P_anenji_grid_in (1400 W) + 100 W -> exportação fisicamente garantida
        # mesmo que o sensor de direção diga 'importing' por lag do solarman.
        exc, fluxo = carga.excedente_pelo_medidor(
            medidor_w=2170.0,
            anenji_grid_in_w=1400.0,
            direcao="importing",
            corrente_carga_real_a=15.0,
            tensao_v=51.0,
        )
        self.assertEqual(fluxo, "exportando_invariante")
        # P_bat_dc = 765 W -> P_bat_ac = 859,6 W; exc_ac = 859,6 + 2170 - 100 = 2929,6 W -> dc ~ 2607 W
        self.assertGreater(exc, 2500.0)

    def test_medidor_nuvem_1457_importacao_critica_zera_excedente(self):
        # Caso real 01/01 14:57: carregando 14 A (~697 W DC), medidor importando 1335 W.
        exc, fluxo = carga.excedente_pelo_medidor(
            medidor_w=1335.0,
            anenji_grid_in_w=1600.0,
            direcao="importing",
            corrente_carga_real_a=14.0,
            tensao_v=49.8,
        )
        self.assertEqual(fluxo, "importando_critico")
        self.assertEqual(exc, 0.0)

    def test_combinar_excedentes_corte_rapido_importacao_e_fallback(self):
        # Sem medidor -> fallback 100% compatível com solar
        solar = [(T0 - timedelta(seconds=60), 1500.0), (T0, 1500.0)]
        self.assertEqual(carga.combinar_excedentes(solar, [], T0), 1500.0)

        # 2 amostras consecutivas de importação crítica na janela rápida cortam imediatamente para 0 W
        # mesmo com solarman atrasado marcando 1500 W e amostras anteriores de exportação.
        med = [
            (T0 - timedelta(seconds=120), 1400.0, "exportando"),
            (T0 - timedelta(seconds=30), 0.0, "importando_critico"),
            (T0, 0.0, "importando_critico"),
        ]
        self.assertEqual(carga.combinar_excedentes(solar, med, T0), 0.0)

        # Exportação provada pela invariante física supera solarman atrasado.
        med_inv = [
            (T0 - timedelta(seconds=30), 2500.0, "exportando_invariante"),
            (T0, 2500.0, "exportando_invariante"),
        ]
        self.assertEqual(carga.combinar_excedentes(solar, med_inv, T0), 2500.0)

        # Zona não-invariante ('exportando'): nunca acelera acima do solarman por falso flip.
        med_amb = [
            (T0 - timedelta(seconds=30), 2500.0, "exportando"),
            (T0, 2500.0, "exportando"),
        ]
        self.assertEqual(carga.combinar_excedentes(solar, med_amb, T0), 1500.0)

    def test_slots_alinhados_ao_quarto_de_hora(self):
        slots = carga.slots_excedente({11: 1020, 12: 2040}, 11.9, 12.5, 1.0, None, 51.0)
        self.assertAlmostEqual(slots[0][1], 0.1, places=6)
        self.assertAlmostEqual(slots[0][0], 20.0)
        self.assertAlmostEqual(slots[1][0], 40.0)
        self.assertAlmostEqual(sum(d for _, d in slots), 0.6, places=6)

    def test_perfil_e_fator(self):
        perfil = carga.perfil_mediano([(10, 2000), (10, 3000), (10, 2500), (11, 100)])
        self.assertEqual(perfil, {10: 2500})
        self.assertEqual(carga.fator_previsao(15, 30), 0.5)
        self.assertEqual(carga.fator_previsao(None, 30), 1.0)
        self.assertEqual(carga.fator_previsao(100, 30), 1.5)
        # previsão em escala maior que a medição: 48 kWh previstos ~ 32 reais
        self.assertAlmostEqual(carga.fator_previsao(48, 32, 32 / 48), 1.0)

    def test_calibracao_previsao(self):
        self.assertIsNone(carga.calibracao_previsao([(30, 45), (31, 46)]))
        self.assertAlmostEqual(carga.calibracao_previsao([(30, 45), (32, 48), (10, 15), (5, 0.5)]), 0.667, places=3)
        self.assertEqual(carga.calibracao_previsao([(1, 10)] * 3), 0.3)



class TestReserva(unittest.TestCase):
    """Reserva para falta de energia: piso sobe e, abaixo dela, carga lenta pela rede."""

    def entrada(self, hora, soc, **kw):
        base = dict(
            agora=T0.replace(hour=int(hora), minute=int(60 * (hora % 1))), soc=soc, alvo_soc=80.0,
            capacidade_ah=585.0, tensao=48.4, excedente_w=0.0, perfil=PERFIL, fator=1.0, hora_meta=15.5,
            corrente_min=5, corrente_max=40, teto_termico=40, temperatura=35.0, temp_suave=50.0,
            corrente_atual=5, fonte_atual=carga.FONTE_SO_SOL, margem=0.10,
        )
        base.update(kw)
        return carga.EntradaCarga(**base)

    def test_janela_sobe_o_piso(self):
        j = limites.aplicar_reserva(limites.Janela(80.0, 20.0, "longevidade"), 35.0)
        self.assertEqual((j.carga_max, j.descarga_min), (80.0, 35.0))
        self.assertIn("reserva de 35%", j.motivo)

    def test_janela_mantem_folga_minima(self):
        j = limites.aplicar_reserva(limites.Janela(80.0, 20.0, "manual"), 75.0)
        self.assertEqual(j.descarga_min, 75.0)
        self.assertEqual(j.carga_max, 90.0)

    def test_janela_sem_reserva_ou_abaixo_do_piso_nao_muda(self):
        base = limites.Janela(80.0, 20.0, "x")
        self.assertIs(limites.aplicar_reserva(base, None), base)
        self.assertIs(limites.aplicar_reserva(base, 15.0), base)

    def test_histerese(self):
        self.assertTrue(limites.histerese_reserva(20.0, 35.0, False))
        self.assertTrue(limites.histerese_reserva(34.9, 35.0, True))
        self.assertFalse(limites.histerese_reserva(35.0, 35.0, True))
        self.assertFalse(limites.histerese_reserva(34.0, 35.0, False))  # dentro da banda: não religa
        self.assertTrue(limites.histerese_reserva(33.0, 35.0, False))

    def test_noite_sem_sol_carrega_pela_rede_na_corrente_lenta(self):
        est = carga.EstadoCarga()
        d = carga.decidir(est, self.entrada(21, 20.0, corrente_reserva=5))
        self.assertEqual(d.alvo_a, 5)
        self.assertEqual(d.fonte, carga.FONTE_SOL_E_REDE)
        self.assertIsNone(d.corrente)  # já estava em 5 A: só uma gravação (a fonte)
        self.assertEqual(est.gravacoes, 1)
        self.assertIn("reserva", d.motivo)
        self.assertTrue(d.pela_reserva)

    def test_sem_reserva_a_noite_nao_puxa_da_rede(self):
        d = carga.decidir(carga.EstadoCarga(), self.entrada(21, 20.0))
        self.assertEqual(d.alvo_a, 0)
        self.assertIsNone(d.fonte)  # já está em só solar

    def test_corrente_abaixo_do_minimo_do_sol_e_respeitada(self):
        d = carga.decidir(carga.EstadoCarga(), self.entrada(21, 20.0, corrente_reserva=3, corrente_atual=10))
        self.assertEqual((d.alvo_a, d.corrente), (3, 3))

    def test_sol_maior_que_a_reserva_prevalece(self):
        d = carga.decidir(carga.EstadoCarga(), self.entrada(
            10, 20.0, corrente_reserva=5, excedente_w=PERFIL[10], corrente_atual=40,
            fonte_atual=carga.FONTE_SOL_E_REDE))
        self.assertGreater(d.alvo_a, 5)
        self.assertFalse(d.pela_reserva)

    def test_teto_termico_limita_a_reserva(self):
        d = carga.decidir(carga.EstadoCarga(), self.entrada(21, 20.0, corrente_reserva=10, teto_termico=5))
        self.assertEqual(d.alvo_a, 5)

    def test_nao_espera_freio_de_nuvem_para_retomar(self):
        est = carga.EstadoCarga(ultima_mudanca=T0.replace(hour=20, minute=58).isoformat())
        d = carga.decidir(est, self.entrada(21, 20.0, corrente_reserva=5))
        self.assertEqual(d.fonte, carga.FONTE_SOL_E_REDE)

    def test_ao_atingir_a_reserva_volta_a_so_solar(self):
        d = carga.decidir(carga.EstadoCarga(), self.entrada(21, 35.0, fonte_atual=carga.FONTE_SOL_E_REDE))
        self.assertEqual(d.alvo_a, 0)
        self.assertEqual(d.fonte, carga.FONTE_SO_SOL)


if __name__ == "__main__":
    unittest.main()
