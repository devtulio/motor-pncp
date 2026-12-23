# Motor PNCP Python

![Versão](https://img.shields.io/github/v/release/devtulio/motor-pncp?label=vers%C3%A3o&color=blue) [![CI](https://github.com/devtulio/motor-pncp/actions/workflows/ci.yml/badge.svg)](https://github.com/devtulio/motor-pncp/actions/workflows/ci.yml) ![Licença](https://img.shields.io/badge/licença-MIT-green) ![Tecnologia](https://img.shields.io/badge/tecnologia-Python%20stdlib-orange) ![Fonte](https://img.shields.io/badge/fonte-PNCP-informational)

Pacote `motor_pncp` (`src/`) — motor de coleta do PNCP (Portal Nacional de
Contratações Públicas) pra ser usado por qualquer sistema. Só stdlib.

Referência completa da API: [MANUAL.md](MANUAL.md). Histórico:
[CHANGELOG.md](CHANGELOG.md). O que é contrato, como a versão muda e
como sai release: [RELEASING.md](RELEASING.md).

**Fronteira:** o motor faz HTTP resiliente contra o portal (retry com
backoff, paralelismo e nº de tentativas que recuam sozinhos sob storm,
disjuntor por tempo sem sucesso) e devolve **registros tipados** que
embrulham o JSON cru do PNCP (`.raw` continua sendo a fonte da verdade —
ver `tipos.py`). Não conhece banco de dados, schema ou upsert — isso é
decisão de quem consome; sistemas diferentes persistem de jeitos
diferentes, e o motor não escolhe por eles.

Cobertura atual: contratações (`contratacoes`), itens e resultados
homologados (`itens_e_resultados`), contratos/atas/PCA de um órgão
(`contratos`/`atas`/`pca`), contratações de um órgão por CNPJ
(`contratacoes_do_orgao`), contratações de uma UF (`contratacoes_da_uf`), termos aditivos (`termos_aditivos`), consulta
de órgão (`consultar_orgao`), de uma contratação (`consultar_contratacao`), conferência da tabela de modalidades (`modalidades_ativas`), índices mensais do Banco Central (funções `ipca`, `igpm` e `incc_m`,
fora do `Motor`; o IPCA desde 1.2.0) e um health-check barato do portal (`sonda`, 1 requisição, 1
tentativa — pra decidir em segundos se vale iniciar uma coleta).

Em volta disso: as fases em lote repetem sozinhas, uma vez, as consultas
que falharam, e o erro que sobrar diz **quais** foram — `Motor.refazer(erro)`
busca só elas, em vez da janela inteira. `Motor(cancelado=threading.Event)`
para a coleta na hora, inclusive no meio de uma espera de retry.
`itens_e_resultados(on_item=...)` dá o progresso item a item dentro de uma
contratação grande. Os registros tipados expõem, além de valores e
datas, a plataforma que publicou, a fonte orçamentária, o modo de
disputa, a situação do item, o benefício ME/EPP, o porte e a natureza
jurídica do vencedor, e a vigência e o cancelamento das atas — tudo o que
não tem property continua no `.raw`. O logger
`motor_pncp` (mudo por padrão) dá tentativas, status e latência por
requisição. Detalhes no [MANUAL.md](MANUAL.md), que traz também três
[diagramas](MANUAL.md#diagramas): uma requisição, a fase em lote e a
fronteira com quem consome.

![O que é do motor, o que é de quem consome e os três hosts externos](docs/diagramas/fronteira-readme.png)

## Uso

```python
from datetime import date
from motor_pncp import Motor, Config, PncpErro

# limiares de resiliência são configuráveis — o default é o medido
# contra o PNCP real; um sistema com perfil diferente ajusta aqui
motor = Motor(progresso=print, config=Config(sem_sucesso_limite=180))

# fase 1 — contratações de um município
total = 0
try:
    for contratacao in motor.contratacoes(3550308, date(2026, 1, 1), date.today()):
        total += meu_upsert_contratacao(contratacao)  # você decide o schema
        # contratacao.numero_controle, .orgao_cnpj, .valor_estimado, ...
        # contratacao.raw tem o JSON completo do PNCP
except PncpErro as e:
    registrar_falha("contratacoes", e)  # o que já veio antes já foi processado

# fase 2 — itens e resultados, só dos que você ainda não tem
def esta_pendente(contratacao, item):
    return preciso_rebuscar(contratacao, item)  # sua lógica, seu banco

for contratacao, pares in motor.itens_e_resultados(minhas_pendentes,
                                                    pendente=esta_pendente,
                                                    on_erro=registrar_falha_item):
    for item, resultado in pares:  # resultado é None se o item não tem
        meu_upsert_item(contratacao, item, resultado)

# fase 2 (órgão) — contratos, atas, PCA
for contrato in motor.contratos(cnpj, inicio, date.today()):
    meu_upsert_contrato(contrato)
for ata in motor.atas(cnpj, inicio, date.today()):
    meu_upsert_ata(ata)
for plano in motor.pca(cnpj, inicio, date.today()):
    for item_pca in plano.itens:  # achatar em linhas é decisão sua
        meu_upsert_pca(plano, item_pca)
# atenção: a janela do PCA filtra pela data do PLANO; item alterado sem
# mexer na data do plano não aparece no incremental (medido em 17/11/2026)

# termos aditivos — fase opcional sobre contratos já sincronizados
for contrato, termos in motor.termos_aditivos(meus_contratos_pendentes):
    for termo in termos:
        meu_upsert_termo(contrato, termo)
```

Instalação em cada sistema consumidor — **pinada numa tag**, nunca em
`master` (uma correção no motor não pode mudar o comportamento do seu
sistema sem você pedir):

```bash
pip install "git+https://github.com/devtulio/motor-pncp.git@v1.19.0"
```

Em modo editável durante o desenvolvimento do próprio motor:

```bash
pip install -e .
```

## Diagnóstico ao vivo

```bash
python -m motor_pncp 3553401 --dias 60
```

Roda cada fase contra o PNCP real num município e separa por host
(`api/consulta` × `api/pncp`, que caem independentemente) — pra responder
"o motor quebrou ou o portal caiu?" sem abrir código. Não grava nada.
Sai com código 1 se alguma fase falhou. Ver [MANUAL.md](MANUAL.md#diagnóstico-ao-vivo).

Testes: `pip install -e ".[dev]" && pytest` — lógica de resiliência
(disjuntor, paralelismo/tentativas adaptativos, repescagem, dedup de
avisos, classificação de erro HTTP, limpeza de thread ao parar cedo),
testes de propriedade (`janelas`, paginação) e envelopes reais gravados
do portal em `tests/fixtures/`, que acusam no CI se o schema do PNCP
mudar. `ruff`, `bandit` e `pip-audit` rodam no CI a cada push/PR e toda
semana (Python 3.10 e 3.12); Dependabot e secret scanning estão ligados.

## Princípios que o código segue

Cada um destes virou uma decisão concreta no motor; quem consome herda.

- **Falha ≠ ausência.** 429, 5xx, timeout, resposta ilegível ou página
  vazia no meio de uma listagem nunca viram "não existe" — viram retry
  e, esgotado, `PncpErro`. Quem persiste não avança marca d'água sobre
  uma falha parcial. Exceção medida: em `contratos`, `atas` e `pca`, o
  500 de ~51 s é o corte do servidor e repetir a mesma janela não
  adianta — o motor a divide ao meio, até 1 dia (`EstouroDeTempo`,
  `Config.dividir_janelas`). No PCA, o dia que ainda estoura vem de outra rota.
- **Lista conferida.** O que chegou é comparado com o total que o portal
  anuncia. Se a lista mudou durante a leitura (um registro atualizado
  desloca os outros e esconderia um deles), o motor a relê; se ainda
  faltar, é falha (`ListaIncompleta`), não lista completa (o limite conhecido está no
  [MANUAL.md](MANUAL.md#lista-que-muda-durante-a-leitura)). No PCA, em que
  o portal repete itens e omite outros, o plano é completado por outra rota.
- **Contar sem paginar.** Volume de uma consulta se lê no envelope
  (`totalRegistros`), nunca baixando tudo (`contar_contratacoes`).
- **Desistir por tempo, não por contagem.** Numa fila de milhares, falhas
  seguidas são ruído normal; o disjuntor exige falhas seguidas **e** tempo
  sem sucesso — com um teto absoluto pra quando a falha fica barata.
- **Recuar por proporção.** Paralelismo e nº de tentativas caem pela
  fração de respostas ruins na janela recente, não por contagem
  absoluta, e voltam sozinhos.
- **Falha parcial não custa a janela inteira.** Uma consulta barrada
  entre dezenas é repetida sozinha e, se persistir, é nomeada no erro
  (`consultas_falhas`) pra ser refeita sozinha (`refazer`).
- **Ritmo de quem pede licença.** Sem paralelismo, intervalo por host,
  pausa inteira no 429, espera da manutenção diária do PNCP (4h–5h) e
  coordenação entre processos da mesma máquina — o que o PNCP pediu,
  porque o limite dele é por IP.
- **Certificado do portal sem o próprio nome.** Se `pncp.gov.br` apresentar um
  certificado que só lista `www.pncp.gov.br`, o motor confere por esse nome,
  com verificação completa ([manual](MANUAL.md#certificado-de-pncpgovbr-sem-o-próprio-nome)).
- **Nunca ficar mudo.** Toda espera de retry avisa (`progresso`), com
  avisos da mesma causa agrupados por janela pra não inundar; para contar,
  o callback `evento` traz cada tentativa e cada consulta, sem agrupar.
- **Parar cedo de verdade.** Gerador fechado no meio não espera as
  requisições já enfileiradas pagarem o orçamento inteiro de retry, e o
  token `cancelado` acorda qualquer espera de backoff na hora.
- **Entrada não reescreve a rota.** O caminho da URL é escapado; o host é
  fixo. Sem dependência de execução, a superfície é a stdlib.
- **Mock não prova fronteira.** Toda mudança de comportamento é validada
  contra o portal real (`python -m motor_pncp`) antes de virar tag.

## Licença

[MIT](LICENSE) — © 2026 Túlio Ribeiro de Moura e Silva.
