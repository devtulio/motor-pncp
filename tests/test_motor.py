import time
from datetime import date

import pytest

from motor_pncp._http import Cliente
from motor_pncp.configuracao import Config
from motor_pncp.dominio import MODALIDADES
from motor_pncp.excecoes import ItensIndisponiveis, PncpErro
from motor_pncp.motor import Motor
from motor_pncp.tipos import Contratacao, Item

# ── contratacoes() ─────────────────────────────────────────────────────

def test_contratacoes_gera_um_registro_tipado_por_consulta_bem_sucedida(monkeypatch):
    def baixar_fake(self, url_base, caminho, consultas, tamanho_pagina, **_):
        for nome, params in consultas:
            yield nome, [{"nome": nome}], None

    monkeypatch.setattr(Cliente, "baixar", baixar_fake)
    itens = list(Motor().contratacoes(123, date(2024, 1, 1), date(2024, 1, 1)))
    assert len(itens) == len(MODALIDADES)  # 1 janela x 20 modalidades
    assert all(isinstance(item, Contratacao) for item in itens)
    assert {item.raw["nome"] for item in itens} == set(MODALIDADES.values())


def test_contratacoes_levanta_erro_se_alguma_consulta_falhar(monkeypatch):
    """Mesmo sem o disjuntor disparar, uma janela que falhou não pode
    passar batido — quem persiste precisa saber pra não avançar a marca
    d'água sobre um buraco no acervo."""
    def baixar_fake(self, url_base, caminho, consultas, tamanho_pagina, **_):
        primeira = True
        for nome, params in consultas:
            if primeira:
                primeira = False
                yield nome, [], PncpErro("falhou uma vez")
            else:
                yield nome, [{"nome": nome}], None

    monkeypatch.setattr(Cliente, "baixar", baixar_fake)
    with pytest.raises(PncpErro):
        list(Motor().contratacoes(123, date(2024, 1, 1), date(2024, 1, 1)))


def test_contratacoes_disjuntor_para_cedo_e_preserva_o_ja_coletado(monkeypatch):
    relogio = [0.0]
    monkeypatch.setattr(time, "monotonic", lambda: relogio[0])

    def baixar_fake(self, url_base, caminho, consultas, tamanho_pagina, **_):
        for i, (nome, params) in enumerate(consultas):
            if i == 0:
                yield nome, [{"nome": nome}], None  # 1 sucesso primeiro
                continue
            relogio[0] += 200  # cada falha "custa" tempo até o disjuntor bater
            yield nome, [], PncpErro("morto")

    monkeypatch.setattr(Cliente, "baixar", baixar_fake)
    coletados = []
    with pytest.raises(PncpErro, match="parado após"):
        for item in Motor().contratacoes(123, date(2024, 1, 1), date(2024, 1, 1)):
            coletados.append(item)
    assert [c.raw["nome"] for c in coletados] == ["Leilão eletrônico"]


def test_contratacoes_usa_config_customizado_no_disjuntor(monkeypatch):
    relogio = [0.0]
    monkeypatch.setattr(time, "monotonic", lambda: relogio[0])

    def baixar_fake(self, url_base, caminho, consultas, tamanho_pagina, **_):
        for nome, params in consultas:
            relogio[0] += 1  # bem menos que o sem_sucesso_limite default
            yield nome, [], PncpErro("morto")

    monkeypatch.setattr(Cliente, "baixar", baixar_fake)
    cfg = Config(falhas_consecutivas_limite=2, sem_sucesso_limite=1)
    with pytest.raises(PncpErro, match="parado após 2 falhas"):
        list(Motor(config=cfg).contratacoes(123, date(2024, 1, 1), date(2024, 1, 1)))


# ── contratos / atas / pca (fase por CNPJ) ──────────────────────────────

def test_contratos_gera_registros_tipados(monkeypatch):
    from motor_pncp.tipos import Contrato

    def baixar_fake(self, url_base, caminho, consultas, tamanho_pagina, **_):
        assert caminho == "/v1/contratos/atualizacao"
        for rotulo, params in consultas:
            assert params["cnpjOrgao"] == "123"
            yield rotulo, [{"id": rotulo}], None

    monkeypatch.setattr(Cliente, "baixar", baixar_fake)
    resultado = list(Motor().contratos("123", date(2024, 1, 1), date(2024, 1, 1)))
    assert len(resultado) == 1
    assert isinstance(resultado[0], Contrato)


