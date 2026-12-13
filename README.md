# Gestor de Bateria

Integração local, configurada pela interface do Home Assistant, que:

1. **Mede a capacidade real** do banco (Ah) entre duas âncoras de SoC conhecidas.
2. **Roda o teste de saúde** periódico com as outras regras suspensas.
3. **Define a janela de operação**, até onde carregar e até onde descarregar, em três modos: Manual, Longevidade e Capacidade máxima.
4. **Distribui a carga ao longo do dia**, com a menor corrente que ainda enche a bateria até a hora meta, e freia antes de o inversor esquentar.
5. **Guarda uma reserva para falta de energia** (opcional): abaixo dela, carrega devagar pela rede.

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

## Carga distribuída
Carregar sempre na corrente máxima enche a bateria no fim da manhã. O inversor esquenta no começo da tarde e corta a corrente sozinho, e à tarde a bateria já está cheia enquanto ainda sobra sol. O gestor controla a corrente de carga AC assim:

1. **Quanto falta:** Ah até o limite de carga do dia, mais a margem (padrão 10%, no mínimo 5% da capacidade).
2. **Quanto sol ainda vem:** mediana do excedente de cada hora nos últimos 14 dias, escalada pela previsão solar de hoje (Forecast.Solar) e corrigida pela medição atual na primeira hora. A previsão é calibrada pela razão produção real ÷ previsão dos últimos 14 dias (`previsao_potencia`), porque ela costuma ter outra escala que a medição.
3. **Nível de água:** a menor corrente constante *L* tal que a soma de min(*L*, excedente previsto) até a hora meta (padrão 15h30) cubra o que falta. Nas horas de pouco sol o limite é o excedente; nas de muito sol, *L*.
4. **Corrente aplicada:** min(*L*, menor média do excedente entre a dos últimos 10 min e a dos últimos 3 min, + 2 A, corrente máxima, teto térmico), em degraus de 5 A. Fora do teste nunca carrega pela rede: sem excedente, a carga AC é pausada.
5. **Freio térmico suave:** a partir de 50 °C a corrente desce 5 A a cada 10 min e só volta a subir depois de esfriar 3 °C. A proteção térmica dura (automação própria) continua independente.
6. **EEPROM:** só grava quando o valor muda. Reduções por falta de sol ou por calor são imediatas, para não importar da rede. Reduções só porque sobra tempo esperam 1 h, aumentos esperam 20 min, e há histerese de 1,5 A no ritmo. O sensor `sensor.gestor_bateria_carga_gravacoes` conta as gravações do dia.

Simulação com o excedente medido em dezembro, meta de 80% às 15h30:

| Bateria de manhã | Antes (segue o excedente) | Distribuída |
|---|---|---|
| 60% | 40 A, cheia às 10h47 | 20 A, cheia às 13h05, 43% menos calor (I²·t) |
| 45% | 40 A, cheia às 12h59 | 35 A, cheia às 13h39, 12% menos calor |
| 30% | 40 A, não chega (75%) | igual: o sol do dia não basta |

### Custo com a distribuidora
A carga nunca passa do excedente medido, então distribuir não compra energia da rede. A dúvida é se adiar a carga da manhã faz exportar energia que depois falta à noite (energia injetada e recomprada paga o Fio B). Backtest com o histórico real (344 dias com médias horárias e 9 dias com médias de 5 min, partindo de 30, 45, 60 e 70% para metas de 80 e 100%):

| | Segue o excedente | Distribuída |
|---|---|---|
| Energia que faltou na bateria no fim do dia | 2,60 kWh/dia | 2,60 kWh/dia |
| Exportação | 4,50 kWh/dia | 4,49 kWh/dia |
| Dias-cenário com perda maior que 0,1 kWh | — | 0 de 72 |
| Calor total (I²·t) | 100% | 97% (70% partindo de 60% para 80%) |
| Pico médio | 37 A | 32 A |

O que a distribuição adia de manhã ela absorve à tarde, e o ritmo é recalculado a cada ciclo: se o sol não vier, a corrente sobe sozinha. O que pesou no custo foi a reação às nuvens: com a média de 10 min a carga importava 0,37 kWh/dia da rede; olhando também a média de 3 min para reduzir, 0,11 kWh/dia (a automação antiga, que amostrava a cada 10 min, importava 0,16).

No teste de saúde, a fase de carga usa ritmo uniforme até meia hora antes do horário da descarga, com sol e rede, limitado à corrente do teste.

