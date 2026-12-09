"""Guarda de documentação: o que dá para medir, mede (RELEASING §5, item 7).

Falha quando o código ganha método, campo, constante ou versão que o manual,
o README ou o CHANGELOG não citam. O texto em si continua sendo revisão humana.
"""
import dataclasses
import inspect
import re
from pathlib import Path

import motor_pncp
from motor_pncp import Config, Motor

RAIZ = Path(__file__).resolve().parents[1]


def _ler(nome):
    return (RAIZ / nome).read_text(encoding="utf-8")


MANUAL = _ler("MANUAL.md")
README = _ler("README.md")
CHANGELOG = _ler("CHANGELOG.md")


def test_todo_metodo_publico_do_motor_tem_secao_no_manual():
    publicos = [n for n, f in inspect.getmembers(Motor, inspect.isfunction)
                if not n.startswith("_")]
    sem_secao = [n for n in publicos if f"### `{n}(" not in MANUAL]
    assert not sem_secao, f"métodos sem seção no MANUAL.md: {sem_secao}"


def test_todo_campo_de_config_esta_no_manual():
    campos = [f.name for f in dataclasses.fields(Config)]
    ausentes = [c for c in campos if f"`{c}`" not in MANUAL]
    assert not ausentes, f"campos de Config fora do MANUAL.md: {ausentes}"


def test_todo_nome_exportado_esta_no_manual():
    ausentes = [n for n in motor_pncp.__all__ if n not in MANUAL]
    assert not ausentes, f"exports fora do MANUAL.md: {ausentes}"


def test_versao_do_codigo_esta_no_changelog_e_no_readme():
    v = motor_pncp.__version__
    assert f"## [{v}]" in CHANGELOG, f"CHANGELOG sem a seção [{v}]"
    assert f"@v{v}" in README, f"README não fixa a tag v{v}"


def test_argumentos_do_cli_estao_no_manual():
    fonte = (RAIZ / "src/motor_pncp/__main__.py").read_text(encoding="utf-8")
    args = re.findall(r'add_argument\("(--[a-z-]+)"', fonte)
    assert args, "nenhum argumento --x achado no CLI: o regex quebrou"
    ausentes = [a for a in args if a not in MANUAL]
    assert not ausentes, f"argumentos do CLI fora do MANUAL.md: {ausentes}"
