"""Lista que não fecha é falha da consulta, não portal fora do ar (1.18.0)."""
import time
from datetime import date

import pytest

from motor_pncp import Config, EstouroDeTempo, ListaIncompleta, Motor, PncpErro
from motor_pncp._http import Cliente
from motor_pncp.dominio import MODALIDADES

DIA = date(2026, 12, 1)
CFG = Config(falhas_consecutivas_limite=5, sem_sucesso_limite=600,
             falhas_seguidas_teto=10, repescagem_pausa=0)


def fase(monkeypatch, responder):
    """Roda `contratacoes`; `responder(posição, passada) -> erro|None`. Cada
    consulta leva 3 min. Devolve (erro da fase, eventos, consultas feitas)."""
    relogio, passada, feitas, eventos = [0.0], [0], [], []
    monkeypatch.setattr(time, "monotonic", lambda: relogio[0])
    monkeypatch.setattr(Cliente, "_dormir", lambda self, s: None)

    def baixar(self, base, caminho, consultas, tamanho, **_):
        passada[0] += 1
        for rotulo, _params in consultas:
            relogio[0] += 180
            feitas.append(str(rotulo))
            yield rotulo, [], responder(rotulo.indice, passada[0])

    monkeypatch.setattr(Cliente, "baixar", baixar)
    motor = Motor(config=CFG, evento=lambda e: eventos.append(e["tipo"]))
    with pytest.raises(PncpErro) as e:
        list(motor.contratacoes(123, DIA, DIA))
    assert "consulta_fim" in eventos  # o aviso funciona: «sem disjuntor» quer dizer algo
    return e.value, eventos, feitas


def test_lista_incompleta_nao_para_a_fase_como_portal_mudo(monkeypatch):
    erro, eventos, feitas = fase(monkeypatch, lambda i, p: ListaIncompleta("6 de 7"))
    assert "disjuntor" not in eventos
    assert len(feitas) == 2 * len(MODALIDADES)
    assert type(erro) is ListaIncompleta
    assert len(erro.consultas_falhas) == len(MODALIDADES)


@pytest.mark.parametrize("cada", [2, 5])
def test_lista_incompleta_no_meio_nao_segura_a_parada_do_portal_ruim(monkeypatch, cada):
    """Nada entregue e falhas de verdade: para, com ou sem listas no meio."""
    _, eventos, feitas = fase(monkeypatch, lambda i, p: (
        ListaIncompleta("6 de 7") if i % cada == 0 else PncpErro("HTTP 500")))
    assert "disjuntor" in eventos and len(feitas) <= 10


def test_falhas_espalhadas_entre_listas_incompletas_nao_param_antes_do_limite(monkeypatch):
    _, eventos, feitas = fase(monkeypatch, lambda i, p: (
        PncpErro("HTTP 500") if (p, i) in {(1, 3), (1, 9), (2, 3), (2, 9)}
        else ListaIncompleta("6 de 7")))
    assert "disjuntor" not in eventos and len(feitas) == 2 * len(MODALIDADES)


@pytest.mark.parametrize("vazia", [
    None, {"data": [], "totalRegistros": 2, "paginasRestantes": 0}], ids=["204", "200 vazio"])
def test_pagina_vazia_no_meio_e_lista_incompleta(monkeypatch, vazia):
    monkeypatch.setattr(Cliente, "get", lambda self, b, c, p, **k: vazia if p["pagina"] > 1
                        else {"data": [{"numeroControlePNCP": "1"}], "totalRegistros": 2,
                              "paginasRestantes": 1})
    monkeypatch.setattr(Cliente, "_dormir", lambda self, s: None)
    with pytest.raises(PncpErro) as e:
        list(Motor(config=CFG).atas("1", DIA, DIA))
    assert type(e.value) is ListaIncompleta and len(e.value.consultas_falhas) == 1


def test_portal_mudo_segue_parando_a_fase_com_a_falha_do_momento(monkeypatch):
    erro, eventos, feitas = fase(monkeypatch, lambda i, p: (
        ListaIncompleta("6 de 7") if i == 0 else PncpErro(f"HTTP 503 na {i}")))
    assert "disjuntor" in eventos and len(feitas) == 6
    assert type(erro) is PncpErro
    assert "parado após 5 falhas" in str(erro) and "HTTP 503 na 5" in str(erro)


def test_mensagem_final_e_da_consulta_que_sobrou(monkeypatch):
    erro, _, _ = fase(monkeypatch, lambda i, p: (
        PncpErro("HTTP 429") if (i, p) == (0, 1)
        else ListaIncompleta(f"passada {p}") if i == 7 else None))
    rotulo = erro.consultas_falhas[0][0]
    assert len(erro.consultas_falhas) == 1
    assert str(erro).endswith(f"— {rotulo}: passada 2")
    assert type(erro) is ListaIncompleta


@pytest.mark.parametrize("outro", [PncpErro("HTTP 500"), EstouroDeTempo("51 s")])
def test_falhas_misturadas_saem_como_pncperro(monkeypatch, outro):
    erro, _, _ = fase(monkeypatch, lambda i, p: {
        2: ListaIncompleta("6 de 7"), 3: outro}.get(i))
    assert type(erro) is PncpErro and len(erro.consultas_falhas) == 2


def test_refazer_aceita_o_erro_de_lista_incompleta(monkeypatch):
    erro, _, _ = fase(monkeypatch, lambda i, p: ListaIncompleta("x") if i == 1 else None)
    monkeypatch.setattr(Cliente, "baixar", lambda self, b, c, consultas, t, **_: (
        (r, [{"n": 1}], None) for r, _p in consultas))
    assert len(list(Motor(config=CFG).refazer(erro))) == 1


def test_consulta_nem_tentada_nao_herda_o_tipo_das_outras(monkeypatch):
    erro, eventos, feitas = fase(monkeypatch, lambda i, p: EstouroDeTempo("51 s"))
    assert "disjuntor" in eventos and len(feitas) < len(MODALIDADES)
    assert type(erro) is PncpErro  # do resto não se sabe nada


def test_sobrando_varias_a_mensagem_e_a_da_primeira_da_lista(monkeypatch):
    erro, _, _ = fase(monkeypatch, lambda i, p: PncpErro(f"na {i}") if i in (3, 7) else None)
    assert str(erro).endswith(f"— {erro.consultas_falhas[0][0]}: na 3")


def test_parada_durante_a_divisao_diz_qual_janela_estourou(monkeypatch):
    monkeypatch.setattr(Cliente, "baixar", lambda self, b, c, consultas, t, **_: (
        (r, [], EstouroDeTempo(f"estouro {p['dataInicial']}")) for r, p in consultas))
    cfg = Config(falhas_seguidas_teto=1)
    with pytest.raises(PncpErro, match=r"parado após 1 .* — \S+: estouro 20260101$"):
        list(Motor(config=cfg).contratos("1", date(2026, 1, 1), date(2026, 3, 1)))
