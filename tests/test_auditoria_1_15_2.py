"""1.15.2: achados da auditoria de segurança e desempenho da 1.15.1."""
import http.client
import io
import json
import time
import urllib.error

import pytest
from conftest import RespostaFalsa

from motor_pncp import Config, PncpErro, _http
from motor_pncp._http import Cliente
from motor_pncp._resiliencia import Adaptativo
from motor_pncp._ritmo import TETO_ESPERA_S, Ritmo


@pytest.mark.parametrize("conteudo", [b" 0 1e18", b" 0 inf", b" 0 nan", b" nan 0",
                                       b" 1e18 0"])
def test_arquivo_de_ritmo_adulterado_nao_para_ninguem(tmp_path, conteudo):
    (tmp_path / "ritmo-x.lock").write_bytes(conteudo)
    dormidas = []
    Ritmo(str(tmp_path)).aguardar("x", 1.0, dormidas.append)
    assert len(dormidas) <= 1 and all(d <= TETO_ESPERA_S for d in dormidas)


def test_bloqueio_no_futuro_distante_e_contido_e_gravado_contido(tmp_path):
    ate = time.time() + 10 * TETO_ESPERA_S          # relógio que andou adiantado
    arq = tmp_path / "ritmo-x.lock"
    arq.write_bytes(f" 0 {ate:.6f}".encode())
    dormidas = []
    Ritmo(str(tmp_path)).aguardar("x", 0, dormidas.append)
    assert len(dormidas) == 1 and 0 < dormidas[0] <= TETO_ESPERA_S
    gravado = float(arq.read_bytes().split()[1])
    assert gravado <= time.time() + TETO_ESPERA_S + 1   # não grava o desvio inteiro


def test_bloqueio_pedido_pela_configuracao_acima_do_teto_e_respeitado(tmp_path):
    r = Ritmo(str(tmp_path))
    r.bloquear("x", 1800, lambda s: None, teto=1800)
    dormidas = []
    r.aguardar("x", 0, dormidas.append, teto=1800)
    assert 1790 < dormidas[0] <= 1800
    dormidas.clear()
    r.aguardar("x", 0, dormidas.append, teto=1800)   # ainda dentro do bloqueio
    assert 1790 < dormidas[0] <= 1800


def test_cliente_usa_o_maior_entre_o_teto_e_a_configuracao():
    c = Cliente(Adaptativo(), config=Config(bloqueio_429=1800))
    assert c._teto_ritmo == 1800
    assert Cliente(Adaptativo())._teto_ritmo == TETO_ESPERA_S


def test_corpo_cortado_antes_do_content_length_nao_vira_sem_dados(urlopen_fake):
    class Soquete:
        def makefile(self, *a, **k):
            return io.BytesIO(b"HTTP/1.1 200 OK\r\nContent-Length: 5000\r\n\r\n")

    resp = http.client.HTTPResponse(Soquete())
    resp.begin()
    urlopen_fake.append(resp)
    with pytest.raises(PncpErro):                  # antes: devolvia None ("sem dados")
        Cliente(Adaptativo()).get("https://x", "/y", {}, tentativas=1)


def test_resposta_acima_do_limite_vira_erro_do_motor(urlopen_fake, monkeypatch):
    monkeypatch.setattr(_http, "_LIMITE_CORPO", 100)
    urlopen_fake.append(RespostaFalsa(200, b"[" + b"1," * 200 + b"1]"))
    with pytest.raises(PncpErro, match="acima de"):   # sem repetir: só 1 resposta na fila
        Cliente(Adaptativo()).get("https://x", "/y", {}, tentativas=5)


def test_json_muito_aninhado_vira_erro_do_motor(urlopen_fake):
    urlopen_fake.append(RespostaFalsa(200, b"[" * 200000 + b"]" * 200000))
    with pytest.raises(PncpErro, match="ilegível"):
        Cliente(Adaptativo()).get("https://x", "/y", {}, tentativas=1)


def test_corpo_de_erro_lido_so_ate_o_limite(urlopen_fake):
    corpo = io.BytesIO(b"motivo " + b"x" * 100000)
    urlopen_fake.append(urllib.error.HTTPError("https://x", 400, "Bad", {}, corpo))
    with pytest.raises(PncpErro):
        Cliente(Adaptativo()).get("https://x", "/y", {}, tentativas=1)
    assert corpo.tell() <= _http._LIMITE_CORPO_ERRO


def test_resposta_normal_segue_igual(urlopen_fake):
    urlopen_fake.append(RespostaFalsa(200, json.dumps({"data": [1]}).encode()))
    assert Cliente(Adaptativo()).get("https://x", "/y", {}) == {"data": [1]}
