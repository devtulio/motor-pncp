"""Lista do portal que muda entre uma página e outra: nenhum registro se
perde em silêncio (ou vem tudo, ou é `PncpErro`)."""
import random

import pytest

from motor_pncp import ListaIncompleta, Motor, PncpErro
from motor_pncp._http import Cliente
from motor_pncp._resiliencia import Adaptativo

CONTRATACOES = "/v1/contratacoes/atualizacao"  # ordem crescente por atualização
ATAS = "/v1/atas/atualizacao"                  # ordem por inclusão


class Portal:
    """`mudar(portal, pedido)` roda antes de cada resposta."""

    def __init__(self, n, tamanho, mudar=lambda p, i: None):
        self.lista = [self.novo(i, i) for i in range(n)]
        self.tamanho, self.mudar, self.relogio = tamanho, mudar, n
        self.pedidas, self.sairam = [], set()

    @staticmethod
    def novo(i, data):
        return {"numeroControlePNCP": str(i), "dataAtualizacaoGlobal": f"{data:06d}"}

    def atualizar(self, i, posicao=None):
        """O registro muda de data e vai para o fim (ou para `posicao`)."""
        r = self.lista.pop(i)
        self.relogio += 1
        self.lista.insert(len(self.lista) if posicao is None else posicao,
                          {**r, "dataAtualizacaoGlobal": f"{self.relogio:06d}"})

    def sair(self, i):
        self.sairam.add(self.lista.pop(i)["numeroControlePNCP"])

    def entrar(self):
        self.relogio += 1
        self.lista.append(self.novo(f"novo{self.relogio}", self.relogio))

    def get(self, base, caminho, params, **k):
        self.mudar(self, len(self.pedidas))
        pagina = params["pagina"]
        self.pedidas.append(pagina)
        dados = self.lista[(pagina - 1) * self.tamanho:pagina * self.tamanho]
        if not dados:
            return None  # medido: além do fim o portal responde 204
        paginas = -(-len(self.lista) // self.tamanho)
        return {"data": dados, "totalRegistros": len(self.lista),
                "paginasRestantes": paginas - pagina}


def ler(monkeypatch, portal, caminho=CONTRATACOES):
    monkeypatch.setattr(Cliente, "get", lambda self, *a, **k: portal.get(*a, **k))
    return list(Cliente(Adaptativo()).paginar("https://x", caminho, {}, portal.tamanho))


def controles(registros):
    return [r["numeroControlePNCP"] for r in registros]


def no_pedido(n, acao):
    return lambda p, i: acao(p) if i == n else None


@pytest.mark.parametrize("caminho", [CONTRATACOES, ATAS])
@pytest.mark.parametrize("n, paginas", [(0, [1]), (2, [1]), (5, [1, 2, 3])])
def test_lista_parada_nao_custa_pedido_a_mais(monkeypatch, caminho, n, paginas):
    portal = Portal(n, 2)
    assert controles(ler(monkeypatch, portal, caminho)) == [str(i) for i in range(n)]
    assert portal.pedidas == paginas


@pytest.mark.parametrize("acao", [lambda p: p.atualizar(0), lambda p: p.sair(0)],
                         ids=["vai para o fim", "sai da lista"])
@pytest.mark.parametrize("caminho", [CONTRATACOES, ATAS])
def test_quem_muda_no_meio_da_leitura_nao_esconde_ninguem(monkeypatch, caminho, acao):
    """O caso do defeito: o registro 2 sobe para a página 1, já lida."""
    lidos = controles(ler(monkeypatch, Portal(6, 2, no_pedido(1, acao)), caminho))
    assert set(lidos) >= {"1", "2", "3", "4", "5"}
    assert len(lidos) == len(set(lidos))


def test_registro_lido_duas_vezes_fica_na_versao_mais_nova(monkeypatch):
    portal = Portal(6, 2, no_pedido(1, lambda p: p.atualizar(0)))
    [zero] = [r for r in ler(monkeypatch, portal) if r["numeroControlePNCP"] == "0"]
    assert zero["dataAtualizacaoGlobal"] == "000007"


HOJE, FECHADA = ["fim", "entra"], ["sai"]  # numa janela que inclui hoje, ou já passada


@pytest.mark.parametrize("acoes, chance, rajada", [
    (HOJE + FECHADA, 0.3, 1), (HOJE + FECHADA, 1, 1),
    # rajada: sair e entrar no MESMO intervalo não muda o total (limite do MANUAL)
    (HOJE, 0.3, 3), (HOJE, 0.1, 8), (FECHADA, 0.3, 3), (FECHADA, 0.1, 8)])
def test_lista_grande_que_nao_para_de_mudar(monkeypatch, acoes, chance, rajada):
    """Nunca perde calada, e termina até mudando a cada pedido. Inclui
    quem muda duas vezes na mesma leitura e várias mudanças entre dois
    pedidos (uma espera de 429 no meio basta). Sem páginas atrasadas, só
    falha, e à vista, quando entram E saem registros: aí o total não diz
    qual versão da lista veio."""
    falhas = 0
    for semente in range(100):
        rng = random.Random(semente)

        def mudar(p, i, rng=rng):
            if rng.random() >= chance:
                return
            for _ in range(rajada):
                acao = rng.choice(acoes)
                if acao == "entra":
                    p.entrar()
                else:
                    (p.atualizar if acao == "fim" else p.sair)(rng.randrange(len(p.lista)))

        portal = Portal(400, 10, mudar)
        try:
            lidos = set(controles(ler(monkeypatch, portal)))
        except PncpErro:
            falhas += 1
        else:
            assert not {str(i) for i in range(400)} - portal.sairam - lidos, semente
    assert falhas < 50 if acoes == HOJE + FECHADA else not falhas


def test_fora_da_ordem_esperada_nunca_perde_em_silencio(monkeypatch):
    """A leitura ao contrário só é segura em ordem crescente: atualizado que
    reaparece no meio da lista tem de virar releitura normal ou falha."""
    falhas = 0
    for semente in range(400):
        rng = random.Random(semente)
        portal = Portal(60, 10, lambda p, i, rng=rng: rng.random() < 0.4 and p.atualizar(
            rng.randrange(60), rng.randrange(60)))
        try:
            lidos = set(controles(ler(monkeypatch, portal)))
        except PncpErro:
            falhas += 1
        else:
            assert lidos == {str(i) for i in range(60)}, semente
    assert falhas < 400


def test_paginas_inteiras_fora_de_ordem_abandonam_a_leitura_ao_contrario():
    """Crescente dentro de cada página, decrescente entre elas."""
    from motor_pncp import _lista

    paginas = [[Portal.novo(n + i, n + i) for i in range(3)] for n in (300, 200, 100)]
    assert _lista._ao_contrario(
        lambda n: _lista.Pagina(paginas[n - 1], 3 - n, 9), "dataAtualizacaoGlobal", 3) is None


def test_lote_de_mesma_data_maior_que_a_pagina(monkeypatch):
    for semente in range(100):
        rng = random.Random(semente)
        portal = Portal(60, 5, lambda p, i, rng=rng: rng.random() < 0.4 and (
            p.atualizar if rng.random() < 0.5 else p.sair)(rng.randrange(len(p.lista))))
        portal.lista = [Portal.novo(i, i // 25) for i in range(60)]
        lidos = set(controles(ler(monkeypatch, portal)))
        assert not {str(i) for i in range(60)} - portal.sairam - lidos, semente


@pytest.mark.parametrize("caminho", [CONTRATACOES, ATAS])
def test_registro_que_nunca_aparece_e_falha_com_os_numeros(monkeypatch, caminho):
    portal = Portal(6, 2)
    original = portal.get
    portal.get = lambda *a, **k: {**original(*a, **k), "totalRegistros": 7}
    with pytest.raises(PncpErro, match="6 de 7"):
        ler(monkeypatch, portal, caminho)


@pytest.mark.parametrize("caminho", [CONTRATACOES, ATAS])
def test_portal_que_sempre_promete_mais_uma_pagina_tem_fim(monkeypatch, caminho):
    portal = Portal(0, 1)

    def get(base, caminho, params, **k):
        portal.pedidas.append(params["pagina"])
        return {"data": [Portal.novo(len(portal.pedidas), params["pagina"])],
                "totalRegistros": 10**6, "paginasRestantes": 1}

    portal.get = get
    with pytest.raises(PncpErro):
        ler(monkeypatch, portal, caminho)
    assert len(portal.pedidas) < 200


def test_pca_conta_itens_e_o_plano_pode_vir_em_pedacos(monkeypatch):
    def pedaco(plano, *itens):
        return {"idPcaPncp": plano, "itens": [{"numeroItem": i} for i in itens]}

    paginas = [[pedaco("A", 1, 2)], [pedaco("A", 3), pedaco("B", 1)]]
    pedidas = []

    def get(self, base, caminho, params, **k):
        pedidas.append(params["pagina"])
        return {"data": paginas[params["pagina"] - 1], "totalRegistros": 4,
                "paginasRestantes": 2 - params["pagina"]}

    monkeypatch.setattr(Cliente, "get", get)
    lidos = list(Cliente(Adaptativo()).paginar("https://x", "/v1/pca/atualizacao", {}, 2))
    assert lidos == paginas[0] + paginas[1] and pedidas == [1, 2]


def ler_uma(monkeypatch, caminho="/v1/pca/atualizacao"):
    return list(Cliente(Adaptativo()).paginar("https://x", caminho, {}, 2))


@pytest.mark.parametrize("dados", [
    {"data": [{"idPcaPncp": "A", "itens": [None]}], "totalRegistros": 1},
    {"data": [{"numeroControlePNCP": "1"}], "totalRegistros": "1"},
    {"data": [{"numeroControlePNCP": ["1"]}], "totalRegistros": 1},
])
def test_formato_inesperado_e_pncperro_e_nao_derruba_a_fase(monkeypatch, dados):
    monkeypatch.setattr(Cliente, "get",
                        lambda self, *a, **k: {**dados, "paginasRestantes": 0})
    with pytest.raises(PncpErro, match="formato inesperado"):
        ler_uma(monkeypatch)


@pytest.mark.parametrize("caminho", [CONTRATACOES, ATAS])
def test_releitura_vazia_nao_apaga_o_que_ja_tinha_vindo(monkeypatch, caminho):
    """Mudou no meio e, relido, o portal responde 204: engasgo, não lista vazia."""
    portal = Portal(6, 2, no_pedido(1, lambda p: p.sair(0)))
    original = portal.get
    portal.get = lambda *a, **k: original(*a, **k) if len(portal.pedidas) < 3 else None
    with pytest.raises(ListaIncompleta, match="lista incompleta em "):
        ler(monkeypatch, portal, caminho)


def test_lista_que_faltou_registro_fica_para_refazer(monkeypatch):
    """A falha chega a quem consome como as outras: pendente, não completa."""
    from datetime import date

    from motor_pncp import Config

    monkeypatch.setattr(Cliente, "get", lambda self, b, c, p, **k: {
        "data": [Portal.novo(1, 1)], "totalRegistros": 2, "paginasRestantes": 0})
    monkeypatch.setattr(Cliente, "_dormir", lambda self, s: None)
    dia = date(2026, 12, 1)
    with pytest.raises(PncpErro) as e:
        list(Motor(config=Config(repescagem_pausa=0)).atas("1", dia, dia))
    assert len(e.value.consultas_falhas) == 1


def servir(monkeypatch, paginas):
    """Páginas prontas: `paginas(numero, vez) -> (total, números)`."""
    vezes = {}

    def get(self, base, caminho, params, **k):
        n = params["pagina"]
        vezes[n] = vezes.get(n, 0) + 1
        total, numeros = paginas(n, vezes[n])
        return {"data": [Portal.novo(i, i) for i in numeros],
                "totalRegistros": total, "paginasRestantes": 4 - n}

    monkeypatch.setattr(Cliente, "get", get)
    return lambda: list(Cliente(Adaptativo()).paginar("https://x", CONTRATACOES, {}, 2))


def test_paginas_de_versoes_diferentes_da_lista_nao_passam_por_completas(monkeypatch):
    """Forma vista no portal em 22/12/2026: a última página anuncia um total
    maior que as outras, um registro (3) vem repetido e outro (4) não vem. Se a
    volta ao fim cai na versão velha, o último total (7) não prova nada."""
    velha = {1: [0, 1], 2: [2, 3], 3: [3, 5], 4: [6]}
    ler_sp = servir(monkeypatch, lambda n, vez: (8, [6, 7]) if n == 4 and vez < 3
                    else (7, velha[n]))
    with pytest.raises(PncpErro, match="7 de 8"):
        ler_sp()


def test_empate_de_data_no_corte_da_pagina(monkeypatch):
    """Empate por si só não atrapalha; se o portal o desempatar diferente a
    cada página (um repete, outro some), é falha."""
    portal = Portal(8, 2)
    for i in (3, 4):  # fim da página 2 e começo da 3
        portal.lista[i]["dataAtualizacaoGlobal"] = "000003"
    assert controles(ler(monkeypatch, portal)) == [str(i) for i in range(8)]
    assert portal.pedidas == [1, 2, 3, 4]

    troca = {1: [0, 1], 2: [2, 3], 3: [3, 5], 4: [6, 7]}
    with pytest.raises(PncpErro, match="7 de 8"):
        servir(monkeypatch, lambda n, vez: (8, troca[n]))()


@pytest.mark.parametrize("pedido", range(4, 9))
@pytest.mark.parametrize("acao", [lambda p: p.atualizar(1), lambda p: p.sair(1)],
                         ids=["vai para o fim", "sai da lista"])
def test_quem_muda_durante_a_releitura_ao_contrario(monkeypatch, acao, pedido):
    """Uma mudança leva à releitura, outra acontece dentro dela."""
    def mudar(p, i):
        if i == 1:
            p.atualizar(0)
        elif i == pedido:
            acao(p)
    portal = Portal(8, 2, mudar)
    lidos = controles(ler(monkeypatch, portal))
    assert set(lidos) >= {str(i) for i in range(8)} - portal.sairam
    assert len(portal.pedidas) > 4


def test_releitura_que_desistiu_nao_vira_completa_pela_contagem(monkeypatch):
    """Quem chegou ao teto de pedidos desistiu: a conta fechar não desfaz isso."""
    from motor_pncp import _lista

    acervo = _lista.Acervo()
    acervo.guardar(_lista.Pagina([Portal.novo(i, i) for i in range(4)], 0, 4))
    monkeypatch.setattr(_lista, "_ao_contrario", lambda *a: (acervo, False))
    paginas = {1: _lista.Pagina([Portal.novo(0, 0), Portal.novo(1, 1)], 1, 3),
               2: _lista.Pagina([Portal.novo(1, 1)], 0, 4)}  # o total sobe de 3 para 4
    _, completa = _lista.ler(paginas.__getitem__, "dataAtualizacaoGlobal", lambda: None, None)
    assert acervo.completo() and not completa
