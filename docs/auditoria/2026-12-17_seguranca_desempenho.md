# Auditoria de segurança e desempenho — motor_pncp 1.15.1

Data: 17/12/2026 · Commit auditado: `14e81ae` (tag `v1.15.1`) · Método: leitura de
`_http.py`, `_ritmo.py`, `_resiliencia.py`, `motor.py` (trechos de rede e laço),
`__main__.py`; ferramentas abaixo; três provas locais (sem rede).

## Resumo

Nenhum achado alto. Dois médios (ambos de robustez, exigem condição local ou de
relógio, não de atacante remoto), quatro baixos. Nenhum exige mudança de pin ou
configuração em quem consome a 1.15.1; as correções propostas são patch (1.15.2)
e dependem de decisão do dono do repositório.

## O que foi executado

| Verificação | Comando / método | Resultado |
|---|---|---|
| Dependências de runtime | `pyproject.toml`: `dependencies = []` | **zero** — só biblioteca padrão; nada a auditar em produção |
| Dependências de desenvolvimento | `pip-audit -r` (pytest, ruff, bandit) | nenhuma vulnerabilidade conhecida |
| Análise estática | `bandit -c pyproject.toml -r src` | 0 achados (código 0) |
| Análise estática **sem os skips** do projeto | `bandit -r src` | 1 médio (B310) + 3 baixos (B311 ×1, B110 ×2): os quatro são os que os skips justificam; conferidos abaixo |
| Segredos no histórico | `git log --all -p -G<padrões de chave/token/senha>` | nada |
| Arquivos sensíveis versionados | `git ls-files` por extensão/nome | nada |
| Chamadas perigosas | grep de `pickle`, `eval`, `exec`, `os.system`, `shell=True`, `yaml.load`, contexto TLS sem verificação | nada em `src/`; `subprocess` só em `tests/test_ritmo.py` |
| Suíte | `pytest -q` | 229 passed |

`gitleaks` **não está instalado** nesta máquina; o equivalente foi a varredura por
padrões acima (menos completa: não cobre entropia nem regras específicas de
provedor).

## Achados

### Médios

**M1 — Espera sem teto lida do arquivo de ritmo (`_ritmo.py`, `aguardar`/`bloquear`).**
`aguardar` calcula `alvo = max(ultima + intervalo, bloqueado_ate)` com o valor lido do
arquivo `ritmo-*.lock` e manda dormir a diferença, **segurando a trava do arquivo**.
Não há teto nem checagem de valor finito. Medido: arquivo com `1e18` pede
`dormir(9.99e17)`; com `inf` pede `dormir(inf)`; com `nan` não dorme (comparação
falsa, passa sem ritmo). Cenários reais: relógio da máquina adiantado no momento em
que um 429 grava `bloqueado_ate = agora + espera` e depois corrigido (NTP, VM
retomada) — todos os processos que compartilham a pasta ficam esperando o desvio
inteiro; arquivo corrompido ou escrito por outro usuário numa pasta compartilhada
(`MOTOR_PNCP_RITMO`). Com `inf`, `time.sleep`/`Event.wait` levantam `OverflowError`,
que não é `PncpErro` e derruba a coleta.
Correção sugerida: limitar a espera a um teto (ex.: `max(intervalo, bloqueio_429)`
da configuração) e tratar valor não finito como 0, em `_ler`.

**M2 — Mesma raiz, outra face: espera dentro da trava.** A espera de `aguardar`
acontece dentro de `_com_estado` com o arquivo travado; um processo parado ali
(ou preso por M1) bloqueia o ritmo de todos os outros. É o desenho (serializa o
ritmo entre processos), mas sem o teto de M1 não há limite superior. Resolve-se
junto com M1.

### Baixos

**B1 — Sem limite de tamanho de resposta (`_http.py:366`, `_corpo`).** `resp.read()`
lê o corpo inteiro; `_corpo` lê o corpo inteiro do erro antes de truncar a 200
caracteres. O host é fixo (https, certificado verificado pelo contexto padrão),
então o risco é o de um portal defeituoso, não de atacante. Medido: página de 500
registros ≈ 260 KiB; 100 páginas materializadas (50 mil registros) ≈ 37 MiB de pico.
`_consulta` junta a consulta inteira numa lista, e `baixar` mantém até
`4 × paralelismo` consultas em andamento: memória proporcional a esse produto.
Sugestão: `resp.read(LIMITE + 1)` com erro se exceder (ex.: 64 MiB), e ler no máximo
alguns KiB do corpo de erro.

