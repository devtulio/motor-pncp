"""A rota de atualização do PCA repete itens entre as páginas e omite outros,
sempre do mesmo jeito (medido em 22/12/2026: 3.057 de 11.861 fora). O plano
incompleto é buscado inteiro na rota de itens, ou a consulta falha."""
from datetime import date

import pytest

from motor_pncp import Config, ListaIncompleta, Motor, PncpErro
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


def rodar(monkeypatch, paginas, planos, total=None, tamanho_real=5000, **motor):
    """`paginas` da lista (ou uma função: leitura nº -> páginas); `planos`:
    plano -> itens na rota de itens."""
    leituras = []
    fixas = paginas
    paginas = paginas if callable(paginas) else lambda leitura: fixas
    pedidos = []
    total = total or sum(len(r["itens"]) for p in paginas(1) for r in p)

    def get(self, base, caminho, params=None, **k):
        pedidos.append((base.rsplit("/", 1)[1], caminho, params["pagina"]))
        n = params["pagina"]
        assert k["modo_404"] == "retry"  # 404 nunca é «sem itens»
        if caminho == "/v1/pca/atualizacao":
            if n == 1:
                leituras.append(1)
            atuais = paginas(len(leituras))
            return {"data": atuais[n - 1], "totalRegistros": total,
                    "paginasRestantes": len(atuais) - n} if n <= len(atuais) else None
        assert params["tamanhoPagina"] == 5000
        [itens] = [v for plano, v in planos.items()
                   if caminho == "/v1/orgaos/12345678000199/pca/"
                                 f"{plano[-4:]}/{int(plano[17:23])}/itens"]
        if isinstance(itens, Exception):
            raise itens
        return itens[(n - 1) * tamanho_real:n * tamanho_real] or None

    monkeypatch.setattr(Cliente, "get", get)
    monkeypatch.setattr(Cliente, "_dormir", lambda self, s: None)
    return pedidos, lambda: list(Motor(config=Config(repescagem_pausa=0), **motor).pca(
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
    (EMBARALHADA, [integracao(item(n)) for n in (1, 2)], "2 itens, 2 distintos, de 3"),
    (EMBARALHADA, [integracao(item(n)) for n in (1, 2, 3, 4)], "4 itens, 4 distintos, de 3"),
    (EMBARALHADA, [integracao(item(n)) for n in (1, 2, 2)], "3 itens, 2 distintos, de 3"),
    (EMBARALHADA, [integracao(item(n)) for n in (1, 2, 3, 3)], "4 itens, 3 distintos, de 3"),
    (EMBARALHADA, SEM_CAMPO, "codigoItem"),
    (EMBARALHADA, PncpErro("HTTP 503"), "503"),
    ([[pedaco(A, 1, 2)], [pedaco(A, 2, codigoUnidade="9")]],
     [integracao(item(n)) for n in (1, 2, 3)], "cabeçalho"),
], ids=["falta", "sobra", "repete", "repete a mais", "campo ausente", "rota fora",
        "unidades diferentes"])
def test_se_nao_der_para_completar_e_falha_e_nao_plano_parcial(
        monkeypatch, paginas, itens, erro):
    _, coletar = rodar(monkeypatch, paginas, {A: itens})
    with pytest.raises(PncpErro, match=erro) as e:
        coletar()
    assert len(e.value.consultas_falhas) == 1
    # só é «lista incompleta» quando o portal respondeu e os itens não batem
    assert isinstance(e.value, ListaIncompleta) == (erro not in ("codigoItem", "503"))


def test_paginas_da_consulta_contam_a_rota_de_itens(monkeypatch):
    fim = []
    _, coletar = rodar(monkeypatch, EMBARALHADA,
                       {A: [integracao(item(n)) for n in (1, 2, 3)]},
                       evento=lambda e: fim.append(e) if e["tipo"] == "consulta_fim" else None)
    coletar()
    assert [e["paginas"] for e in fim] == [3 + 1]


def test_linhas_a_menos_que_o_total_rele_e_falha_sem_ir_a_outra_rota(monkeypatch):
    pedidos, coletar = rodar(monkeypatch, EMBARALHADA, {}, total=9)
    with pytest.raises(ListaIncompleta, match="lista incompleta"):
        coletar()
    assert {p[1] for p in pedidos} == {"/v1/pca/atualizacao"}


INTEIRO = {A: [integracao(item(n)) for n in (1, 2, 3)]}


