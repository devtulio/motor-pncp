"""Estouro de tempo do servidor em /atualizacao por CNPJ: não repete a mesma
janela, divide ao meio (medido em 17/12/2026: 500 em ~51 s, não cacheado)."""
import urllib.error
from datetime import date, datetime, timedelta

import pytest

from motor_pncp._http import Cliente
from motor_pncp._resiliencia import Adaptativo
from motor_pncp.configuracao import Config
from motor_pncp.dominio import amd
from motor_pncp.excecoes import EstouroDeTempo, PncpErro
from motor_pncp.motor import Motor
from motor_pncp.tipos import Contrato

PNCP = "https://pncp.gov.br/api/consulta"
ROTA = "/v1/contratos/atualizacao"
CHAVES = ("dataInicial", "dataFinal")
SEMANA = {"dataInicial": "20261210", "dataFinal": "20261216"}
UM_DIA = {"dataInicial": "20261216", "dataFinal": "20261216"}


def http500():
    return urllib.error.HTTPError("http://x", 500, "erro", {}, None)


def cliente(**cfg):
    return Cliente(Adaptativo(), config=Config(**cfg))


# ── _metades ─────────────────────────────────────────────────────────────

@pytest.mark.parametrize("dias", [2, 3, 4, 30, 364])
def test_metades_cobrem_exatamente_a_janela_sem_sobrepor(dias):
    a = date(2026, 1, 1)
    b = a + timedelta(days=dias - 1)
    p = {"cnpjOrgao": "1", "dataInicial": amd(a), "dataFinal": amd(b)}
    (_, p1), (_, p2) = Motor._metades(p, CHAVES)
    assert p1["dataInicial"] == amd(a) and p2["dataFinal"] == amd(b)
    fim1 = date(int(p1["dataFinal"][:4]), int(p1["dataFinal"][4:6]), int(p1["dataFinal"][6:]))
    assert p2["dataInicial"] == amd(fim1 + timedelta(days=1))
    assert p1["cnpjOrgao"] == p2["cnpjOrgao"] == "1"


def test_janela_de_um_dia_nao_divide():
    d = amd(date(2026, 1, 1))
    assert Motor._metades({"dataInicial": d, "dataFinal": d}, CHAVES) is None


# ── Cliente.get ──────────────────────────────────────────────────────────

def test_500_lento_na_rota_dividida_levanta_estouro_sem_repetir(urlopen_fake):
    urlopen_fake.append(http500())  # só uma resposta programada: repetir falharia o teste
    with pytest.raises(EstouroDeTempo):
        cliente(corte_lento_s=0).get(PNCP, ROTA, SEMANA, modo_404="retry")


def test_500_rapido_continua_sendo_repetido(urlopen_fake):
    urlopen_fake.extend([http500(), http500(), http500(), http500(), http500()])
    with pytest.raises(PncpErro) as e:
        cliente(corte_lento_s=999).get(PNCP, ROTA, SEMANA, tentativas=5)
    assert not isinstance(e.value, EstouroDeTempo)
    assert not urlopen_fake  # gastou as 5 tentativas


def test_dividir_janelas_false_mantem_o_comportamento_antigo(urlopen_fake):
    urlopen_fake.extend([http500(), http500()])
    with pytest.raises(PncpErro) as e:
        cliente(corte_lento_s=0, dividir_janelas=False).get(PNCP, ROTA, SEMANA, tentativas=2)
    assert not isinstance(e.value, EstouroDeTempo)
    assert not urlopen_fake


def test_500_lento_em_outra_rota_continua_sendo_repetido(urlopen_fake):
    urlopen_fake.extend([http500(), http500()])
    with pytest.raises(PncpErro) as e:
        cliente(corte_lento_s=0).get(PNCP, "/v1/contratos", SEMANA, tentativas=2)
    assert not isinstance(e.value, EstouroDeTempo)
    assert not urlopen_fake


def test_tempo_esgotado_na_leitura_tambem_vira_estouro(urlopen_fake):
    urlopen_fake.append(TimeoutError("timed out"))
    with pytest.raises(EstouroDeTempo):
        cliente().get(PNCP, ROTA, SEMANA, modo_404="retry")


def test_janela_de_um_dia_gasta_a_escada_e_so_entao_vira_estouro(urlopen_fake):
    # sem o que dividir, 500 lento e timeout seguem o retry de sempre; esgotada
    # a escada, o consumidor recebe EstouroDeTempo (e não um PncpErro genérico)
    urlopen_fake.extend([TimeoutError("timed out"), http500(), http500()])
    with pytest.raises(EstouroDeTempo):
        cliente(corte_lento_s=0).get(PNCP, ROTA, UM_DIA, tentativas=3)
    assert not urlopen_fake  # as 3 tentativas foram gastas


def test_janela_de_um_dia_com_timeout_final_vira_estouro(urlopen_fake):
    urlopen_fake.extend([TimeoutError("timed out")] * 2)
    with pytest.raises(EstouroDeTempo):
        cliente().get(PNCP, ROTA, UM_DIA, tentativas=2)
    assert not urlopen_fake