**B2 — JSON muito aninhado escapa como `RecursionError`.** `json.loads` de 100 mil
níveis levanta `RecursionError` (não é `ValueError`), que o `except ValueError` de
`get` não pega; sobe até o consumidor. Só ocorre com resposta hostil ou corrompida
de host que já é confiável. Sugestão: capturar `RecursionError` junto de `ValueError`.

**B3 — Redirecionamentos seguidos por padrão (`urllib.request.urlopen`).** Um 3xx do
portal (ou de intermediário) é seguido, inclusive para `http://`; o cliente não
fixa esquema/host de destino. Consequência real: baixa (host fixo, sem credencial
enviada). Sugestão: `OpenerDirector` sem `HTTPRedirectHandler`, tratando 3xx como
erro, se o PNCP não depender de redirecionamento hoje (**não verificado**).

**B4 — `requires-python >= 3.10`.** O Python 3.10 saiu de suporte em outubro de
2026. Não é defeito do motor, mas o CI testa 3.10 e 3.12 e nenhum 3.13/3.14 (a
auditoria rodou em 3.14.11, suíte verde).

### Verificados e sem achado

* **TLS:** nenhum `ssl`/`verify`/contexto customizado no código; `urlopen` usa o
  contexto padrão (verifica cadeia e nome do host).
* **Entrada → URL:** `caminho` passa por `urllib.parse.quote(safe="/")` e os
  parâmetros por `urlencode`; o host (`BASE`, `BASE_PNCP`, `URL_BCB`) é constante
  — o skip de B310 se sustenta enquanto nenhum chamador passar `url_base` vindo de
  entrada externa (conferido: só constantes em `motor.py`/`bcb.py`).
* **Caminhos de arquivo vindos da API:** nenhum. O único arquivo é o de ritmo,
  nomeado por `chave_do_host(url_base)` (regex `[^A-Za-z0-9.]` → `_`, constante) em
  pasta do ambiente (`MOTOR_PNCP_RITMO`) ou `~/.motor_pncp`; sem travessia.
* **Desserialização:** só `json.loads`; sem pickle/yaml/eval.
* **Log:** corpo de erro vira uma linha (`split()`/`join`) e é cortado em 200
  caracteres; sem quebra de linha injetada. User-Agent fixo e sem dado pessoal.
* **Conexões:** `urlopen` em `with` (fecha em exceção); arquivo de ritmo em `with`.
  Pool de threads: `shutdown(wait=False, cancel_futures=True)` no `finally`.
* **Repetição e espera:** tentativas limitadas por tipo (422 e 429: 2), `Retry-After`
  com teto, backoff com jitter, espera cancelável (`cancelado`), disjuntor
  (5 falhas seguidas, 600 s sem sucesso, teto de 40).
* **B311/B110:** `random.uniform` é só jitter; os dois `except Exception: pass`
  engolem apenas callbacks de aviso/evento (cortesia), com `SyncCancelado`
  relançado. Os skips continuam justificados.

## Desempenho: dado, não achado

A divisão de janela (1.14+) paga **um prazo de leitura inteiro por divisão**: com
`timeouts=(30, …)`, cada janela que estoura custa ~30 s antes de partir ao meio.
Medido pelo consumidor em 17/12: 41 divisões = 1.230 s perdidos num sync de 5
anos de um município de 241 contratos (33 min); outra execução, 107 divisões em
1 h 31 min, com o p95 do PNCP colado no primeiro prazo. É o custo do desenho
(correto, ~3,7× mais lento que 14 janelas de 7 dias sem divisão, medido no
smoke da 1.14.0). Mexer no prazo ou na janela inicial é decisão de produto do
dono, não correção; fica registrado.

## O que NÃO foi verificado

* Comportamento ao vivo contra o PNCP além do que o smoke das releases já cobre
  (nenhuma chamada nova foi feita nesta auditoria).
* `gitleaks` propriamente dito (não instalado); `pip-audit` sobre o ambiente do
  consumidor (só as dependências de desenvolvimento declaradas aqui; o motor não
  tem dependência de runtime).
* Concorrência real entre processos sobre o arquivo de ritmo em Windows e em
  Unix (o teste `test_ritmo_entre_processos_de_verdade` é intermitente, conhecido);
  o desvio de relógio de M1 foi provado com arquivo forjado, não com NTP real.
* Memória sob 4×paralelismo consultas simultâneas de verdade (medida só a
  extrapolação por página/registro).
* Redirecionamentos reais do PNCP (B3).
* Segurança do consumidor e do ambiente de produção (fora do escopo do repositório).