def test_atas_gera_registros_tipados(monkeypatch):
    from motor_pncp.tipos import Ata

    def baixar_fake(self, url_base, caminho, consultas, tamanho_pagina, **_):
        assert caminho == "/v1/atas/atualizacao"
        for rotulo, params in consultas:
            assert params["cnpj"] == "123"
            yield rotulo, [{"id": rotulo}], None

    monkeypatch.setattr(Cliente, "baixar", baixar_fake)
    resultado = list(Motor().atas("123", date(2024, 1, 1), date(2024, 1, 1)))
    assert len(resultado) == 1
    assert isinstance(resultado[0], Ata)


def test_pca_usa_chaves_de_data_proprias_e_respeita_data_minima(monkeypatch):
    from motor_pncp.dominio import DATA_INICIO_PCA
    from motor_pncp.tipos import PlanoPca

    vistos = []

    def baixar_fake(self, url_base, caminho, consultas, tamanho_pagina, **_):
        assert caminho == "/v1/pca/atualizacao"
        for rotulo, params in consultas:
            vistos.append(params)
            assert "dataInicio" in params and "dataFim" in params
            yield rotulo, [{"itens": [{"numeroItem": 1}]}], None

    monkeypatch.setattr(Cliente, "baixar", baixar_fake)
    resultado = list(Motor().pca("123", date(2020, 1, 1), DATA_INICIO_PCA))
    assert len(resultado) == 1
    assert isinstance(resultado[0], PlanoPca)
    assert resultado[0].itens == [{"numeroItem": 1}]
    # data pedida era anterior ao mínimo do endpoint — foi ajustada pra ele
    assert vistos[0]["dataInicio"] == DATA_INICIO_PCA.strftime("%Y%m%d")


def test_pca_nao_consulta_nada_se_janela_inteira_e_anterior_ao_minimo(monkeypatch):
    from datetime import timedelta

    from motor_pncp.dominio import DATA_INICIO_PCA

    def baixar_fake(self, url_base, caminho, consultas, tamanho_pagina, **_):
        raise AssertionError("não deveria consultar nada")

    monkeypatch.setattr(Cliente, "baixar", baixar_fake)
    fim = DATA_INICIO_PCA - timedelta(days=1)
    resultado = list(Motor().pca("123", date(2019, 1, 1), fim))
    assert resultado == []


# ── itens_da_compra() ────────────────────────────────────────────────────

def test_itens_da_compra_pagina_vazia_apos_pagina_cheia_e_fim(monkeypatch):
    """Múltiplo exato de 100 itens: a página cheia obriga a pedir a
    próxima, que vem `[]` legitimamente (portal verificado: além do fim é
    200 com array vazio). A guarda antiga condenava essas contratações a
    PncpErro pra sempre — achado de teste de propriedade."""
    pagina_cheia = [{"numeroItem": i} for i in range(100)]
    respostas = iter([pagina_cheia, []])
    monkeypatch.setattr(
        Cliente, "get",
        lambda self, *a, **k: next(respostas))
    assert len(list(Motor().itens_da_compra("1", 2024, 1))) == 100


def test_itens_da_compra_pagina_1_vazia_e_legitima(monkeypatch):
    monkeypatch.setattr(Cliente, "get", lambda self, *a, **k: [])
    assert list(Motor().itens_da_compra("1", 2024, 1)) == []


# ── contar_contratacoes() ────────────────────────────────────────────────

def test_contar_contratacoes_404_persistente_marca_parcial(monkeypatch):
    """`modo_404="retry"` faltava aqui — um 404 transitório do portal
    virava 0 silencioso, sem marcar `parcial`, violando o próprio
    contrato da função."""
    monkeypatch.setattr(
        Cliente, "get",
        lambda self, *a, **k: (_ for _ in ()).throw(PncpErro("HTTP 404")))
    resultado = Motor().contar_contratacoes(123, date(2024, 1, 1), date(2024, 1, 1))
    assert resultado["parcial"] is True
    assert resultado["total"] == 0


