# Manual — motor_pncp

Referência completa da API pública. Para instalação e um exemplo rápido,
ver [README.md](README.md). Tudo que está documentado aqui é **contrato**
— só muda em major, com depreciação antes; o que não está (módulos com
`_`, texto de mensagens, valores dos limiares) não é. Regras completas em
[RELEASING.md](RELEASING.md).

## Índice

- [Motor](#motor)
- [Config](#config)
- [Registros tipados](#registros-tipados)
- [Exceções](#exceções)
- [Helpers de domínio](#helpers-de-domínio)
- [Diagramas](#diagramas)
- [Padrões de uso](#padrões-de-uso)
- [Armadilhas do dado](#armadilhas-do-dado)
- [Diagnóstico ao vivo](#diagnóstico-ao-vivo)

---

## Motor

```python
Motor(*, config: Config = Config(), user_agent: str = ..., progresso=None,
     cancelado: threading.Event | None = None, evento=None,
     base: str = BASE, base_pncp: str = BASE_PNCP)
```

Uma instância = uma coleta. Crie uma nova por sincronização — todo o
estado adaptativo (bloqueios/sucessos recentes, pacing, dedup de avisos)
é por instância, não de módulo.

| Parâmetro | Descrição |
|---|---|
| `config` | Limiares de resiliência. Ver [Config](#config). |
| `user_agent` | Enviado em toda requisição. Identifique seu sistema — o PNCP não exige, mas ajuda a instituição a saber quem está batendo na API dela. |
| `progresso` | `callable(str)` opcional, chamado a cada ponto natural da coleta (contratação processada, retry em andamento). Levantar `SyncCancelado` de dentro dele interrompe a coleta no próximo ponto de checagem — não no meio de uma requisição em voo. **Precisa ser thread-safe**: `itens_e_resultados` busca resultados em paralelo, e retries de requisições concorrentes chamam `progresso` de threads diferentes ao mesmo tempo. |
| `cancelado` | `threading.Event` opcional. Acionado, interrompe a coleta antes da próxima requisição e **acorda na hora** qualquer espera de backoff/`Retry-After` em andamento, levantando `SyncCancelado`. É o caminho mais rápido de parar: o `progresso` fica silenciado pelo agrupamento de avisos repetidos durante um storm, e por ele a parada pode demorar minutos. Ver [Cancelamento cooperativo](#cancelamento-cooperativo). |
| `evento` | `callable(dict)` opcional (desde 1.10.0): um evento estruturado por acontecimento da coleta, **sem** o agrupamento de avisos do `progresso` — serve de contagem. Ver [Eventos estruturados](#eventos-estruturados). |
| `base` / `base_pncp` | URLs base — normalmente não precisam mudar; existem pra testes/mocks. |

### `contratacoes(codigo_ibge, inicio, fim, modalidades=None) -> Iterator[Contratacao]`

Contratações atualizadas de um município, por modalidade (20, `MODALIDADES`) e janela de
até 364 dias. Baixadas em paralelo conforme a saúde do portal.

Levanta `PncpErro` se alguma consulta falhar — **o que já foi gerado
antes disso quem consome já processou**; não avance sua marca d'água de
sincronização se isso acontecer (falha ≠ ausência). Se o disjuntor
decidir que a fase morreu, as consultas restantes nem são tentadas.

### `refazer(erro) -> Iterator`

Repete só as consultas que falharam numa fase em lote. `erro` é o
`PncpErro` levantado por `contratacoes`, `contratacoes_do_orgao`,
`contratos`, `atas` ou `pca` (volta pela mesma rota da fase de origem);
gera os mesmos registros tipados daquela fase, só das consultas em
`erro.consultas_falhas`. Se alguma seguir falhando, levanta outro
`PncpErro` com as que sobraram — pode chamar de novo com ele. Levanta
`ValueError` se o erro não veio de uma fase em lote. Ver
[Falha parcial](#falha-parcial-repita-só-o-que-falhou).

### `sonda() -> float`

Uma requisição barata em `/v1/atas` (vigência de hoje, 10 registros, o
endpoint que o monitor independente do PNCP usa como health-check), com
**uma** tentativa — sem escada de retry. Devolve o tempo de resposta em
segundos; levanta `PncpErro` se `api/consulta` não respondeu. Serve pra
decidir em 1s se vale iniciar uma coleta ou esperar o portal. Não diz
nada sobre `api/pncp` (itens/resultados), que cai separado.

### `contar_contratacoes(codigo_ibge, inicio=DATA_INICIO_PNCP, fim=None) -> dict`

Quantas contratações um município tem, sem baixar nenhuma — lê
`totalRegistros` do envelope de cada consulta. Devolve
`{"total": int, "parcial": bool}`; `parcial=True` quando alguma consulta
falhou (o total é subestimado, nunca superestimado).

### `contratacoes_do_orgao(cnpj, inicio, fim, modalidades=None) -> Iterator[Contratacao]`

Contratações de **um órgão** (por CNPJ), para observar quem está fora do
município que você sincroniza — um tribunal de contas, uma secretaria
estadual — sem baixar a cidade inteira em que as unidades dele ficam. Mesma
resiliência e mesmo erro de `contratacoes` (repescagem,
`PncpErro.consultas_falhas`, `refazer`).

**Usa a rota de publicação, e isso muda a sua sincronização.** A rota de
atualização declara o filtro `cnpj`, mas com ele responde HTTP 500 ou não
responde; a de publicação responde e devolve só o órgão pedido. Só que a
janela passa a ser da **data de publicação**: uma contratação publicada
antes da janela e alterada depois (homologação, retificação) não volta.
Não use marca d'água incremental com este método — releia a janela
inteira do órgão a cada sincronização e deixe o upsert absorver o que
mudou.

```python
from datetime import date
from motor_pncp import DATA_INICIO_PNCP

cnpj = "..."                                       # o órgão observado
print(motor.contar_contratacoes_do_orgao(cnpj))    # {"total": 545, "parcial": False}
for c in motor.contratacoes_do_orgao(cnpj, DATA_INICIO_PNCP, date.today()):
    gravar(c)                                      # upsert: o que mudou é sobrescrito
```

### `contratacoes_da_uf(uf, inicio, fim, modalidades=None) -> Iterator[Contratacao]`

Contratações atualizadas de uma UF inteira (`"SP"`), pela rota de
**atualização** com o filtro `uf` — mesma semântica de `contratacoes`
(marca d'água incremental vale), sem o loop por município. Mesma
resiliência e mesmo `PncpErro` (repescagem, `consultas_falhas`,
`Motor.refazer`). Medido em 09/12/2026: as modalidades 14–20 de SP em
3 janelas são 21 consultas. Uma UF com muitos registros pagina muito:
para modalidades grandes (pregão) confira o volume antes. `uf` inválida
levanta `ValueError`.

### Restringir as modalidades: `modalidades=[...]`

`contratacoes`, `contratacoes_do_orgao` e `contratacoes_da_uf` aceitam
`modalidades`: lista de códigos de `MODALIDADES` que restringe o laço
(ex.: reler só as 14–20). `None` (padrão) = as 20. Código fora da tabela
ou lista vazia levanta `ValueError`: ignorá-lo seria buraco no acervo.

### `modalidades_ativas() -> dict[int, str]`

Desde 1.12.0. Tabela viva de modalidades do PNCP (`/v1/modalidades`, host `api/pncp`):
código → nome, só as ativas. Existe para conferir se `MODALIDADES` ficou
para trás: o motor nunca pede um código que não esteja nela, e uma
modalidade nova do PNCP seria ausência silenciosa. O diagnóstico ao vivo
(`python -m motor_pncp`) faz essa conferência e sai com código 1 se
divergir. Falha de comunicação levanta `PncpErro`.

### `contar_contratacoes_do_orgao(cnpj, inicio=DATA_INICIO_PNCP, fim=None) -> dict`

Como `contar_contratacoes`, mas por CNPJ e pela rota de publicação: lê
`totalRegistros` do envelope, sem baixar nada. Serve para conferir que
reler a janela inteira é barato.

### `contratos(cnpj, inicio, fim) -> Iterator[Contrato]`

Contratos de um órgão atualizados na janela — a API filtra por CNPJ, não
por município.

### `atas(cnpj, inicio, fim) -> Iterator[Ata]`

Atas de registro de preços de um órgão atualizadas na janela.

### `pca(cnpj, inicio, fim) -> Iterator[PlanoPca]`

Planos de Contratação Anual de um órgão atualizados na janela. Usa
`dataInicio`/`dataFim` (os outros endpoints usam `dataInicial`/
`dataFinal`) e ajusta `inicio` para `DATA_INICIO_PCA` se vier anterior —
o endpoint rejeita datas mais antigas.

A janela filtra pela data de atualização do **plano**, não do item. Item
alterado sem mover a data do plano não aparece no incremental (medido em
17/11/2026: janela de 04–07/11 devolveu 0 planos com itens alterados em
04–06/11). Para pegar essas alterações, use janela larga ou releia o plano
inteiro de vez em quando — a cadência é decisão sua.

O dia `fim` entra. O portal **não inclui** o último dia do período nesta rota
(as outras incluem; medido em 22/12/2026), e o motor pede o dia seguinte. Até a
1.17.2, plano atualizado no último dia pedido, na emenda de duas janelas ou no
corte de uma janela dividida por estouro de tempo ficava de fora sem aviso.

**Um plano pode vir em vários registros** com o mesmo `id_pca`, cada um com
parte dos `itens`: some, não substitua.

#### O portal embaralha os PCAs grandes

Em plano com mais de 500 itens (mais de uma página), a rota de atualização
pode repetir itens entre as páginas e **omitir outros**, sempre do mesmo jeito:
reler não resolve. Medido em 22/12/2026 num município: 11.861 linhas
anunciadas e recebidas, 8.804 itens distintos, 3.057 fora. Até a 1.17.1 o plano
saía incompleto sem aviso; na 1.17.2 a consulta falhava.

O número de linhas de cada plano, contando as repetidas, é confiável (igual ao
de `/pca/{ano}/{sequencial}/itens/quantidade` em todos os planos medidos, de
quatro órgãos). Quando há repetidos, o motor busca só os planos afetados em
`/v1/orgaos/{cnpj}/pca/{ano}/{sequencial}/itens` (`api/pncp`) e entrega cada um
num registro só, com o cabeçalho e os nomes de campo de sempre. Se a quantidade
não bater, houver repetidos também ali ou os pedaços do plano tiverem
cabeçalhos diferentes, a lista é relida até 2 vezes (o plano pode ter mudado
agora); persistindo, faltando campo ou sem resposta da rota, é `PncpErro`:
nunca plano parcial.

Quem guardou PCA com versão anterior à 1.17.3 pode ter itens ou planos inteiros
faltando (por isto e pelo último dia do período, acima): releia a janela inteira
uma vez.

Conferido no portal com a 1.17.3 em 22/12/2026, em quatro órgãos (11.861, 28.280,
20.211 e 13.598 itens): cada plano com a quantidade do portal, sem repetidos.

#### Dia que o portal não consegue responder

Desde a 1.19.0. Um único dia que estoura o tempo do servidor não tem o que
dividir. No 1º estouro, o motor troca de rota (`api/pncp`):

1. lista os planos do órgão em `/v1/orgaos/{cnpj}/pca/{ano}/consolidado/unidades`,
   de 2021 até dois anos depois do dia pedido;
2. fica com os que têm `dataAtualizacaoGlobalPCA` nesse dia;
3. busca os itens de cada um e confere a quantidade anunciada.

Cada plano sai num registro só, com os campos de sempre. A reserva **não vale**, e
a consulta segue com as tentativas e o erro de antes (`EstouroDeTempo`), se um ano
não responder ou trouxer página vazia ou repetida, se faltar campo ou a data do
plano for ilegível, se a quantidade não bater ou se **nenhum** plano for do dia: esta
rota não tem um total que prove a ausência. Nesse caso o dia custa mais: a
tentativa perdida e até cerca de 50 pedidos, no pior caso estimado.

Medido em 23/12/2026: numa secretaria com 14 planos por ano, um dia com 5 planos e
1.981 itens falhou em 11 tentativas na rota normal, inclusive com página de 10; pela
reserva veio em 48 s (55 s na 1.19.1), 30 deles à espera do 1º estouro. Nos três
dias, de dois outros órgãos, em que as duas rotas responderam (3.822, 134 e 131
itens, um plano por dia), o resultado foi idêntico. Com vários planos no dia, a rota
normal estourou em todos; a conferência foi contra o banco de um consumidor: 1.973
dos 1.981 itens já estavam lá, idênticos, e 8 faltavam.

A lista de planos diz «sem plano» com HTTP 404 e duas mensagens: «Nenhum Plano de
Contratações Anual cadastrado para o ano informado» e «CNPJ do Órgão/Entidade
inválido» (também para a página além do fim). Qualquer outro 404 é falha. Desde a
1.19.1, cada «sem plano» é perguntado de novo depois do último ano (8 pedidos a mais,
em geral), e a reserva só vale se todos se confirmarem. **Limites conhecidos**, nunca
observados: um engano do portal que dure mais que esse intervalo, de alguns segundos,
ainda esconderia os planos daquele ano; e, num ano com mais de uma página de planos
(mais de 500), um plano que mude de página durante a leitura pode escapar.

### `consultar_orgao(cnpj) -> Orgao | None`

Registro do CNPJ no PNCP — `None` se o CNPJ não existe no portal.

### `consultar_contratacao(cnpj, ano, sequencial) -> Contratacao | None`

Desde a 1.16.0. Uma contratação pelo órgão, ano e sequencial, sem baixar a janela — `None` se
o portal não a tem. Serve, por exemplo, para saber a modalidade
(`modalidade_id`) da compra de origem de uma ata.

### `itens_da_compra(cnpj, ano, sequencial) -> Iterator[Item]`

Itens de uma contratação (página vazia = fim, em qualquer posição — além do fim o portal devolve `[]`). Levanta `ItensIndisponiveis` em 404 — não é o
mesmo que "sem itens" (ver [Exceções](#exceções)).

### `resultado_do_item(cnpj, ano, sequencial, numero_item, pacing=True) -> Resultado | None`

Resultado homologado de um item — `None` se ainda não tem.

### `itens_e_resultados(contratacoes, *, pendente=None, on_erro=None, on_item=None) -> Iterator[tuple[dict, list[tuple[Item, Resultado | None]]]]`

Para cada contratação, busca itens e (em paralelo) os resultados dos que
têm. Ver [Padrões de uso](#padrões-de-uso) para `pendente`, `on_erro` e
`on_item`.

`contratacoes`: iterável de **dicts seus**, com pelo menos `orgao_cnpj`,
`ano`, `sequencial` — o motor não impõe tipo aqui porque é você quem sabe
quais contratações precisam de revisita.

Gera `(contratacao, [(Item, Resultado | None), ...])` — uma tupla por
contratação, só depois que todos os itens dela chegaram. Contratação com
404 na listagem não aparece nesta chamada (fica pendente); as demais
continuam.

### `termos_aditivos(contratos, *, on_erro=None) -> Iterator[tuple[dict, list[TermoAditivo]]]`

Para cada contrato, verifica (chamada barata) se há termo aditivo antes
de buscá-los (chamada cara). `contratos`: mesmo formato de dict que
`itens_e_resultados`. Gera `(contrato, [TermoAditivo, ...])` — lista
vazia quando não há aditivo (ainda assim gerado, pra você saber que já
foi verificado).

Se a lista vier com menos termos do que o portal anuncia em
`termos/quantidade`, o motor busca as páginas até completar ou vir uma vazia (ou 404).
Se ainda faltar, entrega o que veio e registra um `WARNING`
(`termos do contrato CNPJ/ano/sequencial incompletos: 2 de 3`): a contagem
do portal pode divergir da lista, e falhar prenderia o contrato para
sempre. Lista completa não custa requisição a mais.

### `ipca(inicio=None) -> Iterator[dict]` — **DEPRECADO em `Motor` desde 1.2.0**

Use a função de módulo `motor_pncp.ipca(inicio=None, *, config=Config(),
user_agent=...)`. Mesma saída; a diferença é que ela tem cliente próprio —
uma falha do BCB não conta mais como bloqueio do PNCP no paralelismo da
coleta. `Motor.ipca()` continua funcionando, emite `DeprecationWarning` e
sai em 2.0.0.

Variação mensal do IPCA (Banco Central, série SGS 433) desde `inicio`
(`dd/mm/aaaa`). Gera `{"competencia": "aaaa-mm", "variacao": float}`.

**Passe `inicio` incremental, não `None` toda vez.** Sem isso a série
inteira (2021 → hoje, ~70 competências) é rebaixada em toda
sincronização — desperdício puro, medido em 58x numa noite de
diagnóstico. O motor não sabe quando você sincronizou pela última vez;
guarde isso e passe **60 dias antes** da última sincronização (não 1
dia, como nas outras janelas: o BCB revisa o índice do mês corrente por
semanas depois da publicação original). `None` só na primeira vez.

### `igpm(inicio=None)` e `incc_m(inicio=None)` — índices da FGV pelo Banco Central

Desde a 1.17.0. Funções de módulo, com a mesma assinatura, a mesma saída
(`{"competencia": "aaaa-mm", "variacao": float}`) e a mesma regra de
`inicio` incremental do `ipca` (inclusive os 60 dias de folga, mantidos
por precaução: não verifiquei se a FGV revisa o mês já divulgado):

| Função | Índice | Série do Banco Central (SGS) | Como foi conferida |
|---|---|---|---|
| `ipca` | IPCA | 433 | desde a 1.0 |
| `igpm` | IGP-M (FGV) | 189 | acumulado de 2020 (23,14%) e de 2021 (17,79%) calculado sobre a série bate, a menos de arredondamento, com o que a FGV divulgou (23,14% e 17,78%, de memória do autor, sem consulta a fonte nesta sessão) |
| `incc_m` | INCC-M (FGV) | 7456 | acumulado de 2021 calculado sobre a série (14,03%) é o divulgado pela FGV segundo a imprensa (Agência Brasil, 21/12/2021); o de 2020 dá 8,68% contra 8,66% noticiado (efeito de somar valores já arredondados); portal de terceiros nomeia a série 7456 como INCC-M; o nome oficial no SGS não foi lido na página do Banco Central |

O INCC-DI é outra série (SGS 192) e o motor não a expõe. Quem cita o número
da série numa peça deve saber a coluna «Como foi conferida». A licença das
séries da FGV republicadas pelo Banco Central não foi encontrada em fonte
oficial: os termos de uso ficam nos sites das instituições.

---

## Config

Dataclass congelado — todos os limiares de resiliência, com os valores
medidos contra o PNCP real como default.

| Campo | Default | O que é |
|---|---|---|
| `conexoes_paralelas` | `1` | Requisições simultâneas com o portal saudável. O PNCP pede chamadas em sequência; o paralelismo adaptativo nunca passa deste teto. |
| `janela_eventos` | `120` (s) | Só bloqueios/sucessos dentro desta janela contam pra decidir paralelismo/tentativas. |
| `taxa_recuo` | `0.2` | Fração de bloqueios recentes acima da qual já vale recuar. |
| `taxa_tregua` | `0.5` | Fração acima da qual o portal está recusando mais do que respondendo. |
| `tentativas_padrao` | `5` | Tentativas por requisição em condição normal. |
| `tentativas_curtas` | `2` | Tentativas quando um storm já está confirmado. |
| `timeouts` | `(30,45,60,75,90)` | Timeout de cada tentativa sucessiva. |
| `intervalo_min` | `1.1` (s) | Intervalo mínimo entre requisições ao mesmo host, exceto a API de Consulta. Vale entre threads e, com `ritmo_compartilhado`, entre processos. |
| `intervalo_consulta` | `3.0` (s) | Intervalo mínimo na API de Consulta (`/api/consulta`), que tem limites mais apertados (mapa abaixo). |
| `bloqueio_429` | `40` (s) | Espera depois de um HTTP 429 sem `Retry-After`; vale para todo processo que compartilha o ritmo. |
| `esperar_manutencao` | `True` | Desde 1.13.0. Entre 4h e 5h (horário de Brasília) o PNCP está em manutenção: o motor dorme até as 5h antes de cada requisição **ao PNCP** (o Banco Central de `ipca`, `igpm` e `incc_m` não espera; acorda com `cancelado`), avisa no `progresso` e emite o evento `manutencao`, em vez de gastar tentativas. A chamada sem pacing (`sonda`) não espera. a espera não conta como tempo sem sucesso do disjuntor. `False` desliga. |
| `ritmo_compartilhado` | `True` | Coordena intervalo e bloqueio entre processos da mesma máquina, por arquivo em `~/.motor_pncp/`. |
| `pasta_ritmo` | `None` | Onde ficam esses arquivos; `None` = variável `MOTOR_PNCP_RITMO` ou `~/.motor_pncp/`. Desde 1.15.2 nenhuma espera lida deles passa de 15 min (ou de `bloqueio_429`/`retry_after_teto`, se maiores): valor não finito conta como 0 e bloqueio ou última requisição no futuro (relógio que andou adiantado, arquivo corrompido) é contido nesse teto, em vez de parar todos os processos que dividem a pasta. |
| `retry_after_teto` | `120` (s) | Teto do que o portal pede em `Retry-After` (429 e 503). |
| `falhas_consecutivas_limite` | `5` | Falhas seguidas a partir das quais o disjuntor passa a olhar o tempo sem sucesso. |
| `sem_sucesso_limite` | `600` (s) | Combinado com o limite acima, quando o disjuntor desiste da fase (falha lenta). Lista que não fecha (`ListaIncompleta`, desde 1.18.0) não conta como falha nem como sucesso: sozinha não para a fase, e também não impede que as outras falhas a parem. Não conta a espera da manutenção do PNCP (4h–5h; desde 1.13.1). |
| `falhas_seguidas_teto` | `40` | Teto absoluto: desiste mesmo com o relógio aberto. Cobre a falha barata (escada curta durante storm), em que só o tempo deixaria mastigar a fila inteira. |
| `dividir_janelas` | `True` | Desde 1.14.0. Nas rotas `/atualizacao` por CNPJ (`contratos`, `atas`, `pca`), uma janela que **estoura o tempo do servidor** (HTTP 500 depois de `corte_lento_s`, ou prazo de leitura esgotado) não é repetida: o motor a divide ao meio e consulta cada metade, até 1 dia. A janela de 1 dia, que não se divide, segue a escada normal de prazos; no PCA, antes dela, vem a [rota de reserva](#dia-que-o-portal-não-consegue-responder). Ver [Janela que estoura o tempo do servidor](#janela-que-estoura-o-tempo-do-servidor). `False` volta a repetir a janela inteira. |
| `corte_lento_s` | `45` (s) | Desde 1.14.0. Um HTTP 500 que demora pelo menos isto, numa rota dividida por `dividir_janelas`, é estouro de tempo do servidor (os 12 medidos em 17/12/2026 ficaram entre 50,4 e 53,1 s). Um 500 mais rápido segue como falha transitória e é repetido. |
| `repescagem_pausa` | `45` (s) | Espera antes de repetir, uma única vez, as consultas que falharam numa fase em lote. Só corre quando houve falha. |
| `janela_operacional` | `300` (s) | Avisos de retry da mesma causa ficam agrupados dentro desta janela. |

**Limites do PNCP por endpoint** (resposta oficial de 24/11/2026). O motor
usa um intervalo por host, que cabe na classe mais restrita de cada um:

| Endpoint | Limite | Bloqueio após 429 |
|---|---|---|
| Consulta: `/v1/contratacoes/publicacao`, `/v1/orgaos/{cnpj}/compras/{ano}/{seq}` | 5 req / 15 s | 40 s |
| Consulta: `/v1/contratacoes/proposta`, `/v1/contratacoes/atualizacao`, `/v1/atas`, `/v1/atas/atualizacao`, `/v1/contratos`, `/v1/contratos/atualizacao`, `/v1/pca/`, `/v1/pca/usuario`, `/v1/pca/atualizacao` | 5 req / 5 s | 20 s |
| Integração (itens, resultados) | 150 req / 10 s | 5 s |

**Medido em 14/12/2026:** a rota `/v1/atas/atualizacao`, que o mapa põe na
classe de 5 req / 5 s, devolveu 429 na 8ª chamada espaçada de 1,5 s (7
respostas 200 antes; no máximo 4 chamadas em qualquer 5 s) — ela se
comportou como 5 req / 15 s ou como balde único do host. Por isso o motor
mantém 3 s para o host inteiro e **não** separa o ritmo por rota.

**Medido em 17/12/2026:** `/v1/contratos/atualizacao` com `cnpjOrgao` respondeu
HTTP 500 em 50,4–53,1 s (12 de 12) para janelas de 30 dias ou mais na época
recente, e uma janela de 7 dias chegou a 21 s; atas e PCA, sem problema (em 23/12/2026 o
PCA de um órgão grande estourou até em 1 dia).
Tratamento: [janela que estoura o tempo do servidor](#janela-que-estoura-o-tempo-do-servidor).

O PNCP não recomenda horário nem frequência única para coleta volumosa,
mas tem **manutenção diária das 4h às 5h** (horário de Brasília; resposta
oficial do MGI, SEI 66339129, 10/12/2026): nesse intervalo o motor espera
até as 5h em vez de falhar (`esperar_manutencao`). Ele não tem carga em
massa nem feed de mudanças: para acompanhar alterações, releia a janela
desde a última coleta e use `data_atualizacao_global`.

```python
from motor_pncp import Motor, Config

# sistema com perfil mais impaciente (ex.: atende cliente esperando na tela)
motor = Motor(config=Config(sem_sucesso_limite=180, tentativas_padrao=3))
```

---

## Registros tipados

Cada um embrulha o JSON cru do PNCP em `.raw` — **fonte da verdade**. As
`@property` são conveniência para os campos mais usados; a API do PNCP
pode ganhar campo novo sem quebrar nada aqui. Precisa de um campo sem
`@property`? Pegue de `.raw` diretamente.

| Tipo | Campos de conveniência |
|---|---|
| `Contratacao` | `numero_controle`, `ano`, `sequencial`, `orgao_cnpj`, `orgao_nome`, `unidade_nome`, `modalidade_id`, `situacao`, `objeto`, `valor_estimado`, `valor_homologado`, `data_atualizacao`, `data_atualizacao_global`, `data_publicacao`, `plataforma`, `link_sistema_origem`, `fontes_orcamentarias`, `modo_disputa` |
| `Item` | `numero_item`, `descricao`, `tem_resultado`, `quantidade`, `valor_unitario_estimado`, `valor_total_estimado`, `data_atualizacao`, `situacao`, `tipo_beneficio`, `criterio_julgamento` |
| `Resultado` | `cancelado`, `fornecedor_ni`, `fornecedor_nome`, `valor_unitario_homologado`, `valor_total_homologado`, `quantidade_homologada`, `data_resultado`, `situacao`, `porte_fornecedor`, `natureza_juridica`, `beneficio_me_epp` |
| `Contrato` | `numero_controle`, `ano`, `sequencial`, `orgao_cnpj`, `valor_global`, `data_atualizacao`, `data_atualizacao_global` |
| `Ata` | `numero_controle`, `orgao_cnpj`, `vigencia_inicio`, `vigencia_fim`, `data_publicacao`, `data_atualizacao`, `data_atualizacao_global`, `cancelado`, `data_cancelamento` |
| `PlanoPca` | `id_pca`, `ano`, `orgao_cnpj`, `itens` (lista crua — achatar em linhas é decisão sua), `data_atualizacao`, `data_atualizacao_global` |
| `TermoAditivo` | `sequencial`, `tipo`, `valor_global`, `valor_acrescido`, `data_assinatura` |
| `Orgao` | `cnpj`, `razao_social`, `esfera` (`M`/`E`/`F`/`N`) |

Valores numéricos de conveniência já passam por `num()` (string
malformada vira `None`, não quebra silenciosamente numa coluna REAL).
Datas ficam como **string crua** do PNCP — use `dt()` se seu schema
precisa de um `datetime` de verdade (ver abaixo).

---

## Exceções

| Exceção | Quando |
|---|---|
| `PncpErro` | Falha de comunicação após esgotar as tentativas, ou fase abortada pelo disjuntor. Base de todas as outras. Numa fase em lote traz `consultas_falhas` — lista de `(rótulo, params)` que falharam ou nem foram tentadas — pra `Motor.refazer(erro)`; nos demais casos a lista é vazia. |
| `EstouroDeTempo` | Desde 1.14.0. **Herda de `PncpErro`.** O servidor estourou o tempo de uma consulta por janela de datas (HTTP 500 lento ou prazo de leitura esgotado em `contratos`/`atas`/`pca`). Dentro do motor vira divisão da janela; chega a você só quando **todas** as falhas que sobraram são janelas de 1 dia que o servidor não conseguiu responder (divisão esgotada). Nesse caso repetir a fase inteira não adianta: use `consultas_falhas`/`refazer` mais tarde, ou deixe pra próxima sincronização. |
| `ListaIncompleta` | Desde 1.18.0. **Herda de `PncpErro`.** O portal respondeu, mas a lista não fecha com o total anunciado, nem relida, ou veio uma página vazia no meio dela (ver [Lista que muda durante a leitura](#lista-que-muda-durante-a-leitura)). É falha da consulta (repescagem, `consultas_falhas`), mas o disjuntor a ignora: não é portal fora do ar, nem consulta concluída. Chega a você só quando **todas** as falhas que sobraram são desse tipo; misturadas com outras, o erro é `PncpErro`. Use `refazer` mais tarde. |
| `SyncCancelado` | Você levantou de dentro do `progresso` pra interromper a coleta. **Não herda de `PncpErro`** — se herdasse, um `except PncpErro` engoliria o cancelamento. |
| `ItensIndisponiveis` | 404 numa listagem de UM registro específico (itens de uma contratação, termos de um contrato). Não é "sem registro" — é o portal ocupado; não marque como concluído. |

---

## Helpers de domínio

```python
from motor_pncp import janelas, amd, num, primeiro, dt
```

| Função | Uso |
|---|---|
| `janelas(inicio, fim, max_dias=364)` | Fatia um intervalo em janelas — usado internamente, exposto pra quem monta suas próprias consultas por CNPJ. |
| `amd(data)` | Formata `date` como `AAAAMMDD` (formato exigido pela API). |
| `num(valor)` | Converte campo numérico da API pra `float`, ou `None` se malformado. |
| `primeiro(item, *chaves)` | Primeiro valor não-nulo entre variantes de grafia de um campo. |
| `dt(valor)` | String de data/hora do PNCP → `datetime` ciente de fuso (UTC). String sem fuso explícito vira UTC direto — **nunca** passa por horário local. Só precisa disso quem grava num tipo de data/hora real (Postgres, etc.); quem grava como TEXT não precisa. |

### Constantes exportadas

| Constante | Valor / uso |
|---|---|
| `MODALIDADES` | `dict` código → nome, as 20 modalidades ativas na tabela de domínio do PNCP (`/v1/modalidades`, conferida em 08/12/2026). É o padrão de `contratacoes*` e o domínio válido de `modalidades=`. Código fora dela nunca é pedido: se o PNCP criar uma modalidade nova, ela só entra aqui por atualização manual (o teste-guarda compara com a lista fixa do código, não com o portal). |
| `DATA_INICIO_PNCP` | `date(2021, 1, 1)` — início padrão das consultas e das contagens. |
| `DATA_INICIO_PCA` | `date(2021, 4, 1)` — a rota de PCA rejeita datas anteriores; `pca` ajusta sozinho. |
| `JANELA_MAX_DIAS` | `364` — limite de dias por consulta; `janelas()` fatia por ele. |
| `BASE` / `BASE_PNCP` | URLs base de `api/consulta` e `api/pncp` (padrão de `Motor(base=, base_pncp=)`). |

---

## Diagramas

Três vistas do motor. A imagem é uma captura; o `.html` ao lado é o
mesmo diagrama interativo (tema claro/escuro, zoom, busca, foco num nó) —
baixe e abra no navegador. A fonte de cada um é o `.json` em
[`docs/diagramas/`](docs/diagramas/); para regenerar, ver o fim desta seção.

### Uma requisição (`Cliente.get`)

Pacing, tentativa, classificação da falha, espera e as três leituras de
um 404. [Versão interativa](docs/diagramas/requisicao.html).

![Fluxo de uma requisição](docs/diagramas/requisicao.png)

### Fase em lote, repescagem e `refazer`

Da chamada do consumidor à marca d'água, com o caminho da falha parcial.
[Versão interativa](docs/diagramas/fase-em-lote.html).

![Fase em lote](docs/diagramas/fase-em-lote.png)

### Fronteira

O que é do motor, o que é de quem consome, e os três hosts externos.
[Versão interativa](docs/diagramas/fronteira.html).

![Fronteira do motor](docs/diagramas/fronteira.png)

Os diagramas são gerados com a ferramenta Archify a partir dos `.json`
(`deliver <tipo> <fonte>.json <saída>.html --quality showcase`). Mudou o
comportamento que um deles descreve, atualize o `.json` e regenere — é
documentação, não gera versão.

---

## Padrões de uso

### Fronteira: o motor não persiste

Todo método devolve dados — nenhum grava em lugar nenhum. `schema`,
`upsert`, `config`/`last_sync`, `log` de sincronização: tudo isso é seu.

### Fronteira: o motor não orquestra

De propósito, não existe um `Motor.sincronizar_tudo()`: decidir **qual**
fase roda, a janela incremental (`last_sync_contratacoes`, etc.), o
throttle contra rodar de novo cedo demais e o VACUUM do banco dependem
de estado que só o seu sistema tem (config/log próprios) — e sistemas
consumidores orquestram de formas incompatíveis entre si (um app
multi-tenant roda a fase de itens GLOBAL, uma passada por ciclo; um app
por município roda por cidade, com "municípios de referência"). Cada
sistema mantém o próprio `sincronizar_tudo`, chamando os métodos do
`Motor`.

### Índice em `municipio_ibge` (do seu schema, não do motor)

Todo registro que o motor devolve carrega o município (você passa o
`codigo_ibge`; guarde-o na linha). Toda consulta sua por município —
inclusive a listagem de referência que uma tela costuma fazer no boot —
varre a tabela inteira sem índice nessa coluna. Medido num acervo real
(acervo real): **22,7s → 0,4s** só criando o índice em
`itens` e `contratacoes`, zero mudança de query. Escala mal exatamente
com o que cresce (mais municípios de referência = pior).

### `pendente()` — evite refetch caro

`itens_e_resultados` busca resultado de TODO item com `temResultado` a
menos que você diga o contrário:

```python
def pendente(contratacao, item: Item) -> bool:
    """True = precisa buscar de novo."""
    antigo = meu_banco.item(contratacao["numero_controle"], item.numero_item)
    if antigo is None or antigo.data_atualizacao != item.data_atualizacao:
        return True
    return item.tem_resultado and antigo.valor_unitario_homologado is None
```

Sem isso, uma contratação já conhecida onde só a `dataAtualizacao`
cosmética mudou paga uma requisição de resultado por item à toa.

### `on_erro()` — uma contratação quebrada não trava a fila

`itens_e_resultados` e `termos_aditivos` continuam as demais contratações
quando uma falha — só desistem da fase inteira via disjuntor (falhas
seguidas **e** tempo sem sucesso, nunca só contagem — fila grande
tropeça por ruído normal do portal). `on_erro(item, excecao)` é onde você
registra o que falhou pra tentar de novo na próxima passada.

### `on_item()` — progresso dentro de uma contratação

O registro de uma contratação só é gerado depois de **todos** os
resultados dela. Numa compra com centenas de itens e o portal lento, isso
são dezenas de minutos sem nenhum sinal. `on_item` mostra que a coleta
anda:

```python
def on_item(contratacao, feitos, total):
    mostrar(f"{contratacao['numero']}: {feitos} de {total} resultados")

for c, pares in motor.itens_e_resultados(fila, pendente=pendente, on_item=on_item):
    gravar(c, pares)
```

`total` é quantos resultados serão buscados naquela contratação — os
itens com `temResultado`, depois do filtro `pendente`. A primeira chamada
vem com `feitos=0`, logo depois da listagem, e as seguintes a cada
resultado; contratação sem resultado a buscar recebe uma única chamada
`(0, 0)`. Se a busca de um resultado falhar, a contratação vai pro
`on_erro` e `feitos` não chega a `total`.

Duas garantias: exceção dentro de `on_item` é engolida e não derruba a
coleta (exceto `SyncCancelado`, que para tudo); e ele é chamado sempre da
thread que está iterando o gerador, nunca das threads que buscam os
resultados — dá pra gravar no banco de dentro dele sem se preocupar com
conexão por thread.

### Ritmo: o que o PNCP pede, e como o motor cumpre

Em resposta oficial a um chamado (outubro de 2026), o PNCP informou os
limites de requisição — **por IP de origem**, sem dizer qual endpoint é de
qual classe:

| Classe | Limite | Bloqueio ao estourar |
|---|---|---|
| Consulta, "urgentes" | 5 requisições a cada 15 s | 40 s |
| Consulta, "prioritários" | 5 a cada 5 s | 20 s |
| Consulta, "gerais" | 50 a cada 10 s | 10 s |
| Integração (`/api/pncp`) | 150 a cada 10 s | 5 s |

E pediu: chamadas em sequência, sem paralelismo, com mais de 1 s entre
elas; ao receber 429, parar e respeitar o bloqueio, sem retentativa
imediata; contar as tentativas extras como requisições. O 429 vem como
página HTML com um "Support ID" e **sem** `Retry-After`.

Desde a 1.8.0 o motor faz isso sozinho, com os valores padrão:

- uma conexão (`conexoes_paralelas=1`);
- 3 s entre chamadas à Consulta e 1,1 s à Integração, contados por host;
- num 429, espera 40 s e tenta **uma** vez mais; persistindo, a consulta
  falha e volta na repescagem (45 s depois) ou no `refazer`;
- o Support ID vai para `PncpErro.support_id`, para a mensagem do erro e
  para o log. Guarde-o: é o que o suporte do PNCP pede numa reclamação.

**Entre processos.** Como o limite é por IP, uma sincronização e um
monitor rodando juntos na mesma máquina somavam requisições sem se ver.
Com `ritmo_compartilhado=True` (padrão), o intervalo e o bloqueio do 429
ficam num arquivo pequeno por host em `~/.motor_pncp/`, travado pelo
sistema operacional: todo processo que usa o motor espera a vez dos
outros, e um 429 recebido por qualquer um faz todos pararem. Processo que
morre não deixa trava presa. Se a pasta não puder ser usada, o motor
volta ao ritmo só do processo e avisa no log.

O que isso não cobre: outro computador atrás do mesmo IP público, e
script que fala com o PNCP sem passar pelo motor.

O custo é tempo: uma consulta à API de Consulta a cada 3 s. Na prática o
portal costuma demorar mais do que isso para responder, e a diferença é
pequena.

### Certificado de `pncp.gov.br` sem o próprio nome

Desde a 1.15.3. Em 19/12/2026 o certificado publicado passou a listar só
`www.pncp.gov.br`. Quando a conferência normal acusa que o **nome não
confere** em `pncp.gov.br`, o motor abre outra conexão com o mesmo endereço e
confere o nome `www.pncp.gov.br`. A verificação continua completa (emissor,
validade e nome): certificado vencido, desconhecido ou de outro host é
recusado. Não há opção a ligar: a conferência normal vem sempre primeiro, e
quando o PNCP corrigir o certificado o desvio deixa de ser usado. Enquanto
durar o defeito, cada requisição custa uma conexão recusada a mais, e o log
`motor_pncp` registra o desvio em `DEBUG`.

A segunda conexão respeita o proxy das variáveis de ambiente, mas não um
`opener` instalado pelo seu código com `urllib.request.install_opener`.

Isto vale só para as chamadas feitas pelo motor. Código seu que chame o PNCP
por fora, e links abertos no navegador, continuam falhando até a correção.

### Cancelamento cooperativo

```python
cancelado = threading.Event()
motor = Motor(progresso=print, cancelado=cancelado)
# ... de outra thread (botão "Parar", sinal do SO):
cancelado.set()
```

A parada acontece antes da próxima requisição, ou no meio de uma espera
de backoff/`Retry-After` (a espera acorda na hora) — nunca no meio de
uma requisição em voo; o `SyncCancelado` sai do método que estava sendo
iterado. Beacon (informar) e token (parar) são coisas separadas de
propósito: o beacon pode ficar em silêncio dentro da janela de um aviso
repetido, o token não.

A forma antiga — levantar `SyncCancelado` de dentro do `progresso` —
continua valendo; só é mais lenta num storm.

### Logging (diagnóstico, opcional)

O motor escreve no logger `motor_pncp` e, por padrão, não emite nada
(`NullHandler`). Ligue quando quiser contar tentativas, status e latência
por requisição:

```python
import logging
logging.basicConfig(level=logging.WARNING)
logging.getLogger("motor_pncp").setLevel(logging.DEBUG)
```

`DEBUG`: uma linha por requisição bem-sucedida (`GET
pncp.gov.br/api/consulta/v1/contratacoes/publicacao status=200
tentativa=1 0.84s`) e por retry (`retry pncp.gov.br/api/pncp/v1/...
tentativa=2 causa=http503 espera=3.1s`) — host e caminho, para separar
Consulta de Integração; também quando o portal responde 204/404 "sem
registros" (`... status=404 tentativa=1 (sem registros)`). `WARNING`: uma
linha quando as tentativas se esgotam e uma por HTTP 429 (`HTTP 429 em
<host/caminho> tentativa=1 support_id=...`), também com host e caminho. Lista de termos
aditivos incompleta também gera um `WARNING`, sem host nem caminho, porque não
é falha de requisição.

Para contar chamadas por host pelo log: cada requisição que sai termina
em exatamente uma linha `GET`, uma `retry` ou um `WARNING` de tentativas
esgotadas. A requisição que estoura o tempo e vira divisão de janela (desde
1.15.1; na 1.15.0 ficava sem linha) termina num `WARNING` no mesmo padrão:
`rede em <host/caminho> após 1 tentativa(s): TimeoutError (estouro de tempo)`
ou `HTTP 500 em <host/caminho> após 1 tentativa(s) (estouro de tempo do
servidor, 51s)`. O `WARNING` de 429 é extra: um 429 que vai ser repetido gera
também a linha `retry`, então não conte os dois. O callback `progresso` continua sendo o canal pra UI; o log
é pra diagnóstico e métricas.

### Eventos estruturados

Desde 1.10.0. Passe `Motor(evento=fn)`: `fn` recebe um `dict` por
acontecimento. O `progresso` é texto pra tela e junta avisos repetidos
(5 min por causa); o `evento` não junta nada — é o canal pra log de
execução e contagem.

- Todo evento traz `tipo` e `t` (`time.time()`, pra ordenar eventos de
  threads diferentes).
- Pode ser chamado de **várias threads** ao mesmo tempo: seja thread-safe.
- Exceção dentro de `fn` é logada (`WARNING`) e ignorada, **inclusive
  `SyncCancelado`**: o evento nunca muda o fluxo da coleta. Para parar,
  use `cancelado`.

| `tipo` | Quando | Campos |
|---|---|---|
| `consulta_fim` | Cada consulta de uma fase em lote (contratações, contratos, atas, PCA) terminou, com ou sem erro | `rotulo_fase`, `rotulo`, `indice`, `total`, `feitas` (desde 1.15.0: consultas já concluídas, o «n» de «n/total»; o `indice` também numera as metades de uma janela dividida e por isso passa de `total`), `passada` (1, ou 2 na repescagem), `registros`, `paginas` (todas as lidas, com as da releitura; desde 1.18.0, também as da rota de itens do PCA; desde 1.19.0, as da reserva do PCA), `duracao_s`, `erro` (texto ou `None`), `tentativas` (soma de todas as páginas), `dividida` (desde 1.14.0: `True` quando a consulta estourou o tempo e foi trocada por duas metades; nesse caso `erro` vem `None`) |
| `tentativa` | Uma requisição falhou e vai ser repetida | `caminho`, `rotulo` (`None` em chamada avulsa, ex. `itens_da_compra`), `pagina`, `n`, `max` (teto daquela chamada: 5 padrão, 2 com escada curta, no 422 e no 429), `causa` (a mesma chave do log `DEBUG`: `http503`, `rede:TimeoutError`…), `espera_s` |
| `manutencao` | Desde 1.13.0. O motor vai esperar a janela de manutenção do PNCP (4h–5h, Brasília) terminar antes de pedir | `espera_s` (segundos até as 5h) |
| `recuperado` | Uma requisição deu certo depois de falhar | `caminho`, `rotulo`, `n` (a tentativa que deu certo) |
| `repescagem` | A fase vai repetir as consultas que falharam | `rotulo_fase`, `pendentes`, `pausa_s` |
| `janela_dividida` | Desde 1.14.0. Uma consulta por janela estourou o tempo do servidor e foi trocada por duas metades | `rotulo_fase`, `rotulo` (da consulta dividida), `metades` (`[[início, fim], [início, fim]]`, AAAAMMDD) |
| `disjuntor` | O disjuntor desistiu da fase | `rotulo_fase`, `mensagem` (o texto do `PncpErro`), `seguidas`, `mudo_min`, `pendentes` |

O texto do `progresso` mudou junto, compatível com quem lê `(N/M)`: o fim
de consulta saiu da forma `Fase — rótulo (3/26)…` para `Fase — rótulo
(3/26)` e, com erro, `Fase — rótulo (3/26) — falhou: <erro>`; o aviso de
retry ganhou ` · tentativa N de M` antes da contagem do agrupamento
(`… (TimeoutError) · tentativa 1 de 5 (×2 em 5min)`). Na linha agrupada,
o N é o da chamada que emitiu o aviso; a contagem completa está nos
eventos `tentativa`.

### Falha parcial: repita só o que falhou

Uma fase em lote são dezenas de consultas independentes (20 modalidades
× janelas). O motor já repete sozinho, uma vez, as que falharam
(repescagem). Se ainda assim sobrar falha, não refaça a janela inteira:

```python
try:
    for c in motor.contratacoes(ibge, inicio, fim):
        gravar(c)
except PncpErro as erro:
    for _ in range(2):                      # quantas vezes insistir é decisão sua
        if not erro.consultas_falhas:
            raise                           # erro de outra natureza
        time.sleep(60)
        try:
            for c in motor.refazer(erro):
                gravar(c)
            break                           # agora sim a janela está completa
        except PncpErro as de_novo:
            erro = de_novo
    else:
        raise erro                          # não avance a marca d'água
avancar_marca_dagua()
```

O que já foi gerado antes do erro você já gravou; `refazer` só traz o
que faltou. A regra de sempre continua: marca d'água só avança quando
uma passada termina sem erro.

### Janela que estoura o tempo do servidor

Desde a 1.14.0. Em `contratos`, `atas` e `pca` (rotas `/atualizacao` por
CNPJ) o PNCP pode cortar a consulta em cerca de 51 s e responder **HTTP 500**
genérico. Medido em 17/12/2026 (48 chamadas, 3 órgãos, nenhum 429): o tempo
**não** acompanha o número de registros nem o porte do órgão, não é
monótono no tamanho da janela, e a resposta de erro **não entra no cache**
do portal — repetir a mesma janela só gasta outros ~51 s de servidor. Por
isso, nessas três rotas o motor não repete esse caso:

1. a consulta que levanta `EstouroDeTempo` (500 de pelo menos
   `corte_lento_s`, ou **prazo de leitura esgotado** — o servidor recebeu o
   pedido e não respondeu a tempo; tempo esgotado ao *conectar* é rede e não
   divide) é trocada por **duas metades** da mesma janela, que cobrem
   exatamente o mesmo período. Com os prazos padrão (`timeouts` = 30, 45, 60…
   s) o primeiro prazo de 30 s costuma estourar antes do 500 de ~51 s, então
   a divisão começa aos 30 s; `corte_lento_s` só pesa se você aumentar os
   prazos;
2. cada metade pode se dividir de novo, até 1 dia;
3. cada divisão emite o evento `janela_dividida` (e o `consulta_fim` da
   consulta dividida vem com `dividida=True` e `erro=None`) e **conta no
   disjuntor**: com o portal travado a fase desiste cedo em vez de consultar
   a árvore inteira de janelas;
4. uma janela de **1 dia** não se divide (no PCA o motor tenta antes a
   [rota de reserva](#dia-que-o-portal-não-consegue-responder)): segue a escada normal de tentativas
   e prazos e, se ainda estoura, sai como `EstouroDeTempo` (desde 1.14.1;
   na 1.14.0 saía `PncpErro` genérico; a classe descreve a última tentativa) e é falha da consulta (repescagem,
   `consultas_falhas`, `refazer`; o `refazer` também divide as janelas
   maiores). Se só sobrarem falhas desse tipo, o erro
   final é `EstouroDeTempo` (subclasse de `PncpErro`): sua repescagem pode
   tratá-lo à parte, sem refazer a divisão inteira.

O 500 **rápido** (menos de `corte_lento_s`) e as demais rotas seguem como
antes. Custo: cada estouro gasta uma tentativa de ~30–51 s antes de dividir;
`dividir_janelas=False` desliga tudo isso.

**Contratações não são divididas, de propósito.** Medido em 23/12/2026, de
manhã, em `/v1/contratacoes/atualizacao` (modalidade 6, duas cidades): 20 dias
de dezembro responderam; 20 dias de janeiro, de maio e de setembro falharam
perto de 60 s, e dividir ao meio não resolveu (até 1 dia de janeiro falhou).
Não é permanente: em 21/12 o período longo de uma das cidades foi lido por
inteiro. A consulta sai em `consultas_falhas`; o que resta é `refazer` em outro
horário.

### Lista que muda durante a leitura

As listas em lote (contratações, contratos, atas, PCA) vêm em páginas, e o
portal pode mudá-las entre uma e outra. Um registro atualizado vai para o fim
(ou sai da janela), os seguintes sobem uma posição, e um deles cai numa página
já lida. Até a 1.17.1 ele se perdia sem aviso.

O motor confere cada lista: o `totalRegistros` não pode cair entre as páginas,
e os registros **distintos** têm de alcançá-lo (no PCA, os itens: é o que o
portal conta). Lista parada não custa requisição a mais. Se não conferir:

| Rota | Como relê | Por quê |
|---|---|---|
| contratações (atualização e publicação), contratos | da última página para a primeira, e o fim de novo | ordem crescente medida; quem sobe vem ao encontro da leitura. Fora de ordem, cai na releitura normal |
| atas | na ordem normal, até 2 vezes | seguem a ordem de inclusão: uma ata atualizada pode entrar no meio |
| PCA | na ordem normal, até 2 vezes | ordem não estável; com itens repetidos, ver [PCAs grandes](#o-portal-embaralha-os-pcas-grandes) |

Se ainda faltar registro, a consulta falha com `ListaIncompleta` (até a
1.17.4, `PncpErro`; «lista incompleta em
…: 6 de 7 registros anunciados»), entra na repescagem e, persistindo, em
`consultas_falhas`, como qualquer outra. A releitura aparece no `progresso` («a
lista mudou durante a leitura; lendo de novo…») e no log em `INFO`. Cada
registro sai uma vez, na versão mais nova que foi lida (no PCA um plano vem
repartido, e um pedaço que mudou no meio pode sair nas duas versões). A ordem
dos registros não é garantida.

Na leitura ao contrário o total pode cair (registros saindo da janela), e vale
o último recebido. Mas se ele também **subiu** em algum momento da consulta, as
páginas podem ter vindo de versões diferentes da lista, e vale o maior total
dessa releitura. Foi visto no portal em 22/12/2026, numa UF grande: uma página
anunciou 1.100 registros e as outras 1.070, com um repetido e um faltando. Por
isso, pode falhar mesmo sem perda uma lista em que entram e saem registros
durante a mesma leitura, ou em que uma página venha atrasada em relação às
outras.

Medido em 22/12/2026: com a lista parada, total = distintos em contratações,
contratos e atas, também com registros de mesma data no corte da página. A perda foi
observada uma vez no portal, no mesmo dia, numa leitura crua dessa UF grande: o
portal respondeu três páginas de uma versão da lista e as vizinhas de outra, um
registro veio repetido e outro faltou (1.099 distintos de 1.100). As páginas das
duas versões anunciavam o mesmo total; o que denuncia é a contagem dos
distintos. No portal real, a leitura ao contrário forçada trouxe os mesmos
registros da normal (863 e 453 contratações de uma UF, 116 de um órgão, 362
contratos).

Três limites. Se todas as páginas de uma leitura vierem da mesma versão velha,
ela fecha, e o que entrou depois fica para a coleta seguinte. A saída de um registro compensada pela entrada de outro ou
de vários **entre dois pedidos seguidos** (o intervalo inclui esperas de 429 e
novas tentativas) pode passar sem aviso, mesmo que o total suba: quem saiu já foi
contado e ocupa o lugar de quem faltou. O mesmo vale para páginas de versões
diferentes da lista quando houve saída entre uma versão e outra. E, se o portal
anunciar para sempre um total maior do que entrega numa lista parada, a
consulta falha sempre: é de propósito, porque não dá para distinguir isso de
registro perdido.

### O "disjuntor" não é um circuit breaker

No sentido de Fowler/Resilience4j, circuit breaker tem estado aberto,
meio-aberto e reabre sozinho. O do motor não: ele decide **desistir da
fase** (fail fast) e a recuperação é a próxima execução da sua
sincronização. É o desenho certo pra coleta em lote — não há processo
longo pra manter um estado meio-aberto — mas não espere reabertura
automática dentro da mesma chamada.

Limitação conhecida do paralelismo adaptativo: ele recua por degraus
(4 → 2 → 1) e **volta direto** ao máximo quando a proporção de falhas
cai, sem rampa (um AIMD subiria de 1 em 1). Pode oscilar num portal
que alterna entre bom e ruim a cada minuto. Não foi mudado porque os
limiares só mudam com medição — ligue o logger `motor_pncp` e conte os
retries antes de propor outro valor.

### Disjuntor: falha ≠ ausência

A mensagem do `PncpErro` que encerra a fase traz a falha de uma consulta que
sobrou (a primeira da lista) ou, se o disjuntor parou a fase, a falha que o
disparou. Até a 1.17.4 trazia a primeira falha da fase, mesmo que essa consulta
já tivesse sido recuperada. As que faltam estão sempre em `consultas_falhas`.

Quando `PncpErro` escapa de `contratacoes`/`contratos`/`atas`/`pca`, **o
que já foi gerado antes já foi processado por você** — mas a fase não
terminou. Não avance sua marca d'água de sincronização (`last_sync_*`)
para essa fase; refaça a mesma janela na próxima passada. Avançar sobre
uma falha parcial abre um buraco permanente no acervo.

---

## Armadilhas do dado

O motor devolve o dado como o PNCP manda e não interpreta — de propósito.
Mas quem interpreta tropeça sempre nos mesmos lugares. Cada item abaixo é
um erro que produz **resultado bem-formado e errado**: o total fecha, o
relatório sai bonito, e a conclusão descreve outra coisa.

### `niFornecedor` carrega CNPJ *ou* CPF

`Resultado.fornecedor_ni` vem com 14 dígitos (CNPJ) **ou** 11 (CPF) — pessoa
física vence licitação com frequência (agricultura familiar, serviços
avulsos). Formatar tudo como CNPJ transforma um CPF em documento adulterado
saindo em relatório oficial. Decida pelo tamanho: 14 → `00.000.000/0000-00`,
11 → `000.000.000-00`, qualquer outro → deixe como veio (identificador
estrangeiro ou ausente). Antes de formatar qualquer identificador de API
pública, conte os tamanhos distintos no seu acervo.

### Unidade de terceiro pendurada no CNPJ de outro ente

O PNCP organiza contratação em **órgão** (`Contratacao.orgao_cnpj`) e
**unidade** (`Contratacao.unidade_nome`, `raw["unidadeOrgao"]`). Sob o CNPJ
de um ente aparecem unidades que pertencem a outros — um fundo, uma
prefeitura, um hospital — e o `codigoIbge` da unidade é o município **da
unidade**, não do órgão. Somar por CNPJ (ou filtrar por IBGE) sem olhar a
unidade atribui a um ente compras que não são dele. Antes de agregar,
liste as unidades distintas do CNPJ e decida o que entra. Dois cuidados:
não filtre pelo texto do objeto (órgão grande compra de tudo pra uso
interno), e confira os nomes reais das unidades antes de excluir por regra
(departamento interno com nome genérico não é ente estranho).

### Prefeitura, Câmara, autarquia e fundo são CNPJs distintos

Num município convivem vários entes, cada um com CNPJ, orçamento, plano
(`pca`) e prestação de contas próprios. Escopar "por município" e cruzar
tudo junto compara o plano de um com a execução de outro — interseção
zero e um indicador sem significado. Qualquer confronto de duas fontes
(planejado × executado, previsto × realizado) tem que casar pelo CNPJ que
publica **os dois lados**; confira no dado real quais CNPJs aparecem de
cada lado antes de construir. E trate ausência como achado: órgão que
executou sem plano publicado é uma linha "não publicou o PCA" (obrigatório
pelo art. 12, VII, da Lei 14.133/2021), não N acusações derivadas.

### Modalidade não é amparo legal

`Contratacao.modalidade_id == 8` ("Dispensa") diz qual foi o procedimento,
não qual teto se aplica. Quem define se há limite de valor, e qual, é
`raw["amparoLegal"]`: art. 75, II (compras e serviços comuns — o teto
usual), art. 75, I (obras — teto próprio, o dobro), os demais incisos e
outras leis (emergência, licitação deserta, agricultura familiar via PNAE —
dispensa pela natureza do objeto, **sem** teto contra o qual comparar).
Um indicador de conformidade que filtra por modalidade acusa como
irregular exatamente a compra grande e legítima. Classifique pelo
dispositivo invocado, nunca pelo rótulo — e valide contra o acervo real:
fixture de teste nasce com o amparo que o autor imaginou.

### Falha ≠ ausência (o motor já protege; não desfaça)

429, 5xx, timeout, corpo ilegível, página vazia no meio de uma listagem —
o motor trata todos como falha e levanta `PncpErro`, nunca como "não tem
dado". Desde 1.15.2 isso inclui a resposta acima de 64 MiB (sem repetir) e o JSON aninhado
demais para o interpretador. Do seu lado, o equivalente: não avance marca d'água sobre falha
parcial, não carimbe uma contratação como concluída depois de
`ItensIndisponiveis`, e não use `None` de `resultado_do_item` como prova
de que não há resultado se a chamada falhou antes.

### 404 em registro único é zona cinzenta

`consultar_orgao`, `consultar_contratacao` e `resultado_do_item` devolvem `None` em 404 — para
esses endpoints o portal usa 404 como "não existe". Mas um 404 sob carga
existe (é por isso que as listagens o retentam). Não grave esse `None`
como verdade eterna: um órgão ou uma contratação "inexistente", ou um item "sem resultado"
merecem nova consulta na próxima sincronização, não um carimbo
definitivo.

### Prorrogação de ata não é termo aditivo

Contrato prorrogado ganha um termo aditivo, e a vigência efetiva se lê
nos termos (`termos_aditivos`). Ata **não**: o PNCP não tem "termo de
ata". A prorrogação do art. 84 da Lei 14.133 entra como **retificação do
próprio registro** — `vigenciaFim` é sobrescrito no lugar. Verificado no
portal: numa semana de atas atualizadas, cerca de metade das lidas tinha
essa assinatura (alterada mais de 200 dias depois de publicada, vigência
acima de 1 ano).

O que isso implica para quem monta radar de vencimento:

- **O dado chega sozinho.** A ata retificada volta em `atas()` com
  `data_atualizacao` nova e o `vigencia_fim` já estendido. Se o seu acervo
  não tem nenhuma ata acima de 1 ano, o mais provável é que ninguém ali
  tenha prorrogado — não que o dado esteja escondido.
- **A vigência original se perde na fonte.** O portal não guarda o valor
  anterior. Se você precisa saber "foi prorrogada, e de quanto", guarde o
  `vigencia_fim` antigo antes de sobrescrever no upsert.
- **`data_atualizacao` sozinha não prova prorrogação.** Ata publicada com
  atraso tem `dataAtualizacao` igual a `dataPublicacaoPncp`; e retificação
  pode ser de outro campo. O sinal confiável é o `vigencia_fim` mudar
  entre duas coletas.
- **O histórico diz que houve e quando, não o quê.** Existe
  `api/pncp .../atas/{n}/historico`, com eventos `Retificação / Ata`, data
  e justificativa — texto livre, quase sempre genérico ("Retificação de
  Ata", "Ajuste na ata"). Nenhum campo traz a vigência de antes.
- **Os dois hosts nomeiam o campo diferente:** `vigenciaFim` em
  `api/consulta`, `dataVigenciaFim` em `api/pncp`. `Ata.vigencia_inicio` e
  `Ata.vigencia_fim` leem as duas grafias.

Com as properties de `Ata` dá pra montar o radar sem ir ao `.raw`:

```python
from datetime import date

for ata in motor.atas(cnpj, inicio, fim):
    if ata.cancelado:
        continue
    antigo = buscar_vigencia_fim_gravada(ata.numero_controle)   # seu banco
    if antigo and ata.vigencia_fim[:10] > antigo[:10]:
        registrar_prorrogacao(ata.numero_controle, de=antigo, para=ata.vigencia_fim)
    dias = (date.fromisoformat(ata.vigencia_fim[:10])
            - date.fromisoformat(ata.vigencia_inicio[:10])).days
    if not 1 <= dias <= 800:
        continue        # vigência de digitação (ano 2194, 10 anos): fora do radar
    gravar(ata)         # o upsert sobrescreve vigencia_fim — por isso o "antigo" vem antes
```
- Atas nascem com vigência absurda por erro de digitação (ano 2194, 10
  anos). Filtre por faixa plausível antes de tratar como prorrogada.

### Plataforma não é fonte, nem lugar da disputa

`Contratacao.plataforma` é o sistema que **publicou** a contratação no
PNCP — "Compras.gov.br", ou o nome da empresa integradora de um portal
privado. Os nomes não são padronizados entre integradoras; agrupar
exige um de-para do seu lado. E publicar não prova onde a disputa
correu: a tela não deve afirmar "a disputa foi na plataforma X" só com
esse campo.

`Contratacao.fontes_orcamentarias` é outra coisa: a **origem do
dinheiro** ("Municipal", "Estadual", "Federal"), em lista — uma compra
pode ter mais de uma, e contratação antiga costuma vir sem nenhuma. É o
campo que mostra quanto do que um município compra vem de repasse.

`Item.tipo_beneficio` diz o benefício ME/EPP **previsto** no item
("Participação exclusiva para ME/EPP", "Sem benefício") — é ele que diz
se o item era exclusivo. `Resultado.beneficio_me_epp` é só o indicador
`aplicacaoBeneficioMeEpp` do portal e **não** substitui o anterior: num
item exclusivo vencido por uma ME, o portal mandou `False`. Não conte
"compras com benefício ME/EPP" por ele. `Item.situacao` traz o item
deserto ou fracassado declarado — melhor do que inferir pela falta de
resultado.

Município do fornecedor **não vem** na leitura da API: existe só no
formulário de envio do órgão. Para tê-lo, cruze o CNPJ com outra base.

### Volume se lê no envelope

Pra saber quantos registros uma consulta tem, use `contar_contratacoes`
(lê `totalRegistros`), nunca pagine tudo pra contar — em município grande
isso não termina, e o rate-limit do portal chega antes.

---

## Diagnóstico ao vivo

```bash
python -m motor_pncp <ibge> [--dias N] [--itens N] [--silencioso]
```

Roda cada fase do motor contra o PNCP **real**, num município, numa
janela curta (default 90 dias), e imprime o que respondeu e o que não,
com tempo por fase. Não grava nada. Sai com código 1 se alguma fase
falhou — dá pra usar em script. A fase `modalidades` (desde 1.12.0) também reprova quando `MODALIDADES` diverge da tabela viva do PNCP: aí não é o portal que caiu, é o motor que ficou para trás.

Existe pra uma pergunta só, a que toda sessão de integração vai fazer:
**"o motor quebrou ou o portal caiu?"** Os testes com mock provam a
lógica; só uma chamada real prova que o envelope ainda se chama
`totalPaginas`, que o endpoint de itens ainda devolve array puro, que
204 ainda vem como 204.

O resumo separa por host, porque eles caem independentemente:

| Host | Fases | 2026-09-06 | 2026-09-07 | 2026-09-08 | 2026-09-19 | 2026-12-08 | 2026-12-09 | 2026-12-08 | 2026-12-09 |
|---|---|---|---|---|---|---|---|---|---|
| `api/consulta` | `sonda`, `contar_contratacoes`, `contratacoes`, `contratos`, `atas`, `pca`, `consultar_contratacao` (desde 1.16.0) | 5/5 ok | 6/6 ok — 649 contratações em várias páginas, `contar` = baixadas | 6/6 ok (v1.1.0, 1.1.1 e 1.2.0) — portal caiu à tarde (504/503/timeout por ~3h) e cada smoke precisou de 2ª rodada | ok (v1.3.0) — 175 contratações em 34 s, sequencial; com falha provocada, repescagem + `refazer` fecharam os mesmos 175. Em 18/09 (v1.2.1) este host esteve em timeout o dia todo | 5/6 ok (v1.10.1) — `contratos` com HTTP 500 sustentado do PNCP (externo, `atas` e `pca` ok); `contar` 23 = baixadas | 6/6 ok (v1.11.0, v1.12.0, v1.13.0, v1.13.1 e v1.14.0, e v1.14.1, v1.15.0, v1.15.1 e v1.15.2 na mesma data; a 1.15.3 em 19/12/2026, conferindo o certificado pelo nome `www`; a 1.16.0 em 20/12/2026, a 1.17.0 em 21/12/2026, a 1.17.1, a 1.17.2 e a 1.17.3 em 22/12/2026, 7/7; a 1.17.4 em 23/12/2026, 7/7 em 20 dias, com o portal lento (2 divisões de janela em `contratos`), e à parte a releitura forçada em São José do Rio Preto: os mesmos 154 registros da leitura normal; a 1.18.0 em 23/12/2026, 7/7 em 20 dias, testada logo depois de publicada: a mesma releitura forçada deu os mesmos 154 registros, e uma lista de atas com o total aumentado de propósito saiu como `ListaIncompleta` e o `refazer` trouxe as 5; a 1.19.0 em 23/12/2026, 7/7 em 20 dias, e à parte a [reserva do PCA](#dia-que-o-portal-não-consegue-responder), as duas repetidas na 1.19.1, no mesmo dia; a 1.14.0 em 17/12/2026 com 2 divisões de janela em `contratos`: 362 registros) — `contar` 23 = baixadas; `contratos` voltou (362); método `contratacoes_da_uf` conferido à parte (SP, 14–20: 10 registros) |
| `api/pncp` | `consultar_orgao`, `modalidades_ativas`, `itens_e_resultados` (itens, resultados, termos) | 0/2 — HTTP 503 sustentado há >24h | 2/2 ok | 2/2 ok | ok em 18/09 (órgão e itens com o caminho escapado; entrada hostil volta 400) | 2/2 ok | 3/3 ok (v1.12.0, v1.13.0, v1.13.1, v1.14.0, v1.14.1, v1.15.0, v1.15.1, v1.15.2, v1.15.3, v1.16.0, v1.17.0, v1.17.1, v1.17.2, v1.17.3, v1.17.4, v1.18.0, v1.19.0 e v1.19.1, com a fase `modalidades`: 20 iguais) |
| Banco Central | `ipca` | ok | ok | ok | ok | ok | ok |

`termos_aditivos` também não faz parte do diagnóstico do CLI: na 1.17.1 foi
conferido à parte em 22/12/2026, em contratos de 24, 22 e 18 termos (lista
completa em uma chamada) e com a primeira lista cortada de propósito em 5 (a
página trouxe os 24).

Desde a 1.17.0, `igpm` e `incc_m` não fazem parte do diagnóstico do CLI: foram
conferidas à parte em 21/12/2026 contra o Banco Central (3 competências cada).

Leitura do dia 06: motor íntegro, portal parcialmente fora — sem código
de retry/timeout que extraia dado de um endpoint que não responde;
parar e esperar. Leitura do dia 07: portal de pé, todas as fases
validadas contra resposta real (envelope traz `paginasRestantes`,
`totalPaginas`, `totalRegistros`, `numeroPagina`, `empty`). `--silencioso`
desliga o beacon de progresso (stderr) quando só o resumo interessa.

Rodando de dentro do repositório do motor, use `PYTHONPATH=src` — uma
cópia do pacote instalada por tag no site-packages ganha do `src/` na
resolução de import, e o diagnóstico rodaria a versão errada sem avisar
(o cabeçalho mostra a versão; confira).