O controle de carga só atua com a saída em Utility, com o modo do inversor em Automático, a gestão automática ligada e sem bloqueio térmico. A chave "Controlar a corrente de carga AC" desliga tudo isso; "Distribuir a carga ao longo do dia" desligada faz o gestor apenas seguir o excedente.

## Reserva para falta de energia
Opcional, desligada por padrão. Com a chave **Carga de reserva pela rede** ligada:

- **O piso da janela sobe até a reserva** (padrão 35%). A casa não gasta essa energia à noite, e a permissão de descarga só volta 5% acima dela.
- **Abaixo da reserva, a carga pode vir da rede**, na corrente configurada (padrão 5 A, cerca de 250 W). Se o sol der mais, vale o sol.
- **Ao atingir a reserva**, a carga pela rede para, o gestor volta ao plano solar e manda um aviso. Ela só volta a puxar da rede 2% abaixo da reserva, para não ligar e desligar perto do limite.
- **Gravações no inversor:** só a fonte de carga e, se for diferente, a corrente. Não espera a pausa anti-nuvem para retomar.
- **No teste de saúde, a reserva é suspensa.**

A chave usa o controle de carga: com "Controlar a corrente de carga AC" desligada, a reserva não atua.

O sensor `binary_sensor.gestor_bateria_carregando_reserva` fica ligado enquanto a reserva está puxando da rede. Exponha `switch.gestor_bateria_reserva_rede` ao Assist para pedir por voz ("liga a carga de reserva").

## Requisitos
- Inversor integrado ao Home Assistant com selects de prioridade de saída (`Utility`/`SBU`), fonte de carga e corrente máxima de carga AC. O desenvolvimento foi feito com um Anenji 6200 W pela integração [dess_monitor_local](https://github.com/maxupunk/home-assistant-dess-monitor).
- Sensores de tensão e corrente da bateria e contadores acumulados de Ah carregados e descarregados.
- Para o vSoC (sincronização, capacidade e piso), as entidades do `dess_monitor_local`. Sem elas, o gestor mede e controla a janela, mas não ajusta o vSoC.

## Instalação
**HACS / Marketplace:** adicione este repositório como *Integração* em *Repositórios personalizados* e instale **Gestor de Bateria**.

**Manual:** copie `custom_components/gestor_bateria` para `<config>/custom_components/`.

Reinicie o Home Assistant e adicione a integração em **Configurações → Dispositivos e serviços → Adicionar integração → Gestor de Bateria**:

1. **Banco de baterias:** células LFP em série, capacidade nominal, tensão de segurança sob carga (encerra a descarga de teste) e a opção do seletor de modo do inversor que significa "automático" (qualquer outra é tratada como comando manual do administrador).
2. **Entidades de origem**, em seções (bateria, vSoC, inversor, administração, solar). Campo vazio usa o padrão de [`const.py`](custom_components/gestor_bateria/const.py), feito para o Anenji com o `dess_monitor_local`.

Uma configuração antiga `gestor_bateria:` no `configuration.yaml` é importada uma única vez para a interface, e um aviso em *Reparos* pede para remover o bloco.

### Opções
Em **Configurações → Dispositivos e serviços → Gestor de Bateria → Configurar**, a tela inicial mostra a fase do teste, a capacidade, a saúde, o último e o próximo teste, a próxima sincronização 100% e a janela de uso atual. O menu leva a:

| Tela | O que ajusta |
|---|---|
| Teste de saúde e agenda | teste periódico, intervalo, hora de início da carga, janela da descarga, alvo, corrente, repouso da OCV, intervalo da sincronização, ajuste automático da capacidade e correção do SoC pela OCV |
| Janela de carga e descarga | modo (Longevidade, Capacidade máxima, Manual), limites manuais, mínimo seguro, piso e teto da longevidade, margem da noite |
| Carga distribuída | controle da corrente AC, distribuição, hora meta, margem, temperatura do freio suave |
| Reserva pela rede | chave da reserva, SoC a manter, corrente de carga pela rede |
| Banco de baterias | dados do banco (recarrega a integração) |
| Entidades de origem | mapeamento das entidades (recarrega a integração) |

Os ajustes das quatro primeiras telas são as mesmas entidades `number`, `select` e `switch` do dispositivo **Gestor de Bateria**: mudar numa tela ou no painel dá no mesmo, e os valores são restaurados ao reiniciar.

## Desenvolvimento
A lógica fica em `core/`, sem dependência do Home Assistant, e é testada isoladamente:

```
python -m unittest discover -s tests -v
```

## Licença
MIT