# ── sonda() ──────────────────────────────────────────────────────────────

def test_sonda_uma_tentativa_em_atas_e_devolve_tempo(monkeypatch):
    visto = {}

    def get_fake(self, url_base, caminho, params, **kw):
        visto.update(caminho=caminho, params=params, kw=kw)
        return {"data": [], "paginasRestantes": 0}

    monkeypatch.setattr(Cliente, "get", get_fake)
    t = Motor().sonda()
    assert t >= 0
    assert visto["caminho"] == "/v1/atas"
    assert visto["kw"]["tentativas"] == 1  # sonda não paga escada de retry
    assert visto["params"]["tamanhoPagina"] == 10


def test_sonda_propaga_pncperro(monkeypatch):
    def get_fake(self, *a, **k):
        raise PncpErro("HTTP 503")

    monkeypatch.setattr(Cliente, "get", get_fake)
    with pytest.raises(PncpErro):
        Motor().sonda()


# ── ipca() ───────────────────────────────────────────────────────────────

def test_ipca_usa_o_cliente_e_gera_competencias(monkeypatch):
    from motor_pncp import ipca
    monkeypatch.setattr(
        Cliente, "get",
        lambda self, *a, **k: [{"data": "01/01/2026", "valor": "0.5"}])
    assert list(ipca()) == [{"competencia": "2026-01", "variacao": 0.5}]


def test_ipca_none_nao_quebra(monkeypatch):
    from motor_pncp import ipca
    monkeypatch.setattr(Cliente, "get", lambda self, *a, **k: None)
    assert list(ipca()) == []


def test_ipca_propaga_pncperro_do_cliente(monkeypatch):
    from motor_pncp import ipca

    def get_fake(self, *a, **k):
        raise PncpErro("BCB fora do ar")

    monkeypatch.setattr(Cliente, "get", get_fake)
    with pytest.raises(PncpErro, match="BCB fora do ar"):
        list(ipca())


def test_ipca_nao_suja_o_adaptativo_do_motor(monkeypatch):
    """Motivo de sair do Motor: falha do BCB contava como bloqueio do
    PNCP e derrubava o paralelismo da coleta seguinte."""
    from motor_pncp import ipca

    def get_fake(self, *a, **k):
        self._adaptativo.registrar_bloqueio()
        raise PncpErro("BCB fora do ar")

    monkeypatch.setattr(Cliente, "get", get_fake)
    motor = Motor()
    with pytest.raises(PncpErro):
        list(ipca())
    assert motor._adaptativo.bloqueios_recentes() == 0


def test_motor_ipca_deprecado_avisa_e_delega(monkeypatch):
    monkeypatch.setattr(
        Cliente, "get",
        lambda self, *a, **k: [{"data": "01/02/2026", "valor": "0.1"}])
    with pytest.warns(DeprecationWarning, match="motor_pncp.ipca"):
        resultado = list(Motor().ipca())
    assert resultado == [{"competencia": "2026-02", "variacao": 0.1}]


# ── itens_e_resultados() ─────────────────────────────────────────────────

def test_itens_e_resultados_busca_resultado_so_dos_itens_com_resultado(monkeypatch):
    contratacao = {"orgao_cnpj": "1", "ano": 2024, "sequencial": 1}
    itens = [Item({"numeroItem": 1, "temResultado": True}),
            Item({"numeroItem": 2, "temResultado": False})]
    monkeypatch.setattr(Motor, "itens_da_compra",
                        lambda self, cnpj, ano, seq: iter(itens))
    chamados = []

    def resultado_fake(self, cnpj, ano, seq, numero_item, pacing=True):
        chamados.append(numero_item)
        return {"vencedor": "x"}

    monkeypatch.setattr(Motor, "resultado_do_item", resultado_fake)
    m = Motor()
    [(c, pares)] = list(m.itens_e_resultados([contratacao]))
    assert chamados == [1]
    assert pares == [(itens[0], {"vencedor": "x"}), (itens[1], None)]


