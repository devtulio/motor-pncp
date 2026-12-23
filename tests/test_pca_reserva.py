"""Dia único do PCA que estoura o tempo: os planos vêm da API de Integração
(medido em 23/12/2026: 11 tentativas falhas na lista; a outra rota, em segundos)."""
import io
import itertools
import json
import re
import urllib.error
from datetime import date
from pathlib import Path

import pytest

from motor_pncp import Config, EstouroDeTempo, Motor

CNPJ = "12345678000199"
DIA = date(2026, 12, 22)
FIXTURE = json.loads((Path(__file__).parent / "fixtures/pca.json").read_text("utf-8"))
ITEM = FIXTURE["data"][0]["itens"][0]
SEM_PLANO = '{"status":"404","message":"CNPJ do Órgão/Entidade inválido."}'
NINGUEM = ('{"status":"404","message":"Nenhum Plano de Contratações Anual cadastrado '
           'para o ano informado."}')  # 2021, no portal


def plano(seq, n, quando="2026-12-22T12:14:48", ano=2026):
    return {"anoPca": ano, "cnpj": CNPJ, "codigoUnidade": "9", "nomeUnidade": "U",
            "razaoSocial": "ORGAO", "dataAtualizacaoGlobalPCA": quando,
            "dataPublicacaoPncp": "2025-12-10T10:53:11", "quantidade": n,
            "numeroControlePNCP": f"{CNPJ}-0-{seq:06}/{ano}", "sequencialPca": seq}


def na_integracao(i):
    troca = {"descricaoItem": "descricao", "quantidadeEstimada": "quantidade",
             "nomeClassificacaoCatalogo": "nomeClassificacao"}
    return {**{troca.get(c, c): v for c, v in i.items()}, "soDaIntegracao": 1}


def http(codigo, corpo=""):
    return urllib.error.HTTPError("http://x", codigo, "erro", {}, io.BytesIO(corpo.encode()))


@pytest.fixture
def portal(monkeypatch):
    """Portal falso no nível do HTTP: a lista estoura; a Integração tem `planos`."""
    class P:
        planos = [plano(1, 2), plano(2, 1, "2026-12-21T23:59:59"),
                  plano(3, 1, "2026-12-23T00:00:00")]
        lista = [TimeoutError("timed out")]  # respostas em sequência; a última repete
        limite, itens_a_menos, erro_do_ano, pedidos = 500, 0, None, None

        def responder(self, url):
            rota, _, resto = url.partition("?")
            q = dict(x.split("=") for x in resto.split("&"))
            self.pedidos.append(url)
            pagina = int(q["pagina"])
            if rota.endswith("/v1/pca/atualizacao"):
                r = self.lista.pop(0) if len(self.lista) > 1 else self.lista[0]
            elif m := re.search(r"/pca/(\d+)/consolidado/unidades$", rota):
                if self.erro_do_ano and int(m[1]) == self.erro_do_ano[0]:
                    r = self.erro_do_ano[1]()
                else:
                    do_ano = [p for p in self.planos if p["anoPca"] == int(m[1])]
                    r = do_ano[(pagina - 1) * self.limite:pagina * self.limite] or http(
                        404, NINGUEM if m[1] == "2021" else SEM_PLANO)
            else:
                m = re.search(r"/pca/(\d+)/(\d+)/itens$", rota)
                [p] = [p for p in self.planos
                       if (p["anoPca"], p["sequencialPca"]) == (int(m[1]), int(m[2]))]
                r = http(404) if not p["quantidade"] else [na_integracao({**ITEM, "numeroItem": n})
                     for n in range(1, p["quantidade"] + 1 - self.itens_a_menos)]
            if isinstance(r, Exception):
                raise r
            return r

    p = P()
    p.pedidos = []

    class Resposta(io.BytesIO):
        status, headers = 200, {}

    from motor_pncp import _http
    monkeypatch.setattr(_http._tls, "abrir", lambda req, timeout=None, **k: Resposta(
        json.dumps(p.responder(req.full_url)).encode()))
    monkeypatch.setattr(_http.Cliente, "_dormir", lambda self, s: None)
    return p


def coletar(inicio=DIA, fim=DIA, **cfg):
    cfg = {"repescagem_pausa": 0, "ritmo_compartilhado": False, "esperar_manutencao": False,
           "intervalo_min": 0, "intervalo_consulta": 0, "conexoes_paralelas": 1, **cfg}
    return list(Motor(config=Config(**cfg)).pca(CNPJ, inicio, fim))


def da_lista(p):
    return [u for u in p.pedidos if "atualizacao" in u]


def test_dia_que_estoura_vem_da_outra_rota_no_formato_da_lista(portal):
    [p] = coletar()
    assert p.raw == {
        "idPcaPncp": f"{CNPJ}-0-000001/2026", "anoPca": 2026, "orgaoEntidadeCnpj": CNPJ,
        "orgaoEntidadeRazaoSocial": "ORGAO", "codigoUnidade": "9", "nomeUnidade": "U",
        "dataPublicacaoPNCP": "2025-12-10T10:53:11",
        "dataAtualizacaoGlobalPCA": "2026-12-22T12:14:48",
        "itens": [{**ITEM, "numeroItem": n} for n in (1, 2)]}
    assert len(da_lista(portal)) == 1  # não insiste na rota que estourou


def test_os_campos_sao_os_da_captura_real(portal):
    [p] = coletar()
    real = FIXTURE["data"][0]
    assert p.raw.keys() == real.keys() and p.itens[0].keys() == real["itens"][0].keys()


