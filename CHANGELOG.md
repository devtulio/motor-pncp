# Changelog

Formato baseado em [Keep a Changelog](https://keepachangelog.com/pt-BR/1.0.0/).

## [1.19.1] — 2026-12-23

### Fixed
- `pca`, rota de reserva: o «não há plano» de cada ano valia na primeira resposta;
  vindo por engano num ano só, os planos dele faltariam sem aviso. Agora é
  perguntado de novo no fim (8 pedidos a mais, em geral) e, se não se confirmar, a
  reserva não vale. Reproduzido em teste; não observado no portal.
- `pca`, rota de reserva: um plano com data de atualização fora do formato era
  ignorado sem aviso; agora invalida a reserva, e a consulta segue como antes. Não
  observado no portal.

## [1.19.0] — 2026-12-23

### Added
- `pca`: quando um único dia estoura o tempo do servidor, os planos atualizados
  nesse dia são buscados na API de Integração (lista de planos do órgão e itens
  de cada um, com a quantidade conferida) e entregues no mesmo formato. Até a
  1.18.0 o dia ficava em `consultas_falhas`. Medido em 23/12/2026: um dia que falhou
  em 11 tentativas veio inteiro em 48 s (5 planos, 1.981 itens). Se a outra rota não servir,
  seguem as tentativas e o erro de antes, com alguns pedidos a mais. `Config(dividir_janelas=False)` desliga.

### Changed
- `consulta_fim`: `paginas` conta também as da rota de reserva do PCA.

## [1.18.0] — 2026-12-23

Publicada sem o teste contra o portal real que costuma preceder cada versão:
conferida por testes automáticos e simulação. O teste foi feito logo depois, no
mesmo dia, e passou (resultado no MANUAL, em «Diagnóstico ao vivo»).

### Added
- `ListaIncompleta`, subclasse de `PncpErro`: o portal respondeu, mas a lista não
  fecha com o total anunciado, ou trouxe uma página vazia no meio (até a 1.17.4,
  `PncpErro` nos dois casos, com os mesmos textos). Quem captura `PncpErro` não precisa mudar nada. O
  erro final da fase só tem esse tipo se todas as falhas que sobraram forem dele.

### Fixed
- Fases em lote: uma lista que não fecha contava no disjuntor como portal sem
  resposta. Várias seguidas, por mais de 10 minutos, paravam a fase com o motivo
  errado («sem nenhuma resposta boa»). Agora ela segue em `consultas_falhas`, mas
  o disjuntor a ignora: sozinha não para a fase, nem impede que outras falhas a
  parem. Reproduzido em teste; não observado no portal. Efeito para
  quem usa: com muitas listas assim, a fase vai até o fim em vez de parar cedo.
- A mensagem do erro final trazia a primeira falha da fase, mesmo que essa
  consulta já tivesse sido recuperada. Agora traz a de uma consulta que sobrou
  ou, se o disjuntor parou a fase, a falha que o disparou.
- `consulta_fim`: `paginas` não contava as páginas da rota de itens, usada para
  completar um plano do PCA; `tentativas` já contava.

## [1.17.4] — 2026-12-23

### Fixed
- Contratações e contratos em lote: na releitura da última página para a
  primeira, a lista era conferida contra o último `totalRegistros` recebido. Se
  o portal misturasse versões da lista (visto em 22/12/2026: 1.100 numa página e
  1.070 nas outras) e a última resposta viesse da mais velha, a lista passava por
  completa com registro faltando. Agora, se o total subiu em algum momento da
  consulta, vale o maior total da releitura; se só caiu (registros saindo da
  janela), segue valendo o último. Reproduzido com páginas reais e uma resposta
  final montada; não observado no portal. Atas e PCA não usavam essa releitura.
  Efeito para quem usa: uma lista em que entram e saem registros durante a mesma
  leitura, ou em que uma página venha atrasada, pode falhar com `PncpErro` e ir
  para `consultas_falhas`. Os casos que ainda passam sem aviso estão no MANUAL,
  em «Lista que muda durante a leitura».

## [1.17.3] — 2026-12-22

### Fixed
- `pca`: em plano com mais de uma página, o portal repete itens entre as
  páginas e omite outros, sempre do mesmo jeito (num município, 3.057 de 11.861
  fora). Até a 1.17.1 o plano saía incompleto sem aviso; na 1.17.2 a consulta
  falhava. Agora o plano com repetidos é buscado inteiro na API de Integração e
  sai num registro só, com os mesmos nomes de campo; se não der para completar,
  `PncpErro`.
- `pca`: o portal não inclui o último dia do período (`dataFim`) nesta rota. Um
  plano atualizado nesse dia, na emenda de duas janelas ou no corte de uma janela
  dividida por estouro de tempo ficava de fora sem aviso, em todas as versões
  anteriores. O motor agora pede o dia seguinte. As outras rotas incluem o
  último dia e não mudam.

**Quem guardou PCA com versão anterior deve reler a janela inteira uma vez:**
pelos dois defeitos, podem faltar itens de um plano ou planos inteiros.

## [1.17.2] — 2026-12-22

### Fixed
- Listas em lote (contratações, contratos, atas, PCA): se o portal mudava a
  lista entre uma página e outra, um registro podia ser pulado e a consulta
  era dada como completa. Agora a lista é conferida contra o `totalRegistros`
  e, se não conferir, relida (da última página para a primeira onde a ordem é
  crescente; na ordem normal em atas e PCA). Se ainda faltar, `PncpErro`, com
  a consulta em `consultas_falhas`. Lista parada não custa requisição a mais.
  Provado em simulação; nenhuma perda real foi observada.
- Um portal que prometesse sempre mais uma página prendia a leitura para
  sempre; agora há um teto de consultas por lista.
- `termos_aditivos`: 404 ao buscar uma página complementar não descarta mais a
  lista que já tinha vindo; entrega-a com o `WARNING` de lista incompleta.

## [1.17.1] — 2026-12-22

### Fixed
- `termos_aditivos`: a rota de termos pagina, e o motor não conferia a lista
  contra a quantidade anunciada pelo portal. Agora, se vier menos, busca as
  páginas; se ainda faltar, entrega o que veio e registra um `WARNING`.
  Nenhum corte foi observado (até 24 termos por contrato, a lista veio
  inteira): é proteção, sem requisição a mais no caso comum.

## [1.17.0] — 2026-12-21

### Added
- `igpm(inicio=None)` (IGP-M, FGV, SGS 189) e `incc_m(inicio=None)` (INCC-M,
  FGV, SGS 7456): variação mensal no mesmo formato e com a mesma regra de
  `inicio` incremental do `ipca`, pelo cliente próprio do Banco Central.
  Ambos foram conferidos pelos acumulados anuais contra números de
  memória (IGP-M) ou da imprensa (INCC-M); o nome oficial das séries não
  foi lido no site do Banco Central. A docstring e o MANUAL dizem o grau de
  cada conferência. O INCC-DI (SGS 192) não foi incluído.

## [1.16.0] — 2026-12-20

### Added
- `Motor.consultar_contratacao(cnpj, ano, sequencial)`: uma `Contratacao`
  pela rota de Consulta, sem baixar a janela; `None` se o portal não a tem (404: sob carga pode ser passageiro, não grave
  como definitivo).

## [1.15.3] — 2026-12-19

### Fixed
- Em 19/12/2026 o certificado de `pncp.gov.br` passou a listar só
  `www.pncp.gov.br`, e toda consulta falhava. Quando a conferência normal
  acusa **nome que não confere** nesse host, o motor reconecta conferindo o
  nome `www.pncp.gov.br` (mesmo servidor, verificação completa: emissor,
  validade e nome). O endereço chamado não muda, e a conferência normal vem
  sempre primeiro: corrigido o certificado, o desvio deixa de ser usado.
  Certificado vencido, de emissor desconhecido ou de outro host continua
  recusado.

## [1.15.2] — 2026-12-17

### Fixed
- Achados da auditoria de segurança e desempenho da 1.15.1
  (`docs/auditoria/2026-12-17_seguranca_desempenho.md`):
  - o arquivo de ritmo (`ritmo-*.lock`) era lido sem teto: um bloqueio ou
    horário de última requisição no futuro (relógio adiantado depois
    corrigido, arquivo corrompido ou escrito por outro usuário) fazia todo
    processo que divide a pasta esperar o desvio inteiro, com a trava
    segurada, e valor `inf` derrubava a coleta com `OverflowError`. Agora a
    espera é contida em 15 min (ou no maior entre `bloqueio_429` e
    `retry_after_teto`, se a configuração pedir mais), e valor não finito vale 0;
  - a resposta é lida em blocos até 64 MiB (acima disso, `PncpErro` na hora,
    sem repetir) e o corpo de um erro HTTP, só até 8 KiB; corpo cortado antes
    do `Content-Length` continua levantando falha (e repetindo), nunca
    «sem dados»;
  - JSON aninhado a ponto de estourar a recursão (`RecursionError`) deixou de
    escapar para o consumidor: é tratado como resposta ilegível.

## [1.15.1] — 2026-12-17

### Fixed
- A requisição que estoura o tempo e vira divisão de janela não deixava
  nenhuma linha no log do `motor_pncp` (o prazo de leitura esgotado levantava
  `EstouroDeTempo` antes de qualquer registro), quebrando o contrato de uma
  linha por requisição (1.8.2): quem mede o PNCP pelo log não via os
  timeouts. Agora há um `WARNING` por requisição no padrão das linhas de
  tentativas esgotadas. O `WARNING` do 500 lento também passou a dizer
  «após N tentativa(s)». Achado pelo consumidor na revisão do lote dele.

## [1.15.0] — 2026-12-17

### Added
- `consulta_fim` ganhou `feitas`: quantas consultas da fase já terminaram
  (o «n» de «n/total»). Desde a 1.14.0 o `indice` também numera as metades de
  uma janela dividida e passa de `total`, o que fazia o consumidor mostrar
  «26/16»; `feitas` é a posição certa. Pedido do consumidor.

## [1.14.1] — 2026-12-17

### Fixed
- `EstouroDeTempo` não chegava ao consumidor na 1.14.0: a janela de 1 dia
  (que não se divide) esgotava a escada de prazos e saía como `PncpErro`
  genérico, e o erro final `EstouroDeTempo` descrito na 1.14.0 nunca era
  levantado. Agora, nas rotas `/atualizacao` por CNPJ, o 500 lento ou o prazo
  de leitura esgotado da janela de 1 dia saem como `EstouroDeTempo` depois de
  gastas as tentativas (a escada de prazos segue a mesma). Outras rotas, 500
  rápido e tempo esgotado ao conectar continuam `PncpErro`. A classe
  descreve a ÚLTIMA tentativa (500 lento seguido de 500 rápido no fim sai
  `PncpErro`). Achado pelo
  consumidor ao ler a 1.14.0.

## [1.14.0] — 2026-12-17

### Added
- Divisão adaptativa de janela em `contratos`, `atas` e `pca`
  (`/atualizacao` por CNPJ): HTTP 500 que demora `Config.corte_lento_s`
  (45 s) ou mais, ou tempo de espera esgotado, levanta o novo
  `EstouroDeTempo` (subclasse de `PncpErro`) sem repetir a chamada, e o
  `Motor` troca a consulta por duas metades da janela, até 1 dia. Evento
  `janela_dividida`. `Config.dividir_janelas` (padrão `True`) e
  `Config.corte_lento_s`. Se só sobrarem janelas de 1 dia estouradas, o
  erro final é `EstouroDeTempo`. Só divide janela de mais de 1 dia, e só o
  prazo de leitura esgotado (tempo esgotado ao conectar é rede e segue o
  retry). Cada divisão conta no disjuntor; `Motor.refazer` também divide; o
  evento `consulta_fim` ganhou o campo `dividida`.

### Changed
- O 500 lento dessas três rotas, em janela de mais de 1 dia, deixa de gastar
  as 5 tentativas (~4 min de servidor por janela, sem aproveitamento: a resposta de erro não é
  cacheada pelo PNCP). Medido em 17/12/2026: 12 de 12 respostas 500 em
  50,4–53,1 s, tempo independente do nº de registros e do porte do órgão.

## [1.13.1] — 2026-12-14

### Fixed
- A espera da manutenção (4h–5h, `esperar_manutencao`) valia para todo host:
  `ipca()` (Banco Central, que não está em manutenção) também dormia até as
  5h. Agora só as requisições ao PNCP esperam.
- O relógio do disjuntor não descontava a espera: às 5h os 600 s sem sucesso
  já tinham vencido e 5 falhas seguidas derrubavam a fase de uma vez, com
  `mudo_min` dizendo «60 min sem resposta boa» sem que nada tivesse sido
  perguntado. A espera da manutenção deixa de contar como tempo sem sucesso.
  (Achados na revisão do EX, 14/12/2026.)

## [1.13.0] — 2026-12-14

### Added
- `Config.esperar_manutencao` (padrão `True`): entre 4h e 5h, horário de
  Brasília, o PNCP está em manutenção (resposta oficial do MGI ao pedido de
  acesso à informação, SEI 66339129). O motor dorme até as 5h antes de cada
  requisição com pacing, avisa no `progresso` e emite o evento `manutencao`
  (`espera_s`), em vez de gastar tentativas e registrar falha. `sonda()` não
  espera. Pedido do EX.

### Changed
- Docstrings de `intervalo_consulta` e `bloqueio_429` citam a fonte oficial
  (SEI 66339129, 10/12/2026), que confirma o mapa de limites de 24/11/2026.

## [1.12.0] — 2026-12-09

### Added
- `Motor.modalidades_ativas()`: tabela viva de modalidades do PNCP
  (`/v1/modalidades`, só as ativas). O diagnóstico `python -m motor_pncp`
  ganhou a fase "modalidades" (host `api/pncp`) que compara a tabela com
  `MODALIDADES`; divergência reprova (código de saída 1). Fecha o buraco que
  a 1.10.1 corrigiu à mão: lista de domínio fixa que desatualiza em silêncio.
- `tests/test_documentacao.py`: guarda que falha se método público, campo de
  `Config`, export, argumento do CLI ou versão faltarem no MANUAL, README ou
  CHANGELOG.

## [1.11.0] — 2026-12-09

### Added
- `modalidades=None` em `contratacoes` e `contratacoes_do_orgao`: lista de
  códigos de `MODALIDADES` que restringe o laço (`None` = as 20). Código
  inválido ou lista vazia levanta `ValueError`. Permite reler só as 14–20
  sem refazer as 20 (pedido do EX).
- `Motor.contratacoes_da_uf(uf, inicio, fim, modalidades=None)`: contratações
  de uma UF inteira pela rota de atualização com `uf` (sem loop por
  município; marca d'água incremental vale). Conferido ao vivo em 09/12/2026:
  SP, modalidades 14–20, totais iguais aos da rota de publicação.

## [1.10.1] — 2026-12-08

### Fixed
- `MODALIDADES` tinha só as 13 da Lei 14.133; o PNCP tem 20 ativas
  (14 Inaplicabilidade da licitação, 15 Chamada pública, 16–19 concorrência
  e pregão internacionais, 20 Diálogo competitivo internacional).
  `contratacoes` e `contratacoes_do_orgao` nunca pediam as 7 que faltavam:
  o que foi publicado nelas não chegava, sem erro (ausência silenciosa).
  Conferido ao vivo em 08/12/2026: a API de consulta devolve a 15 e a 16.
  Quem consome deve reler o histórico para recuperar o que ficou de fora.
  Custo: 7 consultas a mais por janela e município.

## [1.10.0] — 2026-12-07

### Added
- `Motor(evento=fn)`: eventos estruturados `consulta_fim`, `tentativa`,
  `recuperado`, `repescagem` e `disjuntor`, fora do agrupamento de avisos
  (ver MANUAL, "Eventos estruturados"). Exceção no callback é logada e
  ignorada. Pedido do Licitarium EX (auditoria do log do sync, 07/12/2026).
- `Cliente.baixar(..., com_medida=True)`: 4º item com `paginas`,
  `tentativas` e `duracao_s` da consulta.

### Changed
- Texto do `progresso` no fim de consulta: sem a reticência (parecia
  início) e com ` — falhou: <erro>` quando a consulta falhou. O `(N/M)`
  não mudou.
- Aviso de retry termina em ` · tentativa N de M`.

## [1.9.0] — 2026-11-24

### Added
- `data_atualizacao_global` em `Contratacao`, `Contrato` e `Ata`
  (`dataAtualizacaoGlobal`) e em `PlanoPca` (`dataAtualizacaoGlobalPCA`).
  Segundo o PNCP, a global muda também quando itens, resultados ou
  documentos mudam; `data_atualizacao` é só a do próprio registro.
  A docstring de `itens_e_resultados` orienta a decidir pela global.

### Fixed
- `PlanoPca.data_atualizacao` devolvia `None` sempre: o envelope do plano
  não traz `dataAtualizacao`. Agora cai para `dataAtualizacaoGlobalPCA`.

## [1.8.2] — 2026-10-28

### Fixed
- As linhas `WARNING` de tentativas esgotadas (`HTTP %d`, rede, resposta
  ilegível, 404 persistente) ainda traziam só o caminho; agora trazem
  host e caminho, como as de `GET`, `retry` e 429 desde a 1.8.1.
- Resposta 204/404 "sem registros" (e o 404 de itens indisponíveis)
  voltava sem nenhuma linha de log, e essa chamada sumia de quem conta
  requisições pelo log. Agora gera uma linha `DEBUG` `GET ... status=404`.

## [1.8.1] — 2026-10-27

### Fixed
- As linhas de log de requisição (`GET`, `retry` e `HTTP 429`) traziam só
  o caminho, sem o host, e Consulta e Integração ficavam indistinguíveis
  no log, embora tenham limites diferentes. Agora trazem host e caminho
  (`pncp.gov.br/api/consulta/v1/...`). Quem filtrava o log por caminho
  puro precisa ajustar o filtro; o texto do log não é contrato.

## [1.8.0] — 2026-10-27

O PNCP respondeu a um chamado com os limites de requisição, por IP de
origem: na API de Consulta, até 5 requisições a cada 15 s na classe mais
restrita (bloqueio de 40 s); na de Integração, 150 a cada 10 s. Pediu
chamadas em sequência, sem paralelismo, com mais de 1 s entre elas, e
parar no 429 em vez de retentar. O motor não cumpria quatro desses pontos.

### Added
- **Ritmo entre processos** (`Config.ritmo_compartilhado`, padrão
  `True`; `Config.pasta_ritmo`): intervalo e bloqueio do 429 guardados num
  arquivo por host em `~/.motor_pncp/`, travado pelo sistema operacional —
  dois processos na mesma máquina não somam mais requisições sem se ver.
  Sem permissão no disco, volta ao ritmo do processo e avisa no log.
- `Config.intervalo_consulta` (3 s) e `Config.bloqueio_429` (40 s).
- `PncpErro.support_id`: o número da página de erro do 429, também na
  mensagem e no log — é o que o suporte do PNCP pede.

### Changed
- Padrões: `conexoes_paralelas` 4 → **1**; `intervalo_min` 0,5 → **1,1 s**
  (agora vale para todo host exceto a Consulta); `repescagem_pausa`
  30 → **45 s**.
- Intervalo contado **por host**: Consulta e Integração não esperam uma
  pela outra.
- 429 sem `Retry-After`: espera o bloqueio inteiro (40 s) e tenta uma vez
  só; antes eram 2,5 a 5 s × tentativa, até 5 tentativas, dentro do
  bloqueio.
- O custo é tempo: uma chamada à Consulta a cada 3 s, em vez de 0,5 s.

### Fixed
- Com `conexoes_paralelas=1`, o paralelismo adaptativo **subia para 2**
  quando o portal começava a recusar — o degrau intermediário era fixo.
  Agora nunca passa do teto configurado.
- `Config` recusa `conexoes_paralelas < 1` e intervalos negativos.

## [1.7.0] — 2026-10-22

Um consumidor vai observar órgãos específicos fora do seu acervo
municipal, começando por um tribunal de contas estadual. Até aqui só
havia `contratacoes(codigo_ibge, ...)`: trazer a capital inteira para
filtrar um CNPJ não faz sentido. Contratos, atas, PCA e itens já eram por
CNPJ e servem como estão.

### Added
- `Motor.contratacoes_do_orgao(cnpj, inicio, fim)`: contratações de um
  órgão, 13 modalidades × janelas de até 364 dias, mesma resiliência e
  mesmo erro de `contratacoes` (repescagem, `consultas_falhas`,
  `refazer`). Usa `/v1/contratacoes/publicacao`: a rota de atualização
  declara o filtro `cnpj`, mas com ele responde HTTP 500 ou não responde
  (medido em dois dias). A janela é da data de publicação — o consumidor
  deve reler a janela inteira a cada sincronização, não usar marca
  d'água incremental.
- `Motor.contar_contratacoes_do_orgao(cnpj, inicio, fim)`: total pelo
  envelope, sem baixar nada.

### Changed
- `contar_contratacoes` passa a usar um contador interno comum com o
  novo método. Mesma rota, mesmos parâmetros e mesmo retorno.

## [1.6.0] — 2026-10-02

Uma verificação da API de consulta (motivada por notícia, ainda sem
confirmação oficial, de filtros novos na busca do portal) mostrou que
nenhum campo novo entrou nos envelopes de contratação, item e resultado
— mas que vários campos úteis já vinham e só estavam no `.raw`. Esta
versão dá property de leitura a onze deles.

### Added
- `Contratacao.plataforma` (`usuarioNome`), `link_sistema_origem`,
  `fontes_orcamentarias` (lista de nomes) e `modo_disputa`.
- `Item.situacao` (deserto, fracassado, homologado…), `tipo_beneficio`
  (ME/EPP previsto) e `criterio_julgamento`.
- `Resultado.situacao`, `porte_fornecedor`, `natureza_juridica` e
  `beneficio_me_epp` (o indicador `aplicacaoBeneficioMeEpp`, sempre
  bool). Não indica exclusividade: num item exclusivo para ME/EPP vencido
  por uma ME o portal manda `False`; exclusividade é `Item.tipo_beneficio`.
- MANUAL § "Plataforma não é fonte, nem lugar da disputa".

### Fixed (testes; sem efeito na API)
- O teste do diagnóstico ao vivo (`python -m motor_pncp`) batia no Banco
  Central de verdade desde a 1.2.0, quando `ipca` virou função de módulo
  e o falso do teste deixou de ser usado — falhava sempre que o BCB não
  respondia. Agora o `ipca` também é falso no teste.

## [1.5.0] — 2026-09-21

Um consumidor monta radar de vencimento pela vigência, e ata prorrogada
aparecia como vencida. A sondagem (abaixo) mostrou que o dado já chega
por `atas()`; o que faltava era o tipo `Ata` expor o suficiente pra usar
sem ir ao `.raw`.

### Added
- `Ata.vigencia_inicio`, `Ata.data_publicacao`, `Ata.cancelado` e
  `Ata.data_cancelamento`.

### Changed
- `Ata.vigencia_inicio` e `Ata.vigencia_fim` leem as duas grafias do
  portal: `vigenciaFim` (api/consulta) e `dataVigenciaFim` (api/pncp, o
  registro individual). Para o que `Motor.atas()` devolve, nada muda.

### Added (testes e documentação; sem efeito na API)
- Sondagem de como a prorrogação de ata aparece no PNCP, a pedido de um
  consumidor cujo radar de vencimento mostrava ata prorrogada como
  vencida. Conclusão: não existe termo aditivo de ata; a prorrogação é
  retificação do próprio registro, com `vigenciaFim` sobrescrito, e já
  chega por `atas()`. Três envelopes reais de uma ata prorrogada em
  `tests/fixtures/ata_prorrogada_*.json`, `tests/test_ata_prorrogada.py`
  travando os fatos, e MANUAL § "Prorrogação de ata não é termo aditivo".

## [1.4.0] — 2026-09-21

Medido em um consumidor em produção: `itens_e_resultados` só avisava
progresso uma vez por contratação. Dentro dela o motor lista os itens e
busca o resultado de cada item homologado, uma chamada por item, e o
registro só é gerado depois de todos. Com o portal degradado (~5 s por
chamada), uma compra com centenas de itens deixou a coleta 1h25 parada em
"contratação 1 de N": processo vivo, requisições saindo, nenhuma gravação
— indistinguível de travamento. A única via de enxergar era o logger de
diagnóstico, que não é contrato.

### Added
- `itens_e_resultados(..., on_item=None)`: `on_item(contratacao, feitos,
  total)` dá o progresso dentro de uma contratação. `total` é quantos
  resultados serão buscados nela (itens com `temResultado`, depois do
  filtro `pendente`). Chamado com `feitos=0` logo depois da listagem e de
  novo a cada resultado que chega; contratação sem resultado a buscar
  recebe uma chamada `(0, 0)`. Exceção dentro dele não derruba a coleta,
  exceto `SyncCancelado`. É chamado sempre da thread que itera o gerador,
  nunca das threads do pool. Sem o parâmetro, comportamento idêntico ao
  da 1.3.0.

### Added (testes; sem efeito na API)
- `tests/fixtures/termos.json` e `termos_quantidade.json`: envelopes reais
  de termo aditivo, a última fixture que faltava. O teste correspondente
  deixou de pular. Confirma no dado real que `termos/quantidade` devolve
  um inteiro puro (não um objeto) e que `TermoAditivo` lê todos os campos.

## [1.3.0] — 2026-09-19

Pedido de um consumidor, medido no histórico de sincronização dele: de
102 erros de fase, em 40 falhou **1 consulta de 26** e em 25 falharam
**2 de 26** — quase todos HTTP 429 do WAF do portal, que libera sozinho
em ~15 s. O erro dizia *quantas* consultas falharam, não *quais*; a
única saída era refazer a janela inteira.

### Added
- **Repescagem:** as fases em lote (`contratacoes`, `contratos`, `atas`,
  `pca`) repetem sozinhas, uma vez, as consultas que falharam, depois de
  `Config.repescagem_pausa` segundos (default 30). É retry de
  transporte: a lista de consultas é a mesma, nada é inferido, e uma
  coleta sem falha não espera nada.
- `PncpErro.consultas_falhas`: lista de `(rótulo, params)` que falharam
  ou nem foram tentadas (quando o disjuntor para cedo). Vazia em erros
  que não vêm de fase em lote.
- `Motor.refazer(erro)`: gera os registros tipados só das consultas em
  `erro.consultas_falhas`. Se algo seguir falhando, levanta outro
  `PncpErro` com o que sobrou.
- `Config.repescagem_pausa`.

### Changed
- Mensagem do erro de fase: "N de M consultas falharam (mesmo depois de
  repetidas)" e, no disjuntor, "N consultas por fazer". Texto de
  mensagem não é contrato (RELEASING §1).

## [1.2.1] — 2026-09-18

Checagem de vulnerabilidade do repositório. Resultado: `pip-audit` sem
achados no ambiente de desenvolvimento (o pacote não tem dependência de
execução), `bandit` limpo, nenhum segredo no histórico, nenhuma chamada
perigosa (`eval`/`exec`/`pickle`/`subprocess`/TLS desligado) em `src/`.

### Security
- O caminho da URL passa a ser escapado (`urllib.parse.quote`, mantendo
  `/`): um `cnpj`/`sequencial` com `?`, `#` ou espaço não reescreve mais
  a requisição. Host fixo, sem SSRF — endurecimento de entrada. Chamadas
  com valores válidos ficam idênticas.

### Added (CI; sem efeito na API)
- Job `pip-audit` no CI (a cada push e semanalmente) e
  `.github/dependabot.yml` para as GitHub Actions e o ferramental `dev`.

## [1.2.0] — 2026-09-08

Fecha os itens de design da revisão contra a literatura.

### Added
- `motor_pncp.ipca(inicio=None, *, config=..., user_agent=...)`: função
  de módulo com cliente próprio — falha do BCB não conta mais como
  bloqueio do PNCP no paralelismo da coleta.
- `py.typed` (PEP 561) e anotações de retorno em todos os métodos
  públicos do `Motor`, helpers de `dominio` e properties dos tipos:
  consumidor passa a type-checkar o que o motor devolve.
- MANUAL: "o disjuntor não é um circuit breaker" (e a limitação de
  histerese do paralelismo adaptativo), "404 em registro único é zona
  cinzenta".

### Deprecated
- `Motor.ipca()`: emite `DeprecationWarning`, delega para a função nova.
  Remoção em 2.0.0.

## [1.1.1] — 2026-09-08

### Fixed
- `itens_da_compra`: contratação com múltiplo exato de 100 itens falhava
  sempre com `PncpErro` ("página 2 veio vazia depois de uma página
  cheia"). Sem envelope, a página cheia obriga a pedir a próxima, e além
  do fim o portal devolve 200 `[]` (verificado). A guarda de página vazia
  vale só em `Cliente.paginar`, onde há `totalPaginas`. Achado por teste
  de propriedade, não por incidente.
- `Ata.orgao_cnpj` devolvia `None` em toda ata: o envelope real de
  `/v1/atas/atualizacao` traz `cnpjOrgao` plano, não `orgaoEntidade.cnpj`.
  Agora lê os dois. Achado pela fixture real no primeiro dia.

### Added (testes; sem efeito na API)
- `tests/test_propriedades.py`: propriedades de `janelas()` (cobertura
  exata, sem lacuna/sobreposição, ≤ `max_dias`), `paginar()` e
  `itens_da_compra()` (todo registro uma vez, para qualquer total ×
  tamanho de página), com `random` da stdlib.
- `tests/fixtures/`: envelopes reais gravados do portal (contratações,
  contratos, atas, PCA, órgão, itens, resultados; termos aditivos ainda
  sem amostra — o teste pula);
  `tests/test_fixtures_reais.py` instancia cada tipo a partir deles e lê
  todas as properties — drift de schema do PNCP aparece no CI.

## [1.1.0] — 2026-09-08

Revisão contra a literatura de resiliência (Brooker/AWS, SRE cap. 22,
RFC 9110, Mercator/Olston & Najork, HOWTO de logging do Python).
Mudanças de comportamento validadas com smoke contra o portal real.

### Added
- `Motor(cancelado=threading.Event)`: token de parada separado do beacon
  `progresso`. Interrompe antes da próxima requisição e acorda na hora
  qualquer espera de backoff/`Retry-After` — o beacon fica silenciado
  pelo agrupamento de avisos repetidos durante um storm, e por ele a
  parada podia demorar minutos.
- Logger `motor_pncp` (com `NullHandler`, mudo por padrão): `DEBUG` por
  requisição e por retry (caminho, status, tentativa, latência, causa,
  espera), `WARNING` ao esgotar tentativas.
- `Config.retry_after_teto` (default 120 s).

### Changed
- Backoff com *full jitter*: sorteio em `[0, 2^tentativa]` em vez de
  `2^tentativa + até 0,5 s`. Um desvio de meio segundo não descorrelaciona
  conexões que falharam juntas.
- `Retry-After` honrado também em 503 (não só 429), aceitando data HTTP
  além de segundos, limitado a `retry_after_teto`.
- Espera de 429 sem header passa a ter sorteio (`[2,5–5] × tentativa`),
  nunca zero.
- Pacing (`intervalo_min`) vale também entre as threads em paralelo: o
  intervalo mínimo é por host, não por conexão. Antes, 4 threads sem
  pacing eram 4 rajadas simultâneas. Teto teórico com os defaults: 2
  req/s — como a latência do portal raramente fica abaixo de 1 s, a
  vazão medida não mudou.
- `resultado_do_item(pacing=...)` mantido por compatibilidade; o motor
  não passa mais `False`.

## [1.0.0] — 2026-09-08

Declara o contrato. Sem mudança de comportamento em relação à 0.4.4 — o
que muda é a promessa: a partir daqui a API pública descrita em
[RELEASING.md](RELEASING.md) §1 só quebra em major, com depreciação
antes. O motor está em produção e a API está estável há várias tags;
SemVer diz que isso já é 1.0.0.

### Added
- `RELEASING.md`: política de versão e release (o que é API pública,
  como o número muda, gates, depreciação, cadência).

### Changed
- Versão em fonte única: `src/motor_pncp/__init__.py`; `pyproject.toml`
  passa a ler de lá (`dynamic = ["version"]`).
- Só documentação não bumpa mais versão (era patch nas 0.4.1, 0.4.3 e
  0.4.4). Versão reflete comportamento.

## [0.4.4] — 2026-09-08

Sem mudança de código.

### Added
- Licença MIT (`LICENSE`), © 2026 Túlio Ribeiro de Moura e Silva —
  declarada também em `pyproject.toml` e no README.

## [0.4.3] — 2026-09-08

Sem mudança de código.

### Docs
- README reescrito: seção "Princípios que o código segue" no lugar dos
  arquivos de notas na raiz (removidos). Docstrings, testes e histórico
  sem referências a projetos externos.

## [0.4.2] — 2026-09-07

Resultado de comparar o motor com o que o monitor independente
`statuslicitacoes.com.br/api-pncp` documenta sobre a API de consulta.
Limites (tamanho de página por endpoint, formato de data, `pagina`
obrigatório, PCA com `dataInicio`/`dataFim`, 204 sem corpo, 400 sem
retry) já estavam corretos. Três ajustes:

### Fixed
- `Cliente.paginar` decidia "acabou" por `totalPaginas` com default 1 —
  envelope sem esse campo truncava na página 1 em silêncio. Agora prefere
  `paginasRestantes` (o campo que a spec indica), cai pra `totalPaginas`,
  e sem nenhum dos dois num envelope com dados levanta `PncpErro`.

### Changed
- HTTP 422 retenta no máximo 2 vezes (era a escada inteira). A spec o
  classifica como erro do cliente; o incidente real que o pôs entre os
  transitórios foi um 422 espúrio sob carga — duas tentativas cobrem
  isso, e um 422 legítimo (parâmetro errado) falha em segundos com o
  motivo do corpo na mensagem.

### Added
- `Motor.sonda()`: uma requisição barata em `/v1/atas` (o endpoint que o
  monitor usa como health-check), uma tentativa, devolve o tempo de
  resposta — pra decidir em 1s se vale iniciar uma coleta. O diagnóstico
  `python -m motor_pncp` passa a começar por ela.

### Verified
- Execução completa contra o portal real (município grande, 60 dias):
  649 contratações em várias páginas com `contar` = baixadas; itens,
  resultados e órgão respondendo; envelope real com `paginasRestantes`,
  `totalPaginas`, `totalRegistros`, `numeroPagina`, `empty`.

## [0.4.1] — 2026-09-06

Repositório passou a ser **público**. Sem mudança de código.

### Docs
- Removidas menções a caminhos locais da máquina de desenvolvimento.
- Instalação em modo editável: `pip install -e .`.

## [0.4.0] — 2026-09-06

### Added
- `python -m motor_pncp <ibge>`: diagnóstico ao vivo contra o PNCP real,
  fase a fase, com resumo separado por host (`api/consulta` × `api/pncp`
  caem independentemente). Responde "o motor quebrou ou o portal caiu?"
  sem abrir código; código de saída 1 se alguma fase falhou.
- Tag `v0.4.0` — primeira versão pinável. README passa a instruir
  `pip install "git+...@v0.4.0"`, nunca `master`.

### Verified
- Primeira execução contra o portal real: `api/consulta` 5/5 (envelope
  `totalPaginas`, campos `numeroControlePNCP`/`orgaoEntidade`/`esferaId`
  confirmados como o motor espera); `api/pncp` 0/2 por HTTP 503
  sustentado no portal — motor classificou certo, sem tratar como bug
  próprio.

## [0.3.2] — 2026-09-06

### Fixed
- **Disjuntor sem teto de contagem**: `sem_sucesso_limite` (600s) foi
  calibrado pra falha lenta (~5min, escada cheia). Quando um storm
  confirmado encurta a escada (`tentativas_curtas`), cada falha passa a
  custar segundos e só o relógio deixava o disjuntor mastigar a fila
  inteira — medido em produção: 139-196 falhas seguidas, 36-86% da fila,
  0 itens gravados. Novo `Config.falhas_seguidas_teto` (40) corta antes.

### Docs
- `ipca()`: passar `inicio` incremental (60 dias antes da última
  sincronização), não `None` toda vez — senão a série inteira é rebaixada
  em toda sync (a parte de persistência fica com o chamador).
- Dica de índice em `municipio_ibge` no schema do consumidor (22,7s →
  0,4s medido).

## [0.3.1] — 2026-09-06

Resultado de `/code-review high` (4 agentes independentes: linha a linha,
regressão, reuso/simplificação/eficiência, altitude) e `/security-review`
(zero achados — sem superfície de ataque).

### Fixed
- **Perda de dados silenciosa** — `Cliente.paginar` e `Motor.itens_da_compra`
  não distinguiam "consulta sem registros" de "portal engasgou no meio da
  listagem": página 2+ vazia depois de uma página que anunciou mais era
  tratada como fim normal, a janela/contratação era marcada como concluída
  e os registros restantes sumiam pra sempre. Agora levanta `PncpErro`.
- `contar_contratacoes()` não passava `modo_404="retry"`: um 404
  transitório virava 0 sem marcar `parcial=True`, violando o próprio
  contrato da função.
- `ipca()` fazia requisição avulsa fora do `Cliente`, sem retry/backoff —
  agora usa o mesmo caminho resiliente das outras fases.
- `Config` aceitava `tentativas_padrao`/`tentativas_curtas` = 0, o que
  fazia `Cliente.get` devolver `None` sem nunca tentar (falha virando
  ausência). Agora valida `>= 1`.
- Docstring de `pendente()` e do parâmetro `progresso` (thread-safety)
  encorpados com casos de borda que faltavam.

### Changed
- `Cliente.get`: `erro_404`/`retry_404` (dois booleanos independentes)
  viram `modo_404: Literal["ausente", "erro", "retry"]` — a 4ª combinação
  deixa de ser "não usada" pra ser impossível. Interno (`Cliente` não é
  API pública).
- `Motor._baixar_com_disjuntor`: extrai o loop de disjuntor/progresso/
  falha que `contratacoes()` e `_janela_generica()` duplicavam idêntico.
  Comportamento e mensagens preservados.

### Deferred (decisão, não omissão)
- Unificar `itens_e_resultados()`/`termos_aditivos()`: mensagens de
  disjuntor divergem por domínio; abstração pra 2 call sites não compensa.

## [0.3.0] — 2026-09-05

### Added
- `Dedup`: agrupa avisos de retry da mesma causa (ex.: HTTP 503) entre
  requisições diferentes — sem isso, um storm numa fila de milhares
  produzia uma linha idêntica por ocorrência no callback de `progresso`.
  Configurável via `Config.janela_operacional` (default 300s).
- `dominio.dt()`: parser de data/hora do PNCP ciente de fuso (string sem
  fuso explícito vira UTC direto, nunca horário local).

### Fixed
- HTTP 422 agora é tratado como transitório (retry), não só
  500/502/503/504 — incidente real: o portal devolveu 422 numa noite de
  429/500/503/504, numa janela que, refeita depois, respondeu 204 normal.
- Corpo da resposta de erro (`_motivo`) anexado na mensagem final de
  `PncpErro` — antes a mensagem era só "HTTP 422 em /caminho", sem nada
  pra diagnosticar sem reproduzir a chamada à mão.
- `Orgao.esfera` lia um campo (`poderId`) sem uso — corrigido para
  `esferaId` (M/E/F/N), o campo real.

## [0.2.0] — 2026-09-05

### Added
- `Config` (dataclass congelado): limiares de resiliência
  (`conexoes_paralelas`, `falhas_consecutivas_limite`,
  `sem_sucesso_limite`, etc.) deixam de ser constantes fixas de módulo —
  cada sistema consumidor ajusta sem precisar de fork.
- Registros tipados (`tipos.py`): `Contratacao`, `Item`, `Resultado`,
  `Contrato`, `Ata`, `PlanoPca`, `TermoAditivo`, `Orgao` — envelopes finos
  sobre o JSON cru do PNCP (`.raw` continua sendo a fonte da verdade).
- Cobertura completa da API: `Motor.contratos`, `.atas`, `.pca` (via
  `_janela_generica`) e `.termos_aditivos`.
- CI (GitHub Actions): pytest + ruff + bandit em push/PR, Python 3.10 e
  3.12.

## [0.1.0] — 2026-09-05

### Added
- Versão inicial: motor de coleta do PNCP independente de sistema.
- Fronteira: o motor faz HTTP resiliente contra o portal (retry com
  backoff, paralelismo e nº de tentativas adaptativos, disjuntor por
  tempo sem sucesso) e devolve dados crus — sem opinião sobre
  persistência.
- Estado de resiliência por instância (`Motor`/`Cliente`/`Adaptativo`),
  nunca de módulo — duas coletas no mesmo processo não se pisam.
- Cobertura: `contratacoes`, `itens_e_resultados`, `consultar_orgao`,
  `contar_contratacoes`, `ipca`.