def test_janela_de_um_dia_com_500_rapido_segue_erro_comum(urlopen_fake):
    urlopen_fake.extend([http500()] * 2)
    with pytest.raises(PncpErro) as e:
        cliente(corte_lento_s=999).get(PNCP, ROTA, UM_DIA, tentativas=2)
    assert not isinstance(e.value, EstouroDeTempo)


def test_outra_rota_com_timeout_final_segue_erro_comum(urlopen_fake):
    urlopen_fake.extend([TimeoutError("timed out")] * 2)
    with pytest.raises(PncpErro) as e:
        cliente().get(PNCP, "/v1/contratos", UM_DIA, tentativas=2)
    assert not isinstance(e.value, EstouroDeTempo)


def test_timeout_de_conexao_nao_divide_a_janela(urlopen_fake):
    # tempo esgotado ao CONECTAR chega embrulhado em URLError: é rede/WAF
    urlopen_fake.extend([urllib.error.URLError(TimeoutError("timed out"))] * 2)
    with pytest.raises(PncpErro) as e:
        cliente().get(PNCP, ROTA, SEMANA, tentativas=2)
    assert not isinstance(e.value, EstouroDeTempo)
    assert not urlopen_fake


def test_janela_de_30s_responde_em_40s_na_folha_usando_o_prazo_maior(urlopen_fake):
    # regressão da revisão: o 1º prazo (30 s) não pode condenar a folha de 1 dia
    prazos = []

    def fake(req, timeout=None):
        prazos.append(timeout)
        if timeout < 40:
            raise TimeoutError("timed out")
        from conftest import resposta_json
        return resposta_json({"data": [], "paginasRestantes": 0})

    import urllib.request
    urllib.request.urlopen = fake  # urlopen_fake restaura no fim do teste
    cliente().get(PNCP, ROTA, UM_DIA, tentativas=5)
    assert prazos[:2] == [30, 45]


# ── Motor: divisão ───────────────────────────────────────────────────────

def baixar_com_limite(limite_dias, chamadas):
    """`Cliente.baixar` falso: janela maior que `limite_dias` estoura o
    tempo; as demais devolvem um contrato por dia da janela."""

    def fake(self, url_base, caminho, consultas, tamanho_pagina, **_):
        for rotulo, p in consultas:
            a = datetime.strptime(p["dataInicial"], "%Y%m%d").date()
            b = datetime.strptime(p["dataFinal"], "%Y%m%d").date()
            dias = (b - a).days + 1
            chamadas.append(dias)
            if dias > limite_dias:
                yield rotulo, [], EstouroDeTempo("HTTP 500 após 51s"), {}
            else:
                yield rotulo, [{"numeroControlePNCP": f"{p['dataInicial']}-{i}"}
                               for i in range(dias)], None, {}

    return fake


def test_janela_que_estoura_e_dividida_e_nenhum_dia_se_perde(monkeypatch):
    chamadas = []
    monkeypatch.setattr(Cliente, "baixar", baixar_com_limite(40, chamadas))
    eventos = []
    m = Motor(evento=eventos.append)
    ini, fim = date(2026, 1, 1), date(2026, 12, 16)  # 350 dias, 1 janela
    registros = list(m.contratos("46634317000180", ini, fim))
    assert all(isinstance(r, Contrato) for r in registros)
    assert len(registros) == 350  # um por dia: nenhum buraco, nenhuma duplicata
    assert max(c for c in chamadas if c <= 40) <= 40
    divididas = [e for e in eventos if e["tipo"] == "janela_dividida"]
    assert divididas and all(len(e["metades"]) == 2 for e in divididas)
    assert not [e for e in eventos if e["tipo"] in ("repescagem", "disjuntor")]


def test_portal_travado_para_no_disjuntor_sem_consultar_a_arvore_inteira(monkeypatch):
    # todo pedido estoura o tempo: sem a divisão contar no disjuntor, 1 ano
    # viraria ~325 pedidos antes de desistir (achado da revisão adversarial)
    chamadas = []
    monkeypatch.setattr(Cliente, "baixar", baixar_com_limite(0, chamadas))
    eventos = []
    m = Motor(config=Config(falhas_seguidas_teto=6), evento=eventos.append)
    with pytest.raises(PncpErro):
        list(m.contratos("1", date(2026, 1, 1), date(2026, 12, 16)))
    assert len(chamadas) <= 12
    assert any(e["tipo"] == "disjuntor" for e in eventos)


def test_divisao_que_acaba_dando_certo_nao_para_o_disjuntor(monkeypatch):
    chamadas = []
    monkeypatch.setattr(Cliente, "baixar", baixar_com_limite(45, chamadas))
    eventos = []
    m = Motor(evento=eventos.append)  # limites padrão
    assert len(list(m.contratos("1", date(2026, 1, 1), date(2026, 12, 16)))) == 350
    assert not [e for e in eventos if e["tipo"] == "disjuntor"]