def test_procura_em_todos_os_anos_e_em_todas_as_paginas(portal):
    portal.limite = 2  # o portal pode entregar menos do que se pede
    portal.planos = [plano(n, 1) for n in range(1, 6)] + [
        plano(1, 1, ano=a) for a in (2021, 2027, 2028)]
    assert len(coletar()) == 8


def test_plano_sem_itens(portal):
    portal.planos = [plano(1, 0)]
    assert coletar()[0].itens == []


def falha_como_antes(portal):
    with pytest.raises(EstouroDeTempo) as e:
        coletar()
    assert len(e.value.consultas_falhas) == 1
    # a reserva não serviu: vêm as tentativas de sempre (5 na 1ª passada)
    assert portal.pedidos[-1] in da_lista(portal) and len(da_lista(portal)) > 6


def test_nenhum_plano_no_dia_nao_e_dia_vazio(portal):
    portal.planos = [plano(1, 1, "2026-12-21T10:00:00")]
    falha_como_antes(portal)


def test_quantidade_que_nao_bate(portal):
    portal.itens_a_menos = 1
    falha_como_antes(portal)


@pytest.mark.parametrize("erro", [
    lambda: http(404, "<html>fora do ar</html>"), lambda: http(503),
    lambda: None, lambda: []], ids=["404 sem a mensagem", "503", "nula", "vazia"])
def test_um_ano_sem_resposta_invalida_a_reserva(portal, erro):
    """Um plano daquele ano poderia ter mudado no dia."""
    portal.erro_do_ano = (2027, erro)
    falha_como_antes(portal)


@pytest.mark.parametrize("campo, valor", [
    ("quantidade", None), ("dataAtualizacaoGlobalPCA", None),
    ("dataAtualizacaoGlobalPCA", "22/12/2026 12:00")])
def test_plano_com_campo_ilegivel_invalida_a_reserva(portal, campo, valor):
    portal.planos.append({**plano(9, 1), campo: valor})
    falha_como_antes(portal)


@pytest.mark.parametrize("segunda", [[], [2, 4], [3, 3]],
                         ids=["vazia", "repete da primeira", "repete nela mesma"])
def test_segunda_pagina_que_nao_prova_a_lista_inteira(portal, segunda):
    portal.planos = [plano(n, 1) for n in range(1, 5)]  # os itens batem
    paginas = iter([[1, 2], segunda, None] * 2)

    def ano():
        numeros = next(paginas)
        return http(404, SEM_PLANO) if numeros is None else [plano(n, 1) for n in numeros]

    portal.erro_do_ano = (2026, ano)
    falha_como_antes(portal)


def sem_plano():
    return http(404, SEM_PLANO)


def tres(numeros):
    return lambda: [plano(n, 1, ano=2026) for n in numeros]


@pytest.mark.parametrize("respostas", [
    [sem_plano, tres([1])], [sem_plano, lambda: []], [sem_plano, lambda: http(404)],
    [sem_plano, lambda: http(503), lambda: http(503)], [tres([1]), sem_plano, tres([2])]],
    ids=["planos", "vazia", "404 sem a mensagem", "503", "fim falso das páginas"])
def test_404_que_nao_se_confirma_invalida_a_reserva(portal, respostas):
    """404 «sem plano» por engano num ano: os de outro ano sairiam como todos."""
    portal.planos = [plano(1, 1), plano(2, 1), plano(1, 1, ano=2027)]
    fila = itertools.cycle(respostas)
    portal.erro_do_ano = (2026, lambda: next(fila)())
    falha_como_antes(portal)


def test_o_fim_de_cada_ano_se_confirma_depois_de_todos_e_antes_dos_itens(portal):
    portal.limite = 1
    coletar()
    rotas = [re.search(r"/pca/(\d+)/(.*)[?]pagina=(\d+)", u) for u in portal.pedidos[1:]]
    fins = [(str(a), "4" if a == 2026 else "1") for a in range(2021, 2029)]
    listas = [(m[1], m[3]) for m in rotas if "consolidado" in m[2]]
    assert listas[-8:] == fins and all(listas.count(f) == 2 for f in fins)
    assert [m[2] for m in rotas][-1] == "1/itens" and len(rotas) == 11 + 8 + 1


def test_lista_de_planos_que_repete_a_pagina_tem_fim(portal):
    portal.erro_do_ano = (2026, lambda: [plano(1, 2)])
    falha_como_antes(portal)


def test_reserva_que_nao_serve_ainda_deixa_a_lista_responder(portal):
    """Lista lenta e vazia: antes a 2ª tentativa, com prazo maior, resolvia."""
    portal.planos = []
    portal.lista = [TimeoutError("timed out"),
                    {"data": [], "totalRegistros": 0, "paginasRestantes": 0}]
    assert coletar() == []


def test_dia_que_responde_nao_usa_a_reserva(portal):
    portal.lista = [FIXTURE | {"totalRegistros": sum(len(r["itens"]) for r in FIXTURE["data"]),
                               "paginasRestantes": 0}]
    assert coletar() and len(portal.pedidos) == 1


def test_periodo_longo_divide_antes_de_usar_a_reserva(portal):
    vazia = {"data": [], "totalRegistros": 0, "paginasRestantes": 0}
    portal.lista = [TimeoutError("timed out"), vazia, TimeoutError("timed out")]
    [p] = coletar(inicio=date(2026, 12, 21))
    assert p.id_pca.endswith("000001/2026") and len(da_lista(portal)) == 3


def test_dividir_janelas_desligado_nao_usa_a_reserva(portal):
    from motor_pncp import PncpErro
    with pytest.raises(PncpErro):
        coletar(dividir_janelas=False)
    assert portal.pedidos == da_lista(portal) and len(portal.pedidos) > 5