def test_itens_e_resultados_respeita_filtro_pendente(monkeypatch):
    contratacao = {"orgao_cnpj": "1", "ano": 2024, "sequencial": 1}
    itens = [Item({"numeroItem": 1, "temResultado": True}),
            Item({"numeroItem": 2, "temResultado": True})]
    monkeypatch.setattr(Motor, "itens_da_compra",
                        lambda self, cnpj, ano, seq: iter(itens))
    chamados = []
    monkeypatch.setattr(Motor, "resultado_do_item",
                        lambda self, cnpj, ano, seq, n, pacing=True:
                        chamados.append(n) or {"vencedor": "x"})

    def pendente(c, item):
        return item.numero_item == 1

    m = Motor()
    [(c, pares)] = list(m.itens_e_resultados([contratacao], pendente=pendente))
    assert chamados == [1]
    assert [item.numero_item for item, _ in pares] == [1]


def test_itens_e_resultados_continua_apos_404_de_uma_contratacao(monkeypatch):
    boa = {"orgao_cnpj": "1", "ano": 2024, "sequencial": 1, "id": "boa"}
    ruim = {"orgao_cnpj": "2", "ano": 2024, "sequencial": 2, "id": "ruim"}

    def itens_da_compra_fake(self, cnpj, ano, seq):
        if cnpj == "2":
            raise ItensIndisponiveis("404")
        return iter([])

    monkeypatch.setattr(Motor, "itens_da_compra", itens_da_compra_fake)
    erros = []
    m = Motor()
    resultado = list(m.itens_e_resultados(
        [ruim, boa], on_erro=lambda c, e: erros.append(c["id"])))
    assert [c["id"] for c, _ in resultado] == ["boa"]
    assert erros == ["ruim"]


# ── termos_aditivos() ────────────────────────────────────────────────────

def test_termos_aditivos_pula_chamada_cara_quando_quantidade_e_zero(monkeypatch):
    contrato = {"orgao_cnpj": "1", "ano": 2024, "sequencial": 1}
    monkeypatch.setattr(Motor, "_quantidade_termos", lambda self, *a: 0)

    def termos_fake(self, *a):
        raise AssertionError("não deveria buscar termos sem quantidade")

    monkeypatch.setattr(Motor, "_termos_do_contrato", termos_fake)
    [(c, termos)] = list(Motor().termos_aditivos([contrato]))
    assert termos == []


def test_termos_aditivos_busca_quando_ha_quantidade(monkeypatch):
    from motor_pncp.tipos import TermoAditivo

    contrato = {"orgao_cnpj": "1", "ano": 2024, "sequencial": 1}
    monkeypatch.setattr(Motor, "_quantidade_termos", lambda self, *a: 2)
    monkeypatch.setattr(Motor, "_termos_do_contrato",
                        lambda self, *a: [{"sequencialTermoContrato": 1},
                                          {"sequencialTermoContrato": 2}])
    [(c, termos)] = list(Motor().termos_aditivos([contrato]))
    assert len(termos) == 2
    assert all(isinstance(t, TermoAditivo) for t in termos)


def _portal_de_termos(monkeypatch, quantidade, respostas):
    """`respostas`: página pedida (None = sem parâmetros) → sequenciais."""
    pedidas = []

    def get_fake(self, base, caminho, params, **k):
        if caminho.endswith("/quantidade"):
            return quantidade
        pagina = params.get("pagina")
        pedidas.append(pagina)
        return [{"sequencialTermoContrato": n} for n in respostas.get(pagina, [])] or None

    monkeypatch.setattr(Cliente, "get", get_fake)
    return pedidas


@pytest.mark.parametrize("quantidade, respostas, esperados, paginas", [
    (2, {None: [1, 2]}, [1, 2], [None]),                     # completa: nenhuma chamada a mais
    (1, {None: [1, 2]}, [1, 2], [None]),                     # veio mais que o anunciado: segue
    (5, {None: [1, 2], 1: [1, 2], 2: [3, 4], 3: [5]}, [1, 2, 3, 4, 5], [None, 1, 2, 3]),
    (3, {None: [1], 1: [2], 2: [3]}, [1, 2, 3], [None, 1, 2]),  # página curta não é fim
])
def test_termos_aditivos_completa_lista_menor_que_a_quantidade(
        monkeypatch, caplog, quantidade, respostas, esperados, paginas):
    pedidas = _portal_de_termos(monkeypatch, quantidade, respostas)
    contrato = {"orgao_cnpj": "1", "ano": 2024, "sequencial": 7}
    [(_, termos)] = list(Motor().termos_aditivos([contrato]))
    assert [t.raw["sequencialTermoContrato"] for t in termos] == esperados
    assert pedidas == paginas
    assert not caplog.records


