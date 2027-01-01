"""Constantes do Gestor de Bateria."""
from __future__ import annotations

from .core.limites import MODO_LONGEVIDADE

DOMAIN = "gestor_bateria"
SINAL_ATUALIZAR = f"{DOMAIN}_atualizar"
STORE_VERSAO = 1
STORE_CHAVE = DOMAIN
INTERVALO_CICLO_S = 30

# Entidades de origem (configuráveis nas opções da integração)
ENTIDADES_PADRAO: dict[str, str] = {
    "tensao": "sensor.anenji_6200w_battery_voltage",
    "corrente_carga": "sensor.anenji_6200w_battery_charge_current",
    "corrente_descarga": "sensor.anenji_6200w_battery_discharge_current",
    "ah_saida": "sensor.anenji_6200w_local_bateria_ah_descarregado",
    "ah_entrada": "sensor.anenji_6200w_local_bateria_ah_carregado",
    "soc": "sensor.anenji_6200w_battery_capacity",
    "sync": "sensor.anenji_6200w_local_vsoc_last_full_charge_sync",
    "capacidade_vsoc": "number.anenji_6200w_local_vsoc_battery_capacity_ah",
    "piso_vsoc": "number.anenji_6200w_local_vsoc_discharge_floor",
    "prioridade_saida": "select.anenji_6200w_output_priority",
    "fonte_carga": "select.anenji_6200w_charge_source_priority",
    "corrente_max": "select.anenji_6200w_max_ac_charging_current",
    "potencia_rede": "sensor.anenji_6200w_grid_in_power",
    "modo_operacao": "input_select.inversor_modo_operacao",
    "gestao_automatica": "input_boolean.inversor_gestao_automatica",
    "bloqueio_termico": "input_boolean.inversor_bloqueio_termico_critico",
    "teto_termico": "input_number.inversor_limite_termico_carga",
    "script_notificar": "script.notificar_casa",
    # carga distribuída / zero-export
    "excedente": "sensor.solar_excedente_disponivel_carga",  # W DC disponíveis para a bateria
    "medidor_rede_potencia": "sensor.garagem_geral_casa_medidor_power",  # |P| W no medidor da entrada (sem sinal)
    "medidor_rede_direcao": "sensor.geral_casa_fluxo_direcao",  # exporting/importing ou potência líquida assinada
    "producao_solar": "sensor.solar_producao_total",
    "previsao_hoje": "sensor.energy_production_today_2",  # Forecast.Solar, kWh
    "previsao_potencia": "sensor.power_production_now_2",  # Forecast.Solar, W (histórico calibra a previsão)
    "temperatura_inversor": "sensor.anenji_6200w_inverter_inv_temperature",
    "corrente_min_cfg": "input_number.inversor_corrente_minima_carga",
    "corrente_max_cfg": "input_number.inversor_corrente_maxima_carga",
}
MODO_OPERACAO_AUTOMATICO = "Automático (Solar)"

# Parâmetros do banco (configuráveis nas opções da integração)
CELULAS_PADRAO = 15
CAPACIDADE_NOMINAL_PADRAO = 600.0
TENSAO_NOMINAL_CELULA = 3.2
TENSAO_SEGURANCA_PADRAO = 46.8  # V sob carga: encerra a descarga de teste