def test_plano_que_mudou_no_meio_e_relido_antes_de_falhar(monkeypatch):
    """Atualizado durante a leitura: vem duas vezes, com cabeçalhos diferentes,
    e esconde um item sem mudar o total. Relida, a lista já parou."""
    mudou = [[pedaco(A, 1, 2)], [pedaco(A, 2, dataAtualizacaoGlobalPCA="nova")]]
    parada = [[pedaco(A, 1, 2)], [pedaco(A, 3)]]
    pedidos, _ = rodar(monkeypatch, lambda n: mudou if n == 1 else parada, INTEIRO)
    from motor_pncp._resiliencia import Adaptativo
    lidos = Cliente(Adaptativo()).paginar("https://x", "/v1/pca/atualizacao", {}, 2)
    assert sum(len(r["itens"]) for r in lidos) == 3 and len(pedidos) == 4


def test_mudou_e_relida_vem_embaralhada(monkeypatch):
    encolheu = [[pedaco(A, 1, 2)], [], []]
    pedidos, coletar = rodar(
        monkeypatch, lambda n: encolheu[:1] + [[pedaco(A, 1)]] if n == 1
        else [[pedaco(A, 1, 2)], [pedaco(A, 2), pedaco(B, 1)]],
        INTEIRO, total=4)
    assert sum(len(p.itens) for p in coletar()) == 4


def test_lista_que_encolheu_nao_e_tratada_como_embaralhada(monkeypatch):
    from motor_pncp import _lista

    def buscar(n):
        return [_lista.Pagina([pedaco(A, 1, 2)], 1, 4), _lista.Pagina([pedaco(A, 2)], 0, 3)][n - 1]

    acervo, _, _ = _lista._em_ordem(buscar)
    assert not acervo.embaralhado()


@pytest.mark.parametrize("itens", [None, []])
@pytest.mark.parametrize("conta_como_linha", [0, 1])
def test_plano_sem_itens_na_mesma_janela(monkeypatch, itens, conta_como_linha):
    """Não derruba a coleta nem esconde item que falta de outro plano."""
    vazio = {**pedaco(B), "itens": itens}
    paginas = [[pedaco(A, 1, 2)], [pedaco(A, 2), vazio]]
    _, coletar = rodar(monkeypatch, paginas, INTEIRO, total=3 + conta_como_linha)
    planos = coletar()
    assert [p.raw for p in planos] == [pedaco(A, 1, 2, 3), vazio]


@pytest.mark.parametrize("conta_como_linha", [0, 1])
def test_plano_sem_itens_e_lista_inteira_nao_falha(monkeypatch, conta_como_linha):
    vazio = {**pedaco(B), "itens": None}
    pedidos, coletar = rodar(monkeypatch, [[pedaco(A, 1), vazio]], {},
                             total=1 + conta_como_linha)
    assert len(coletar()) == 2 and len(pedidos) == 1


def test_usa_a_base_da_integracao_do_motor(monkeypatch):
    pedidos, coletar = rodar(monkeypatch, EMBARALHADA, INTEIRO,
                             base_pncp="https://exemplo/api/outra")
    coletar()
    assert pedidos[-1][0] == "outra"


def test_rota_de_itens_que_ignora_a_pagina_tem_fim(monkeypatch):
    pedidos = []

    def get(self, base, caminho, params, **k):
        pedidos.append(params["pagina"])
        return [integracao(item(n)) for n in range(5000)]

    monkeypatch.setattr(Cliente, "get", get)
    from motor_pncp._resiliencia import Adaptativo
    with pytest.raises(PncpErro, match="10000 itens, 5000 distintos, de 5001"):
        Cliente(Adaptativo())._itens_do_plano(A, 5001)
    assert pedidos == [1, 2]


def test_pagina_cheia_na_conta_exata_ainda_confere_se_sobra(monkeypatch):
    from motor_pncp._resiliencia import Adaptativo
    monkeypatch.setattr(Cliente, "get", lambda self, b, c, p, **k: [
        integracao(item(n)) for n in range((p["pagina"] - 1) * 5000,
                                           min(p["pagina"] * 5000, 5001))])
    with pytest.raises(PncpErro, match="5001 itens"):
        Cliente(Adaptativo())._itens_do_plano(A, 5000)


def test_numero_de_plano_em_formato_inesperado(monkeypatch):
    from motor_pncp._resiliencia import Adaptativo
    with pytest.raises(PncpErro, match="formato inesperado"):
        Cliente(Adaptativo())._itens_do_plano("abc", 3)
