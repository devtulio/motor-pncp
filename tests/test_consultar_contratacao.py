"""Consulta de UMA contratação por cnpj/ano/sequencial."""
import urllib.error

import pytest
from conftest import RespostaFalsa, resposta_json

from motor_pncp import Contratacao, Motor, PncpErro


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


def test_204_e_corpo_vazio_viram_none(urlopen_fake):
    urlopen_fake.extend([RespostaFalsa(204, b""), RespostaFalsa(200, b"")])
    motor = Motor()
    assert motor.consultar_contratacao("123", 2025, 7) is None
    assert motor.consultar_contratacao("123", 2025, 7) is None


def test_500_persistente_nao_vira_none(urlopen_fake):
    urlopen_fake.extend([urllib.error.HTTPError("https://x", 500, "x", {}, None)] * 5)
    with pytest.raises(PncpErro):
        Motor().consultar_contratacao("123", 2025, 7)


def test_404_vira_none(urlopen_fake):
    urlopen_fake.append(urllib.error.HTTPError("https://x", 404, "nada", {}, None))
    assert Motor().consultar_contratacao("123", 2025, 7) is None
