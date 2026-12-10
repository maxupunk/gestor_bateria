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

from core import capacidade, limites, ocv, teste  # noqa: E402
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


if __name__ == "__main__":
    unittest.main()
