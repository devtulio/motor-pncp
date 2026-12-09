"""Constantes e helpers de domínio do PNCP — não mudam por sistema consumidor."""
from collections.abc import Iterator
from datetime import date, datetime, timedelta, timezone

DATA_INICIO_PNCP = date(2021, 1, 1)  # portal entrou no ar em ago/2021
DATA_INICIO_PCA = date(2021, 4, 1)  # /v1/pca/atualizacao rejeita datas anteriores
JANELA_MAX_DIAS = 364  # a API de consulta limita o range de datas por chamada

# Modalidades ativas no PNCP — /v1/contratacoes/* exige
# codigoModalidadeContratacao, por isso quem consulta por período tem que
# iterar por modalidade mesmo quando a maioria não devolve nada. Fonte: a
# tabela viva GET https://pncp.gov.br/api/pncp/v1/modalidades (conferida
# em 08/12/2026: 20 ativas), NÃO o manual de consultas v1.0, que parou nas
# 13. Código fora desta lista nunca é pedido — vira ausência silenciosa.
# Ao revisar, compare com a tabela viva.
MODALIDADES = {
    1: "Leilão eletrônico",
    2: "Diálogo competitivo",
    3: "Concurso",
    4: "Concorrência eletrônica",
    5: "Concorrência presencial",
    6: "Pregão eletrônico",
    7: "Pregão presencial",
    8: "Dispensa de licitação",
    9: "Inexigibilidade",
    10: "Manifestação de interesse",
    11: "Pré-qualificação",
    12: "Credenciamento",
    13: "Leilão presencial",
    14: "Inaplicabilidade da licitação",
    15: "Chamada pública",
    16: "Concorrência eletrônica internacional",
    17: "Concorrência presencial internacional",
    18: "Pregão eletrônico internacional",
    19: "Pregão presencial internacional",
    20: "Diálogo competitivo internacional",
}


def janelas(inicio: date, fim: date,
            max_dias: int = JANELA_MAX_DIAS) -> Iterator[tuple[date, date]]:
    """Fatia [inicio, fim] em janelas de no máximo `max_dias`."""
    atual = inicio
    while atual <= fim:
        ate = min(atual + timedelta(days=max_dias - 1), fim)
        yield atual, ate
        atual = ate + timedelta(days=1)


def amd(d: date) -> str:
    """Data no formato AAAAMMDD exigido pela API do PNCP."""
    return d.strftime("%Y%m%d")


def primeiro(item: dict, *chaves: str):
    """Primeiro valor não-nulo entre variantes de grafia de um campo da API."""
    for chave in chaves:
        if item.get(chave) is not None:
            return item[chave]
    return None


def num(v) -> float | None:
    """Campo numérico da API convertido para float, ou None se malformado.

    Quem persiste numa coluna de afinidade numérica (ex.: REAL do SQLite)
    precisa disso: um valor que não seja número JSON limpo (string vazia,
    placeholder textual) fica gravado como TEXT e a corrupção só se
    manifesta bem depois (formatação quebra, SUM em Python quebra, filtro
    `> 0` deixa a linha passar sem entrar no total).
    """
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def dt(valor: str | None) -> datetime | None:
    """String de data/hora do PNCP convertida pra `datetime` ciente de
    fuso, em UTC — sem assumir fuso local (América/São_Paulo).

    Uma string sem fuso explícito vira UTC direto, nunca passa por
    horário local antes. Achado real ao migrar um acervo gravado por raw
    SQL: o banco já tinha a string do PNCP persistida sem conversão
    nenhuma (equivalente a "já é UTC"); um parser que assumisse fuso
    local pra converter introduziria um desvio de horas contra o que já
    estava gravado. Quem persiste como TEXT (sem precisar de um
    `datetime` de verdade) não precisa chamar isto — é só pra quem
    grava num tipo de data/hora real.

    Texto que não é data ISO levanta `ValueError` — de propósito: data
    ilegível não vira `None` (falha ≠ ausência).
    """
    if not valor:
        return None
    d = datetime.fromisoformat(valor)
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
