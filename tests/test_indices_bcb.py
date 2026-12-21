"""IGP-M e INCC-M (1.17.0): mesma forma e mesma regra do `ipca`."""
import pytest

from motor_pncp import igpm, incc_m, ipca
from motor_pncp._http import Cliente

SERIES = [(ipca, 433), (igpm, 189), (incc_m, 7456)]


@pytest.mark.parametrize("funcao, codigo", SERIES)
def test_cada_indice_consulta_a_sua_serie_com_inicio(monkeypatch, funcao, codigo):
    chamadas = []

    def get_fake(self, base, caminho, params=None, **k):
        chamadas.append((base, caminho, params))
        return [{"data": "01/03/2026", "valor": "0.25"}]

    monkeypatch.setattr(Cliente, "get", get_fake)
    assert list(funcao("01/01/2026")) == [{"competencia": "2026-03", "variacao": 0.25}]
    assert chamadas == [("https://api.bcb.gov.br",
                         f"/dados/serie/bcdata.sgs.{codigo}/dados",
                         {"formato": "json", "dataInicial": "01/01/2026"})]


@pytest.mark.parametrize("funcao, codigo", SERIES)
def test_sem_inicio_usa_o_inicio_do_pncp(monkeypatch, funcao, codigo):
    vistos = []
    monkeypatch.setattr(Cliente, "get",
                        lambda self, b, c, p=None, **k: vistos.append(p) or [])
    assert list(funcao()) == []
    assert vistos[0]["dataInicial"] == "01/01/2021"


@pytest.mark.parametrize("funcao, codigo", SERIES)
def test_linha_estranha_nao_derruba_a_serie(monkeypatch, funcao, codigo):
    monkeypatch.setattr(Cliente, "get", lambda self, *a, **k: [
        {"data": "lixo", "valor": "1"}, {"data": "01/04/2026", "valor": "x"},
        {"valor": "2"}, {"data": "01/05/2026", "valor": "1.5"}])
    assert list(funcao()) == [{"competencia": "2026-05", "variacao": 1.5}]


@pytest.mark.parametrize("funcao, codigo", SERIES)
def test_resposta_vazia_gera_nada(monkeypatch, funcao, codigo):
    monkeypatch.setattr(Cliente, "get", lambda self, *a, **k: None)
    assert list(funcao()) == []


@pytest.mark.parametrize("funcao, codigo", SERIES)
def test_chamar_sem_iterar_nao_faz_requisicao(monkeypatch, funcao, codigo):
    def get_fake(self, *a, **k):
        raise AssertionError("requisição antes de iterar")

    monkeypatch.setattr(Cliente, "get", get_fake)
    funcao()  # só criar o gerador não pode consultar nada


@pytest.mark.parametrize("funcao, codigo", SERIES)
def test_config_e_user_agent_chegam_ao_cliente(monkeypatch, funcao, codigo):
    from motor_pncp import Config
    vistos = []
    original = Cliente.__init__

    def init_fake(self, adaptativo, **kw):
        vistos.append((kw.get("config"), kw.get("user_agent")))
        original(self, adaptativo, **kw)

    monkeypatch.setattr(Cliente, "__init__", init_fake)
    monkeypatch.setattr(Cliente, "get", lambda self, *a, **k: [])
    cfg = Config(sem_sucesso_limite=77)
    list(funcao(config=cfg, user_agent="teste/1"))
    assert vistos == [(cfg, "teste/1")]
