"""1.11.0: `modalidades=` restringe o laço; `contratacoes_da_uf` usa /atualizacao + uf."""
from datetime import date

import pytest

from motor_pncp import Motor
from motor_pncp._http import Cliente

DIA = date(2026, 6, 1)


def capturar(monkeypatch):
    chamadas = []

    def fake(self, url_base, caminho, consultas, tamanho_pagina, **_):
        for rotulo, params in consultas:
            chamadas.append((caminho, rotulo, params))
            yield rotulo, [], None

    monkeypatch.setattr(Cliente, "baixar", fake)
    return chamadas


def test_modalidades_restringe_o_laco(monkeypatch):
    chamadas = capturar(monkeypatch)
    list(Motor().contratacoes(123, DIA, DIA, modalidades=[14, 15]))
    assert [c[2]["codigoModalidadeContratacao"] for c in chamadas] == [14, 15]
    chamadas.clear()
    list(Motor().contratacoes_do_orgao("1", DIA, DIA, modalidades=[20]))
    assert [c[2]["codigoModalidadeContratacao"] for c in chamadas] == [20]


def test_sem_modalidades_continua_nas_20(monkeypatch):
    chamadas = capturar(monkeypatch)
    list(Motor().contratacoes(123, DIA, DIA))
    assert len(chamadas) == 20


@pytest.mark.parametrize("ruim", [[99], [], [6, 0]])
def test_modalidade_invalida_levanta(monkeypatch, ruim):
    capturar(monkeypatch)
    with pytest.raises(ValueError, match="modalidades inválidas"):
        list(Motor().contratacoes(123, DIA, DIA, modalidades=ruim))


def test_da_uf_usa_atualizacao_com_uf(monkeypatch):
    chamadas = capturar(monkeypatch)
    list(Motor().contratacoes_da_uf(" sp ", DIA, DIA, modalidades=[15, 16]))
    assert {c[0] for c in chamadas} == {"/v1/contratacoes/atualizacao"}
    assert [(c[2]["codigoModalidadeContratacao"], c[2]["uf"]) for c in chamadas] \
        == [(15, "SP"), (16, "SP")]
    assert all("codigoMunicipioIbge" not in c[2] for c in chamadas)


@pytest.mark.parametrize("ruim", ["", "S", "SPP", "S1"])
def test_da_uf_rejeita_sigla_invalida(ruim):
    with pytest.raises(ValueError, match="UF inválida"):
        list(Motor().contratacoes_da_uf(ruim, DIA, DIA))
