"""1.15.2: achados da auditoria de segurança e desempenho da 1.15.1."""
import io
import json
import time
import urllib.error

import pytest
from conftest import RespostaFalsa

from motor_pncp import PncpErro, _http
from motor_pncp._http import Cliente
from motor_pncp._resiliencia import Adaptativo
from motor_pncp._ritmo import TETO_ESPERA_S, Ritmo


@pytest.mark.parametrize("conteudo", [b" 0 1e18", b" 0 inf", b" 0 nan", b" nan 0",
                                       b" 1e18 0"])
def test_arquivo_de_ritmo_adulterado_nao_para_ninguem(tmp_path, conteudo):
    (tmp_path / "ritmo-x.lock").write_bytes(conteudo)
    dormidas = []
    Ritmo(str(tmp_path)).aguardar("x", 1.0, dormidas.append)
    assert all(d <= TETO_ESPERA_S for d in dormidas)


def test_bloqueio_no_futuro_distante_vale_so_o_teto_e_nao_se_repete(tmp_path):
    ate = time.time() + 10 * TETO_ESPERA_S          # relógio que andou adiantado
    (tmp_path / "ritmo-x.lock").write_bytes(f" 0 {ate:.6f}".encode())
    dormidas = []
    r = Ritmo(str(tmp_path))
    r.aguardar("x", 0, dormidas.append)
    assert 0 < dormidas[0] <= TETO_ESPERA_S
    # o valor gravado de volta já foi contido: a segunda espera não repete o teto
    r.aguardar("x", 0, dormidas.append)
    assert dormidas[1] <= TETO_ESPERA_S


def test_resposta_acima_do_limite_vira_erro_do_motor(urlopen_fake, monkeypatch):
    monkeypatch.setattr(_http, "_LIMITE_CORPO", 100)
    urlopen_fake.extend([RespostaFalsa(200, b"[" + b"1," * 200 + b"1]")] * 5)
    with pytest.raises(PncpErro, match="acima de"):
        Cliente(Adaptativo()).get("https://x", "/y", {}, tentativas=1)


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