# Ajustes expostos como entidades: chave → (padrão, mínimo, máximo, passo, unidade, nome, ícone)
AJUSTES_NUMERO: dict[str, tuple] = {
    "carga_max_manual": (80, 30, 100, 5, "%", "Carga máxima (manual)", "mdi:battery-arrow-up"),
    "descarga_min_manual": (20, 5, 90, 5, "%", "Descarga mínima (manual)", "mdi:battery-arrow-down"),
    "soc_min_seguro": (10, 5, 30, 1, "%", "Mínimo seguro", "mdi:battery-alert-variant-outline"),
    "piso_longevidade": (20, 10, 40, 1, "%", "Piso da longevidade", "mdi:battery-20"),
    "teto_longevidade": (80, 50, 100, 5, "%", "Teto da longevidade", "mdi:battery-80"),
    "margem_noite": (10, 0, 30, 1, "%", "Margem sobre a noite típica", "mdi:shield-half-full"),
    "intervalo_sincronizacao": (7, 1, 30, 1, "d", "Intervalo da sincronização 100%", "mdi:calendar-sync"),
    "intervalo_teste": (180, 30, 365, 1, "d", "Intervalo do teste de saúde", "mdi:calendar-check"),
    "teste_soc_alvo": (15, 5, 60, 1, "%", "Teste: descarregar até", "mdi:target"),
    "teste_corrente": (40, 5, 80, 5, "A", "Teste: corrente de carga", "mdi:current-dc"),
    "repouso_horas": (2.0, 0.5, 6.0, 0.5, "h", "Repouso para medir a OCV", "mdi:sleep"),
    "teste_hora_inicio": (10, 0, 23, 1, "h", "Teste periódico: hora de início da carga", "mdi:clock-start"),
    "teste_hora_descarga": (16, 0, 23, 1, "h", "Teste: descarga a partir de", "mdi:weather-sunset-down"),
    "teste_hora_fim_descarga": (9, 0, 23, 1, "h", "Teste: pausar a descarga às", "mdi:weather-sunset-up"),
    "carga_hora_meta": (15.5, 10, 18, 0.5, "h", "Carga: terminar até", "mdi:clock-end"),
    "carga_margem": (10, 0, 50, 5, "%", "Carga: margem sobre o que falta", "mdi:shield-plus-outline"),
    "carga_temp_suave": (50, 40, 58, 1, "°C", "Carga: temperatura do freio suave", "mdi:thermometer-chevron-down"),
    "reserva_soc": (35, 10, 80, 5, "%", "Reserva: manter pelo menos", "mdi:battery-lock"),
    "reserva_corrente": (5, 1, 30, 1, "A", "Reserva: corrente de carga pela rede", "mdi:current-ac"),
}
AJUSTES_CHAVE: dict[str, tuple] = {
    "gestao_limites": (True, "Aplicar limites de carga/descarga", "mdi:battery-sync"),
    "teste_periodico": (True, "Teste de saúde periódico", "mdi:calendar-refresh"),
    "aplicar_capacidade": (True, "Ajustar capacidade do vSoC automaticamente", "mdi:auto-fix"),
    "corrigir_soc_ocv": (True, "Corrigir o SoC pela OCV em repouso", "mdi:crosshairs-gps"),
    "controlar_carga": (True, "Controlar a corrente de carga AC", "mdi:battery-charging-wireless"),
    "carga_distribuida": (True, "Distribuir a carga ao longo do dia", "mdi:chart-bell-curve"),
    "reserva_rede": (False, "Carga de reserva pela rede", "mdi:battery-heart-variant"),
}
AJUSTE_MODO_PADRAO = MODO_LONGEVIDADE

TITULO = "Gestor de Bateria"

# Telas de opções: ajustes por assunto (todos são entidades do dispositivo)
GRUPOS_AJUSTES: dict[str, tuple[str, ...]] = {
    "teste": (
        "teste_periodico", "intervalo_teste", "teste_hora_inicio", "teste_hora_descarga",
        "teste_hora_fim_descarga", "teste_soc_alvo", "teste_corrente", "repouso_horas",
        "intervalo_sincronizacao", "aplicar_capacidade", "corrigir_soc_ocv",
    ),
    "limites": (
        "gestao_limites", "modo_limites", "carga_max_manual", "descarga_min_manual", "soc_min_seguro",
        "piso_longevidade", "teto_longevidade", "margem_noite",
    ),
    "carga": ("controlar_carga", "carga_distribuida", "carga_hora_meta", "carga_margem", "carga_temp_suave"),
    "reserva": ("reserva_rede", "reserva_soc", "reserva_corrente"),
}

# Tela de entidades: seções
GRUPOS_ENTIDADES: dict[str, tuple[str, ...]] = {
    "bateria": ("tensao", "corrente_carga", "corrente_descarga", "ah_saida", "ah_entrada", "soc"),
    "vsoc": ("sync", "capacidade_vsoc", "piso_vsoc"),
    "inversor": (
        "prioridade_saida", "fonte_carga", "corrente_max", "potencia_rede", "temperatura_inversor",
        "corrente_min_cfg", "corrente_max_cfg",
    ),
    "administracao": ("modo_operacao", "gestao_automatica", "bloqueio_termico", "teto_termico", "script_notificar"),
    "solar": (
        "excedente", "medidor_rede_potencia", "medidor_rede_direcao",
        "producao_solar", "previsao_hoje", "previsao_potencia",
    ),
}
