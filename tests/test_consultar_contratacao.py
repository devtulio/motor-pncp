"""Consulta de UMA contratação por cnpj/ano/sequencial."""
import urllib.error

from conftest import resposta_json

from motor_pncp import Contratacao, Motor


def test_devolve_contratacao_pela_rota_da_consulta(urlopen_fake, monkeypatch):
    urlopen_fake.append(resposta_json({"modalidadeId": 6, "anoCompra": 2025}))
    motor = Motor()
    pedidos = []
    original = motor._cliente.get
    monkeypatch.setattr(motor._cliente, "get",
                        lambda *a, **k: pedidos.append(a) or original(*a, **k))
    c = motor.consultar_contratacao("123", 2025, 7)
    assert isinstance(c, Contratacao) and c.modalidade_id == 6
    assert pedidos[0][:2] == (motor._base, "/v1/orgaos/123/compras/2025/7")


def test_404_vira_none(urlopen_fake):
    urlopen_fake.append(urllib.error.HTTPError("https://x", 404, "nada", {}, None))
    assert Motor().consultar_contratacao("123", 2025, 7) is None
