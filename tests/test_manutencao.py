"""Janela de manutenção do PNCP (4h–5h, Brasília): o motor espera, não falha."""
from datetime import datetime, timedelta, timezone

from conftest import resposta_json

from motor_pncp import _http
from motor_pncp._http import Cliente, _segundos_de_manutencao
from motor_pncp._resiliencia import Adaptativo
from motor_pncp.configuracao import Config

BSB = timezone(timedelta(hours=-3))


def test_segundos_ate_as_5h_so_dentro_da_janela():
    assert _segundos_de_manutencao(datetime(2026, 12, 14, 4, 0, tzinfo=BSB)) == 3600
    assert _segundos_de_manutencao(datetime(2026, 12, 14, 4, 59, 30, tzinfo=BSB)) == 30
    assert _segundos_de_manutencao(datetime(2026, 12, 14, 3, 59, 59, tzinfo=BSB)) == 0
    assert _segundos_de_manutencao(datetime(2026, 12, 14, 5, 0, tzinfo=BSB)) == 0


def test_usa_o_relogio_de_brasilia_nao_o_do_fuso_de_quem_chama():
    # 07:30 UTC = 04:30 em Brasília
    utc = datetime(2026, 12, 14, 7, 30, tzinfo=timezone.utc)
    assert _segundos_de_manutencao(utc) == 1800


def _cliente(urlopen_fake, monkeypatch, **cfg):
    dormidas, eventos = [], []
    monkeypatch.setattr(Cliente, "_dormir", lambda self, s: dormidas.append(s))
    urlopen_fake.append(resposta_json({"ok": True}))
    return Cliente(Adaptativo(), config=Config(**cfg), evento=eventos.append), dormidas, eventos


def test_get_dentro_da_manutencao_dorme_ate_as_5h_antes_de_pedir(urlopen_fake, monkeypatch):
    monkeypatch.setattr(_http, "_segundos_de_manutencao", lambda: 1234.0)
    c, dormidas, eventos = _cliente(urlopen_fake, monkeypatch)
    assert c.get("https://x", "/y", {}) == {"ok": True}
    assert 1234.0 in dormidas
    assert [e["espera_s"] for e in eventos if e["tipo"] == "manutencao"] == [1234]


def test_get_fora_da_manutencao_nao_espera(urlopen_fake, monkeypatch):
    monkeypatch.setattr(_http, "_segundos_de_manutencao", lambda: 0.0)
    c, dormidas, eventos = _cliente(urlopen_fake, monkeypatch, intervalo_min=0)
    c.get("https://x", "/y", {})
    assert not any(e["tipo"] == "manutencao" for e in eventos)
    assert all(d < 1000 for d in dormidas)


def test_esperar_manutencao_false_desliga(urlopen_fake, monkeypatch):
    monkeypatch.setattr(_http, "_segundos_de_manutencao", lambda: 1234.0)
    c, dormidas, eventos = _cliente(urlopen_fake, monkeypatch, esperar_manutencao=False)
    c.get("https://x", "/y", {})
    assert 1234.0 not in dormidas and not eventos


def test_sonda_sem_pacing_nao_espera(urlopen_fake, monkeypatch):
    """pacing=False é o health-check: dentro da manutenção ele deve ver a falha."""
    monkeypatch.setattr(_http, "_segundos_de_manutencao", lambda: 1234.0)
    c, dormidas, _ = _cliente(urlopen_fake, monkeypatch)
    c.get("https://x", "/y", {}, pacing=False)
    assert 1234.0 not in dormidas
