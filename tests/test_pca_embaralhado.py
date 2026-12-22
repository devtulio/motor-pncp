"""A rota de atualização do PCA repete itens entre as páginas e omite outros,
sempre do mesmo jeito (medido em 22/12/2026: 3.057 de 11.861 fora). O plano
incompleto é buscado inteiro na rota de itens, ou a consulta falha."""
from datetime import date

import pytest

from motor_pncp import Config, Motor, PncpErro
from motor_pncp._http import Cliente

A, B = "12345678000199-0-000001/2026", "12345678000199-0-000002/2027"
DIA = date(2026, 12, 1)


def item(n, **mais):
    return {"numeroItem": n, "descricaoItem": f"item {n}", "quantidadeEstimada": n,
            "nomeClassificacaoCatalogo": "Material", "codigoItem": None, **mais}


def integracao(i):
    """O mesmo item com os nomes da outra rota, e um campo que a lista não tem."""
    i = dict(i, soDaIntegracao=1)
    i["descricao"], i["quantidade"] = i.pop("descricaoItem"), i.pop("quantidadeEstimada")
    i["nomeClassificacao"] = i.pop("nomeClassificacaoCatalogo")
    return i


def pedaco(plano, *numeros, **cabecalho):
    return {"idPcaPncp": plano, "anoPca": int(plano[-4:]), "codigoUnidade": "1",
            **cabecalho, "itens": [item(n) for n in numeros]}


def rodar(monkeypatch, paginas, planos, total=None, tamanho_real=5000):
    """`paginas` da lista; `planos`: plano -> itens na rota de itens."""
    pedidos = []
    total = total or sum(len(r["itens"]) for p in paginas for r in p)

    def get(self, base, caminho, params=None, **k):
        pedidos.append((base.rsplit("/", 1)[1], caminho, params["pagina"]))
        n = params["pagina"]
        if caminho == "/v1/pca/atualizacao":
            return {"data": paginas[n - 1], "totalRegistros": total,
                    "paginasRestantes": len(paginas) - n}
        [itens] = [v for plano, v in planos.items()
                   if caminho == "/v1/orgaos/12345678000199/pca/"
                                 f"{plano[-4:]}/{int(plano[17:23])}/itens"]
        if isinstance(itens, Exception):
            raise itens
        return itens[(n - 1) * tamanho_real:n * tamanho_real] or None

    monkeypatch.setattr(Cliente, "get", get)
    monkeypatch.setattr(Cliente, "_dormir", lambda self, s: None)
    return pedidos, lambda: list(Motor(config=Config(repescagem_pausa=0)).pca(
        "12345678000199", DIA, DIA))


EMBARALHADA = [[pedaco(A, 1, 2)], [pedaco(A, 2), pedaco(B, 1)], [pedaco(B, 2)]]


def test_so_o_plano_com_repetidos_e_buscado_inteiro(monkeypatch):
    pedidos, coletar = rodar(monkeypatch, EMBARALHADA,
                             {A: [integracao(item(n)) for n in (1, 2, 3)]})
    planos = coletar()
    assert [p.id_pca for p in planos] == [A, B, B]
    assert planos[0].raw == pedaco(A, 1, 2, 3)  # nomes da lista, cabeçalho da lista
    assert pedidos == [("consulta", "/v1/pca/atualizacao", n) for n in (1, 2, 3)] + [
        ("pncp", "/v1/orgaos/12345678000199/pca/2026/1/itens", 1)]


def test_lista_sem_repetidos_nao_faz_pedido_a_mais(monkeypatch):
    pedidos, coletar = rodar(monkeypatch, [[pedaco(A, 1, 2)], [pedaco(A, 3)]], {})
    assert sum(len(p.itens) for p in coletar()) == 3 and len(pedidos) == 2


def test_pedaco_vazio_nao_serve_de_modelo(monkeypatch):
    paginas = [[pedaco(A)], [pedaco(A, 1, 2)], [pedaco(A, 2)]]
    _, coletar = rodar(monkeypatch, paginas,
                       {A: [integracao(item(n)) for n in (1, 2, 3)]})
    assert [p.raw for p in coletar()] == [pedaco(A, 1, 2, 3)]


def test_repetido_na_mesma_pagina_tambem_denuncia(monkeypatch):
    _, coletar = rodar(monkeypatch, [[pedaco(A, 1, 1)]],
                       {A: [integracao(item(n)) for n in (1, 2)]})
    assert [i["numeroItem"] for i in coletar()[0].itens] == [1, 2]


def test_numero_repetido_de_verdade_nao_trava(monkeypatch):
    """Dois itens com o mesmo número e conteúdo diferente existem na outra rota."""
    dois = [item(1), item(1, codigoItem="x")]
    _, coletar = rodar(monkeypatch, [[{**pedaco(A), "itens": dois}]],
                       {A: [integracao(i) for i in dois]})
    assert coletar()[0].itens == dois


@pytest.mark.parametrize("tamanho_real", [1, 2, 3])
def test_rota_de_itens_paginada_le_ate_o_fim(monkeypatch, tamanho_real):
    _, coletar = rodar(monkeypatch, EMBARALHADA,
                       {A: [integracao(item(n)) for n in (1, 2, 3)]},
                       tamanho_real=tamanho_real)
    assert coletar()[0].raw == pedaco(A, 1, 2, 3)


SEM_CAMPO = [{k: v for k, v in integracao(item(n)).items() if k != "codigoItem"}
             for n in (1, 2, 3)]


@pytest.mark.parametrize("paginas, itens, erro", [
    (EMBARALHADA, [integracao(item(n)) for n in (1, 2)], "2 de 3"),
    (EMBARALHADA, [integracao(item(n)) for n in (1, 2, 3, 4)], "4 de 3"),
    (EMBARALHADA, [integracao(item(n)) for n in (1, 2, 2)], "2 de 3"),
    (EMBARALHADA, SEM_CAMPO, "codigoItem"),
    (EMBARALHADA, PncpErro("HTTP 503"), "503"),
    ([[pedaco(A, 1, 2)], [pedaco(A, 2, codigoUnidade="9")]],
     [integracao(item(n)) for n in (1, 2, 3)], "cabeçalho"),
], ids=["falta", "sobra", "repete", "campo ausente", "rota fora", "unidades diferentes"])
def test_se_nao_der_para_completar_e_falha_e_nao_plano_parcial(
        monkeypatch, paginas, itens, erro):
    _, coletar = rodar(monkeypatch, paginas, {A: itens})
    with pytest.raises(PncpErro, match=erro) as e:
        coletar()
    assert len(e.value.consultas_falhas) == 1


def test_linhas_a_menos_que_o_total_rele_e_falha_sem_ir_a_outra_rota(monkeypatch):
    pedidos, coletar = rodar(monkeypatch, EMBARALHADA, {}, total=9)
    with pytest.raises(PncpErro, match="lista incompleta"):
        coletar()
    assert {p[1] for p in pedidos} == {"/v1/pca/atualizacao"}
