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
        cliente(corte_lento_s=0).get(PNCP, ROTA, {}, modo_404="retry")


def test_500_rapido_continua_sendo_repetido(urlopen_fake):
    urlopen_fake.extend([http500(), http500(), http500(), http500(), http500()])
    with pytest.raises(PncpErro) as e:
        cliente(corte_lento_s=999).get(PNCP, ROTA, {}, tentativas=5)
    assert not isinstance(e.value, EstouroDeTempo)
    assert not urlopen_fake  # gastou as 5 tentativas


def test_dividir_janelas_false_mantem_o_comportamento_antigo(urlopen_fake):
    urlopen_fake.extend([http500(), http500()])
    with pytest.raises(PncpErro) as e:
        cliente(corte_lento_s=0, dividir_janelas=False).get(PNCP, ROTA, {}, tentativas=2)
    assert not isinstance(e.value, EstouroDeTempo)
    assert not urlopen_fake


def test_500_lento_em_outra_rota_continua_sendo_repetido(urlopen_fake):
    urlopen_fake.extend([http500(), http500()])
    with pytest.raises(PncpErro) as e:
        cliente(corte_lento_s=0).get(PNCP, "/v1/contratos", {}, tentativas=2)
    assert not isinstance(e.value, EstouroDeTempo)
    assert not urlopen_fake


def test_tempo_esgotado_na_rota_dividida_tambem_vira_estouro(urlopen_fake):
    urlopen_fake.append(TimeoutError("timed out"))
    with pytest.raises(EstouroDeTempo):
        cliente().get(PNCP, ROTA, {}, modo_404="retry")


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


def test_divisao_nao_conta_como_falha_para_o_disjuntor(monkeypatch):
    # limite de 1 dia: 350 → ... → 1 dia, centenas de estouros; com
    # falhas_seguidas_teto=3 o disjuntor teria parado a fase se contasse
    chamadas = []
    monkeypatch.setattr(Cliente, "baixar", baixar_com_limite(1, chamadas))
    m = Motor(config=Config(falhas_seguidas_teto=3, falhas_consecutivas_limite=2))
    assert len(list(m.contratos("1", date(2026, 1, 1), date(2026, 3, 11)))) == 70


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