@pytest.mark.parametrize("respostas, paginas", [
    ({None: [1, 2], 1: [1, 2]}, [None, 1, 2]),                            # página 2 vazia
    # portal ignora `pagina` e troca a ordem: para no teto, não repete para sempre
    ({None: [1, 2], **{n: [1, 2][::(-1) ** n] for n in range(1, 50)}}, [None, 1, 2, 3, 4]),
])
def test_termos_aditivos_avisa_e_entrega_o_que_veio_se_ainda_faltar(
        monkeypatch, caplog, respostas, paginas):
    pedidas = _portal_de_termos(monkeypatch, 3, respostas)
    contrato = {"orgao_cnpj": "1", "ano": 2024, "sequencial": 7}
    [(_, termos)] = list(Motor().termos_aditivos([contrato]))
    assert len(termos) == 2 and pedidas == paginas
    assert [(r.levelname, r.getMessage()) for r in caplog.records] == [
        ("WARNING", "termos do contrato 1/2024/7 incompletos: 2 de 3")]


def test_termos_aditivos_404_numa_pagina_entrega_o_que_veio_com_aviso(monkeypatch, caplog):
    def get_fake(self, base, caminho, params, **k):
        if caminho.endswith("/quantidade"):
            return 3
        if params:
            raise ItensIndisponiveis("404")
        return [{"sequencialTermoContrato": n} for n in (1, 2)]

    monkeypatch.setattr(Cliente, "get", get_fake)
    erros = []
    [(_, termos)] = list(Motor().termos_aditivos(
        [{"orgao_cnpj": "1", "ano": 2024, "sequencial": 7}],
        on_erro=lambda c, e: erros.append(e)))
    assert len(termos) == 2 and not erros
    [aviso] = caplog.records
    assert aviso.getMessage() == "termos do contrato 1/2024/7 incompletos: 2 de 3"
    assert aviso.args[:3] == ("1", 2024, 7)  # há quem leia estes argumentos


def test_termos_aditivos_falha_na_pagina_nao_vira_lista_parcial(monkeypatch):
    """Falha ≠ ausência: o contrato vai para `on_erro` e o seguinte segue."""
    def get_fake(self, base, caminho, params, **k):
        if caminho.endswith("/quantidade"):
            return 2
        if params:
            raise PncpErro("HTTP 503")
        return [{"sequencialTermoContrato": n} for n in ([1] if "/7/" in caminho else [1, 2])]

    monkeypatch.setattr(Cliente, "get", get_fake)
    contratos = [{"orgao_cnpj": "1", "ano": 2024, "sequencial": s} for s in (7, 8)]
    erros = []
    saida = list(Motor().termos_aditivos(
        contratos, on_erro=lambda c, e: erros.append(c["sequencial"])))
    assert erros == [7]
    assert [(c["sequencial"], len(t)) for c, t in saida] == [(8, 2)]


def test_termos_aditivos_continua_apos_falha_de_um_contrato(monkeypatch):
    boa = {"orgao_cnpj": "1", "ano": 2024, "sequencial": 1, "id": "boa"}
    ruim = {"orgao_cnpj": "2", "ano": 2024, "sequencial": 2, "id": "ruim"}

    def quantidade_fake(self, cnpj, ano, seq):
        if cnpj == "2":
            raise ItensIndisponiveis("404")
        return 0

    monkeypatch.setattr(Motor, "_quantidade_termos", quantidade_fake)
    erros = []
    resultado = list(Motor().termos_aditivos(
        [ruim, boa], on_erro=lambda c, e: erros.append(c["id"])))
    assert [c["id"] for c, _ in resultado] == ["boa"]
    assert erros == ["ruim"]
