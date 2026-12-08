"""Eventos estruturados (1.10.0): callback `evento`, acordo com o EX de 07/12/2026."""
import urllib.error

from conftest import resposta_json

from motor_pncp import Motor
from motor_pncp._http import Cliente
from motor_pncp._resiliencia import Adaptativo
from motor_pncp.excecoes import SyncCancelado


def erro_http(codigo):
    return urllib.error.HTTPError("http://x", codigo, "erro", {}, None)


def pagina(dados, restantes=0):
    return resposta_json({"data": dados, "paginasRestantes": restantes})


def test_consulta_com_retry_emite_tentativa_recuperado_e_medida(urlopen_fake):
    eventos = []
    c = Cliente(Adaptativo(), evento=eventos.append)
    urlopen_fake.extend([erro_http(503), pagina([1], 1), pagina([2])])
    [(rotulo, lote, erro, medida)] = list(
        c.baixar("https://x", "/y", [("Pregão", {})], 50, com_medida=True))
    assert (lote, erro) == ([1, 2], None)
    assert medida["paginas"] == 2 and medida["tentativas"] == 3
    tentativa, recuperado = eventos
    assert tentativa["tipo"] == "tentativa" and tentativa["rotulo"] == "Pregão"
    assert (tentativa["n"], tentativa["causa"], tentativa["pagina"]) == (1, "http503", 1)
    assert recuperado == {**recuperado, "tipo": "recuperado", "n": 2, "rotulo": "Pregão"}
    assert all("t" in e for e in eventos)


def test_aviso_de_retry_diz_tentativa_n_de_m(urlopen_fake):
    avisos = []
    urlopen_fake.extend([erro_http(503), resposta_json({"ok": 1})])
    Cliente(Adaptativo(), progresso=avisos.append).get("https://x", "/y", {},
                                                       tentativas=3)
    assert avisos[0].endswith("· tentativa 1 de 3")


def test_429_usa_o_teto_proprio(urlopen_fake):
    eventos = []
    urlopen_fake.extend([erro_http(429), resposta_json({"ok": 1})])
    Cliente(Adaptativo(), evento=eventos.append).get("https://x", "/y", {},
                                                     tentativas=5)
    assert eventos[0]["max"] == 2


def test_chamada_avulsa_tem_rotulo_none(urlopen_fake):
    eventos = []
    urlopen_fake.extend([erro_http(503), resposta_json({"ok": 1})])
    Cliente(Adaptativo(), evento=eventos.append).get("https://x", "/y", {},
                                                     tentativas=3)
    assert eventos[0]["rotulo"] is None


def test_excecao_no_callback_nao_derruba_nem_com_synccancelado(urlopen_fake):
    def explode(_):
        raise SyncCancelado("não deve propagar pelo evento")
    urlopen_fake.extend([erro_http(503), resposta_json({"ok": 1})])
    assert Cliente(Adaptativo(), evento=explode).get(
        "https://x", "/y", {}, tentativas=3) == {"ok": 1}


def test_motor_emite_consulta_fim_e_texto_sem_reticencia(urlopen_fake):
    eventos, avisos = [], []
    m = Motor(evento=eventos.append, progresso=avisos.append)
    urlopen_fake.append(pagina([{"x": 1}]))
    list(m._baixar_com_disjuntor("/v1/contratos/atualizacao", [("Contratos", {})],
                                 rotulo_fase="Contratos", tipo=dict))
    [fim] = [e for e in eventos if e["tipo"] == "consulta_fim"]
    assert (fim["rotulo"], fim["indice"], fim["total"], fim["passada"]) == ("Contratos", 0, 1, 1)
    assert (fim["registros"], fim["paginas"], fim["erro"]) == (1, 1, None)
    assert "Contratos — Contratos (1/1)" in avisos and not any(a.endswith("…") and "(1/1)" in a
                                                             for a in avisos)
