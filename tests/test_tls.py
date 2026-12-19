"""Desvio de nome do certificado de pncp.gov.br (1.15.3)."""
import ssl
import urllib.error
import urllib.request

import pytest
from conftest import resposta_json

from motor_pncp import PncpErro
from motor_pncp._http import Cliente
from motor_pncp._resiliencia import Adaptativo
from motor_pncp.configuracao import Config

SEM_WWW = "https://pncp.gov.br/api/pncp"


def erro_tls(codigo=62):
    causa = ssl.SSLCertVerificationError("certificate verify failed")
    causa.verify_code = codigo
    return urllib.error.URLError(causa)


@pytest.fixture
def chamadas(monkeypatch):
    """Fila de respostas; guarda o `context` de cada chamada."""
    fila, contextos = [], []

    def fake(req, timeout=None, context=None):
        contextos.append(context)
        item = fila.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item

    monkeypatch.setattr("urllib.request.urlopen", fake)
    return fila, contextos


def pedir(url_base=SEM_WWW):
    return Cliente(Adaptativo(), config=Config(tentativas_padrao=1, intervalo_min=0,
                                             intervalo_consulta=0)).get(
        url_base, "/v1/modalidades", {}, tentativas=1)


def test_certificado_certo_nao_usa_o_desvio(chamadas):
    fila, contextos = chamadas
    fila.append(resposta_json({"ok": 1}))
    assert pedir() == {"ok": 1}
    assert contextos == [None]


def test_nome_que_nao_confere_repete_conferindo_pelo_www(chamadas, monkeypatch):
    fila, contextos = chamadas
    fila.extend([erro_tls(), resposta_json({"ok": 1})])
    visto = {}
    monkeypatch.setattr(ssl.SSLContext, "wrap_socket",
                        lambda self, sock, *a, **k: visto.update(k))
    assert pedir() == {"ok": 1}
    assert contextos[0] is None
    ctx, padrao = contextos[1], ssl.create_default_context()
    assert ctx.verify_mode == ssl.CERT_REQUIRED and ctx.check_hostname
    assert ctx.verify_flags == padrao.verify_flags  # o mesmo rigor do caminho normal
    # o contexto que foi de fato usado troca o nome conferido
    ctx.wrap_socket(object(), server_hostname="pncp.gov.br")
    assert visto["server_hostname"] == "www.pncp.gov.br"


@pytest.mark.parametrize("url_base, codigo", [
    (SEM_WWW, 10),                       # certificado vencido
    (SEM_WWW, 20),                       # emissor desconhecido
    ("https://www.pncp.gov.br/api", 62),
    ("https://api.bcb.gov.br", 62),
])
def test_qualquer_outro_caso_continua_falhando(chamadas, url_base, codigo):
    fila, contextos = chamadas
    fila.append(erro_tls(codigo))
    with pytest.raises(PncpErro):
        pedir(url_base)
    assert contextos == [None]


def test_desvio_que_tambem_falha_vira_erro_do_motor(chamadas):
    fila, contextos = chamadas
    fila.extend([erro_tls(), erro_tls()])
    with pytest.raises(PncpErro):
        pedir()
    assert len(contextos) == 2


def test_erro_http_passa_direto(chamadas):
    fila, contextos = chamadas
    fila.append(urllib.error.HTTPError(SEM_WWW, 404, "nada", {}, None))
    assert pedir() is None
    assert contextos == [None]


def test_erro_http_no_desvio_e_tratado_como_sempre(chamadas):
    fila, _ = chamadas
    fila.extend([erro_tls(), urllib.error.HTTPError(SEM_WWW, 404, "nada", {}, None)])
    assert pedir() is None