def test_consulta_dividida_nao_aparece_como_falha_nos_eventos(monkeypatch):
    chamadas = []
    monkeypatch.setattr(Cliente, "baixar", baixar_com_limite(40, chamadas))
    eventos = []
    list(Motor(evento=eventos.append).contratos("1", date(2026, 1, 1), date(2026, 3, 1)))
    fins = [e for e in eventos if e["tipo"] == "consulta_fim"]
    divididas = [e for e in fins if e["dividida"]]
    assert divididas and all(e["erro"] is None for e in divididas)
    assert all(e["erro"] is None for e in fins)


def test_refazer_tambem_divide_a_janela(monkeypatch):
    # a 1ª rodada falha com erro comum; no `refazer` a janela estoura e tem de
    # ser dividida (achado da revisão: o `refazer` não levava `dividir`)
    estado = {"refazendo": False}
    chamadas = []

    def fake(self, url_base, caminho, consultas, tamanho_pagina, **_):
        for rotulo, p in consultas:
            if not estado["refazendo"]:
                yield rotulo, [], PncpErro("HTTP 503"), {}
                continue
            a = datetime.strptime(p["dataInicial"], "%Y%m%d").date()
            b = datetime.strptime(p["dataFinal"], "%Y%m%d").date()
            dias = (b - a).days + 1
            chamadas.append(dias)
            if dias > 5:
                yield rotulo, [], EstouroDeTempo("estouro"), {}
            else:
                yield rotulo, [{"numeroControlePNCP": f"{p['dataInicial']}-{i}"}
                               for i in range(dias)], None, {}

    monkeypatch.setattr(Cliente, "baixar", fake)
    m = Motor()
    with pytest.raises(PncpErro) as e:
        list(m.contratos("1", date(2026, 1, 1), date(2026, 1, 10)))
    estado["refazendo"] = True
    assert len(list(m.refazer(e.value))) == 10 and chamadas[0] == 10 and max(chamadas[1:]) <= 5


def test_um_dia_que_estoura_vira_erro_especifico_depois_da_repescagem(monkeypatch):
    chamadas = []
    monkeypatch.setattr(Cliente, "baixar", baixar_com_limite(0, chamadas))  # nem 1 dia passa
    eventos = []
    m = Motor(evento=eventos.append)
    with pytest.raises(EstouroDeTempo) as e:
        list(m.contratos("1", date(2026, 1, 1), date(2026, 1, 4)))
    assert len(e.value.consultas_falhas) == 4  # as 4 janelas de 1 dia, prontas p/ refazer
    assert [e_["tipo"] for e_ in eventos].count("repescagem") == 1


def test_erro_comum_continua_sendo_pncperro_simples(monkeypatch):
    def fake(self, url_base, caminho, consultas, tamanho_pagina, **_):
        for rotulo, _p in consultas:
            yield rotulo, [], PncpErro("HTTP 503"), {}

    monkeypatch.setattr(Cliente, "baixar", fake)
    with pytest.raises(PncpErro) as e:
        list(Motor().contratos("1", date(2026, 1, 1), date(2026, 1, 2)))
    assert not isinstance(e.value, EstouroDeTempo)


def test_dividir_janelas_false_nao_divide(monkeypatch):
    chamadas = []
    monkeypatch.setattr(Cliente, "baixar", baixar_com_limite(40, chamadas))
    with pytest.raises(PncpErro):
        list(Motor(config=Config(dividir_janelas=False)).contratos(
            "1", date(2026, 1, 1), date(2026, 3, 1)))
    assert chamadas.count(60) >= 1 and all(c == 60 for c in chamadas)


def test_consulta_fim_traz_feitas_que_nao_passa_de_total(monkeypatch):
    chamadas = []
    monkeypatch.setattr(Cliente, "baixar", baixar_com_limite(10, chamadas))
    eventos = []
    list(Motor(evento=eventos.append).contratos("1", date(2026, 1, 1), date(2026, 3, 1)))
    fins = [e for e in eventos if e["tipo"] == "consulta_fim"]
    assert any(e["indice"] > e["total"] for e in fins)  # a razão do campo
    assert all(e["feitas"] <= e["total"] for e in fins)
    assert fins[-1]["feitas"] == fins[-1]["total"]


@pytest.mark.parametrize("falha", ["timeout", "500_lento"])
def test_divisao_deixa_uma_linha_de_log_por_requisicao(urlopen_fake, caplog, falha):
    # contrato do log (1.8.2): quem mede o PNCP pelo logger conta cada
    # requisição; a que vira divisão não pode sumir
    import logging
    urlopen_fake.append(TimeoutError("timed out") if falha == "timeout" else http500())
    with caplog.at_level(logging.DEBUG, logger="motor_pncp"):
        with pytest.raises(EstouroDeTempo):
            cliente(corte_lento_s=0).get(PNCP, ROTA, SEMANA, modo_404="retry")
    linhas = [r for r in caplog.records if r.name == "motor_pncp"]
    assert len(linhas) == 1 and linhas[0].levelno == logging.WARNING
    assert "após 1 tentativa(s)" in linhas[0].getMessage()
    assert "api/consulta" in linhas[0].getMessage() or ROTA in linhas[0].getMessage()
