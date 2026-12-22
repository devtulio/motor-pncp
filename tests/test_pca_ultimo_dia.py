"""A rota do PCA não inclui o último dia do período (`dataFim`): plano
atualizado no dia de um corte de janela sumia sem aviso. Medido em 22/12/2026;
contratações, contratos e atas incluem."""
import random
from datetime import date, datetime, timedelta

import pytest

from motor_pncp import Config, EstouroDeTempo, Motor
from motor_pncp._http import Cliente


def dia(texto):
    return datetime.strptime(texto, "%Y%m%d").date()


def portal(monkeypatch, datas, dias_ate_estourar=10**6):
    """PCA com um plano por data; janela maior que o limite estoura o tempo."""
    pedidas = []

    def get(self, base, caminho, params, **k):
        a, b = dia(params["dataInicio"]), dia(params["dataFim"])
        pedidas.append((a, b))
        assert (b - a).days <= 365  # acima disso o portal responde 422
        if (b - a).days > dias_ate_estourar:
            raise EstouroDeTempo("30 s")
        achados = [{"idPcaPncp": str(d), "itens": [{"numeroItem": 1}]}
                   for d in datas if a <= d < b]
        return {"data": achados, "totalRegistros": len(achados),
                "paginasRestantes": 0} if achados else None

    monkeypatch.setattr(Cliente, "get", get)
    monkeypatch.setattr(Cliente, "_dormir", lambda self, s: None)
    return pedidas


def coletar(inicio, fim):
    return [p.id_pca for p in Motor(config=Config(repescagem_pausa=0)).pca("1", inicio, fim)]


def test_um_dia_so_e_o_ultimo_dia_entram(monkeypatch):
    d = date(2026, 6, 19)
    portal(monkeypatch, [d])
    assert coletar(d, d) == [str(d)]
    assert coletar(d - timedelta(days=5), d) == [str(d)]


@pytest.mark.parametrize("limite", [10**6, 40, 7, 1])
def test_nenhum_dia_se_perde_nos_cortes(monkeypatch, limite):
    """Um plano em cada dia, com emenda de janelas de 364 dias e divisões até
    1 dia: todos vêm, uma vez cada."""
    inicio, fim = date(2024, 1, 1), date(2025, 12, 31)
    todos = [inicio + timedelta(days=i) for i in range((fim - inicio).days + 1)]
    portal(monkeypatch, todos, limite)
    if limite != 10**6:
        monkeypatch.setattr("motor_pncp._resiliencia.Disjuntor.falha", lambda self: False)
    assert sorted(coletar(inicio, fim)) == [str(d) for d in todos]


def test_janelas_sorteadas(monkeypatch):
    rng = random.Random(1)
    monkeypatch.setattr("motor_pncp._resiliencia.Disjuntor.falha", lambda self: False)
    for _ in range(200):
        inicio = date(2024, 1, 1) + timedelta(days=rng.randrange(400))
        fim = inicio + timedelta(days=rng.randrange(500))
        datas = sorted({date(2023, 12, 1) + timedelta(days=rng.randrange(1000))
                        for _ in range(60)})
        portal(monkeypatch, datas, rng.choice([1, 3, 30, 200]))
        assert sorted(coletar(inicio, fim)) == [str(d) for d in datas if inicio <= d <= fim]


def test_um_dia_de_pca_insiste_como_antes_em_vez_de_dividir():
    from motor_pncp._http import _janela_dividivel

    rota = "/v1/pca/atualizacao"
    assert not _janela_dividivel(rota, {"dataInicio": "20260619", "dataFim": "20260620"})
    assert _janela_dividivel(rota, {"dataInicio": "20260619", "dataFim": "20260621"})
    atas = "/v1/atas/atualizacao"
    assert not _janela_dividivel(atas, {"dataInicial": "20260619", "dataFinal": "20260619"})
    assert _janela_dividivel(atas, {"dataInicial": "20260619", "dataFinal": "20260620"})


def test_um_dia_que_estoura_nao_se_divide_mais(monkeypatch):
    pedidas = portal(monkeypatch, [], 0)
    with pytest.raises(EstouroDeTempo) as e:
        coletar(date(2026, 6, 19), date(2026, 6, 19))
    assert set(pedidas) == {(date(2026, 6, 19), date(2026, 6, 20))}
    assert len(e.value.consultas_falhas) == 1
