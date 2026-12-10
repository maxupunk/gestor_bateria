# Gestor de Bateria

Integração local (`gestor_bateria:` no `configuration.yaml`) que:

1. **Mede a capacidade real** do banco (Ah) entre duas âncoras de SoC conhecidas.
2. **Roda o teste de saúde** periódico com as outras regras suspensas.
3. **Define a janela de operação**, até onde carregar e até onde descarregar, em três modos: Manual, Longevidade e Capacidade máxima.

## Método de medição
O cálculo é: capacidade = Ah líquidos entre as âncoras ÷ diferença de SoC entre elas.

| Âncora | Evento físico | Incerteza |
|---|---|---|
| Topo | sincronização 100% do vSoC (tensão de absorção e corrente de cauda) | ±2% |
| Fundo | tensão de circuito aberto (OCV) após repouso (padrão 2 h, corrente ≈ 0) com SoC ≤ 35% | ±1,5 a 4% |

O LFP tem curva plana entre 30% e 80%: ≈ 1 mV por % por célula. A resolução do inversor é 0,1 V no banco, cerca de 6,7 mV por célula. Por isso:

| Descarregar até | Precisão da capacidade (1σ) |
|---|---|
| 10% | ±3,6% |
| **15% (padrão)** | **±4,0%** |
| 20% | ±6,3% |
| 30% | ±9,0% |
| 50% ("descarregar até a metade e dobrar") | ±17,9% |

Medições automáticas, sem teste:
- Na noite que termina no piso e a bateria fica parada, a descarga topo → fundo gera uma estimativa.
- Na carga fundo → topo, a carga até 100% gera outra.

As estimativas são combinadas pela média ponderada pelo inverso da variância. Valores a mais de 3σ da mediana são descartados.

## Teste de saúde
O teste carrega com o sol do dia e só descarrega à tarde e à noite, para não perder geração nem ter de injetar o excedente na rede. A janela de descarga é configurável e vai, por padrão, das 16h às 9h.

O teste segue estas fases:
0. **Agendado**: se for iniciado dentro da janela de descarga (à noite), espera o dia seguinte para carregar.
1. **Carga até 100%**: casa na rede, carga do sol e da rede na corrente de teste, limitada pelo teto térmico.
2. **Cheia, aguardando o horário**: se a bateria chegar a 100% antes das 16h, a casa fica na rede e a carga só pelo sol, mantendo a bateria cheia até a janela abrir.
3. **Descarga até o alvo** (padrão 15%): casa na bateria em SBU, sem carga AC. Se a janela fechar antes do alvo, a descarga pausa com a casa na rede, só sol carregando, e retoma às 16h. Os Ah contados continuam valendo, porque o cálculo é líquido entre as âncoras.
4. **Repouso**: casa na rede, bateria parada pelo tempo de repouso, depois mede a OCV.
5. **Concluído**: grava o resultado, ajusta a capacidade do vSoC e corrige o SoC pela OCV.

Durante o teste, `binary_sensor.gestor_bateria_teste_em_andamento` fica `on`. As automações do inversor (prioridade, carga dinâmica, economia do ar) não atuam.

O comando manual do administrador pausa o teste. Ele é detectado de três formas:
- `input_select.inversor_modo_operacao` diferente de Automático;
- gestão automática desligada;
- alteração manual de um dos selects do inversor.

Para retomar, volte ao modo Automático ou use o botão **Retomar teste**. A proteção térmica continua valendo durante o teste.

## Frequências recomendadas
| O quê | Padrão | Por quê |
|---|---|---|
| Sincronização a 100% | 7 dias; 3,5 dias se o vSoC desviar mais de 5% | recalibra o vSoC e equaliza as células (BMS) |
| Estimativa de capacidade | toda noite que termina no piso e repousa | gratuita, acompanha a tendência |
| Teste de saúde completo | 180 dias; a carga começa às 10h e a descarga às 16h | referência mais precisa; LFP perde ~2–3% por ano |

## Modos da janela
| Modo | Carga máxima | Descarga mínima |
|---|---|---|
| Longevidade | piso + noite típica (P80 de 21 noites) + margem, entre 50 e 80%; sem histórico usa 80% | piso (padrão 20%) |
| Capacidade máxima | 100% | mínimo seguro (padrão 10%) |
| Manual | número "Carga máxima (manual)" | número "Descarga mínima (manual)" |

Na Longevidade, a noite típica é o percentil 80 da descarga meio-dia a meio-dia das últimas 21 noites, sem contar as noites de teste. O ponto de partida é: em LFP, ciclar no meio da faixa (≈ 20–80%) e passar menos tempo em SoC alto (envelhecimento calendárico) reduz o desgaste.

A histerese é de 3 pontos na carga e 5 pontos na descarga. As automações consultam:
- `binary_sensor.gestor_bateria_carga_permitida`
- `binary_sensor.gestor_bateria_descarga_permitida`

## Requisitos
- Inversor integrado ao Home Assistant com selects de prioridade de saída (`Utility`/`SBU`), fonte de carga e corrente máxima de carga AC. O desenvolvimento foi feito com um Anenji 6200 W pela integração [dess_monitor_local](https://github.com/maxupunk/home-assistant-dess-monitor).
- Sensores de tensão e corrente da bateria e contadores acumulados de Ah carregados e descarregados.
- Para o vSoC (sincronização, capacidade e piso), as entidades do `dess_monitor_local`. Sem elas, o gestor mede e controla a janela, mas não ajusta o vSoC.

## Instalação
**HACS:** em *Repositórios personalizados*, adicione este repositório como *Integração* e instale **Gestor de Bateria**.

**Manual:** copie `custom_components/gestor_bateria` para `<config>/custom_components/`.

Depois, configure no `configuration.yaml` e reinicie o Home Assistant:

```yaml
gestor_bateria:
  celulas_serie: 15            # células LFP em série
  capacidade_nominal_ah: 600   # capacidade de placa do banco
  tensao_seguranca: 46.8       # V sob carga que encerra a descarga de teste
  modo_operacao_automatico: "Automático (Solar)"  # opção do input_select que significa "sem comando manual"
  entidades:                   # sobrescreva só o que for diferente do padrão
    tensao: sensor.meu_inversor_battery_voltage
    prioridade_saida: select.meu_inversor_output_priority
```

As chaves de `entidades` são: `tensao`, `corrente_carga`, `corrente_descarga`, `ah_saida`, `ah_entrada`, `soc`, `sync`, `capacidade_vsoc`, `piso_vsoc`, `prioridade_saida`, `fonte_carga`, `corrente_max`, `potencia_rede`, `modo_operacao`, `gestao_automatica`, `bloqueio_termico`, `teto_termico`, `script_notificar`. Os valores padrão estão em [`const.py`](custom_components/gestor_bateria/const.py).

Os ajustes (alvo do teste, horários, intervalos, limites manuais, modo da janela) ficam como entidades `number`, `select` e `switch` do dispositivo **Gestor de Bateria** e são restaurados ao reiniciar.

## Desenvolvimento
A lógica fica em `core/`, sem dependência do Home Assistant, e é testada isoladamente:

```
python -m unittest discover -s tests -v
```

## Licença
MIT
