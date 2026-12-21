"""Séries do Banco Central usadas pra corrigir preço — fora do `Motor`.

O `Motor` é o PNCP; o BCB é outra API, com outro perfil de falha. Quando
`ipca` morava dentro dele, um soluço do BCB somava no mesmo contador de
bloqueios que decide o paralelismo contra o PNCP. Aqui cada chamada tem
seu próprio cliente (mesmo retry/backoff, mesma classificação de erro em
`PncpErro` — o nome é histórico), sem tocar no estado da coleta.
"""
from collections.abc import Iterator

from ._http import USER_AGENT_PADRAO, Cliente
from ._resiliencia import Adaptativo
from .configuracao import Config
from .dominio import DATA_INICIO_PNCP

URL_BCB = "https://api.bcb.gov.br"


def _serie_mensal(codigo: int, inicio: str | None, config: Config,
                  user_agent: str) -> Iterator[dict]:
    inicio = inicio or f"01/01/{DATA_INICIO_PNCP.year}"
    cliente = Cliente(Adaptativo(config), config=config, user_agent=user_agent)
    dados = cliente.get(URL_BCB, f"/dados/serie/bcdata.sgs.{codigo}/dados",
                        {"formato": "json", "dataInicial": inicio})
    if dados is None:
        return
    for linha in dados:
        try:
            dia, mes, ano = linha["data"].split("/")
            variacao = float(linha["valor"])
        except (KeyError, ValueError):
            continue  # linha estranha não derruba a série inteira
        yield {"competencia": f"{ano}-{mes}", "variacao": variacao}


def ipca(inicio: str | None = None, *, config: Config = Config(),
         user_agent: str = USER_AGENT_PADRAO) -> Iterator[dict]:
    """Variação mensal do IPCA desde `inicio` (dd/mm/aaaa) — gera dicts
    `{"competencia": "aaaa-mm", "variacao": float}`.

    Fonte: Banco Central (série SGS 433), citável no processo. Preço de
    anos diferentes não se compara sem essa correção — a inflação
    acumulada num acervo de vários anos passa de 20%.

    Passe `inicio` incremental (60 dias antes da última sincronização —
    o BCB revisa o mês corrente por semanas); `None` só na primeira vez.
    """
    return _serie_mensal(433, inicio, config, user_agent)


def igpm(inicio: str | None = None, *, config: Config = Config(),
         user_agent: str = USER_AGENT_PADRAO) -> Iterator[dict]:
    """Variação mensal do IGP-M (FGV) desde `inicio` (dd/mm/aaaa), no mesmo
    formato e com a mesma regra de `inicio` incremental do `ipca`.

    Fonte: Banco Central (série SGS 189), que publica o índice calculado
    pela FGV. Conferido em 21/12/2026: o acumulado de 2020 (23,14%) e o de
    2021 (17,79%) calculados sobre a série batem, a menos de arredondamento,
    com o que a FGV divulgou (23,14% e 17,78%, de memória do autor, sem
    consulta a fonte).
    """
    return _serie_mensal(189, inicio, config, user_agent)


def incc_m(inicio: str | None = None, *, config: Config = Config(),
           user_agent: str = USER_AGENT_PADRAO) -> Iterator[dict]:
    """Variação mensal do INCC-M (FGV) desde `inicio` (dd/mm/aaaa), no mesmo
    formato e com a mesma regra de `inicio` incremental do `ipca`.

    Fonte: Banco Central (série SGS 7456), que publica o índice calculado
    pela FGV. O acumulado de 2021 (14,03%) bate com o divulgado pela FGV segundo a
    imprensa; o portal de terceiros nomeia a série 7456 como INCC-M;
    o nome oficial da série no SGS não foi lido na página do Banco Central.
    O INCC-DI é outra série (SGS 192), que este módulo não expõe.
    """
    return _serie_mensal(7456, inicio, config, user_agent)
