"""Abre a conexão quando o certificado de pncp.gov.br vem sem o próprio nome.

Em 19/12/2026 o PNCP trocou o certificado por um que só lista
`www.pncp.gov.br`. A conferência normal vem sempre primeiro: quando o portal
corrigir, o desvio deixa de ser usado sem ninguém mexer em nada.
"""
import logging
import ssl
import urllib.error
import urllib.parse
import urllib.request

_HOST = "pncp.gov.br"
_NOME_ALTERNATIVO = "www.pncp.gov.br"
_NOME_NAO_CONFERE = 62  # X509_V_ERR_HOSTNAME_MISMATCH

_log = logging.getLogger("motor_pncp")


class _ContextoWWW(ssl.SSLContext):
    """Verificação completa (cadeia, validade e nome), conferindo o nome
    `www.pncp.gov.br` no lugar do host do endereço."""

    def wrap_socket(self, sock, *args, **kwargs):
        kwargs["server_hostname"] = _NOME_ALTERNATIVO
        return super().wrap_socket(sock, *args, **kwargs)


def _contexto_www():
    ctx = _ContextoWWW(ssl.PROTOCOL_TLS_CLIENT)  # já exige certificado e nome
    ctx.load_default_certs()
    ctx.set_alpn_protocols(["http/1.1"])
    return ctx


def abrir(req, timeout):
    """`urlopen`, com uma segunda conferência só para o erro de nome do
    certificado em `pncp.gov.br`; qualquer outra falha sobe como está."""
    try:
        return urllib.request.urlopen(req, timeout=timeout)
    except urllib.error.URLError as e:
        motivo = e.reason
        if not (isinstance(motivo, ssl.SSLCertVerificationError)
                and motivo.verify_code == _NOME_NAO_CONFERE
                and urllib.parse.urlsplit(req.full_url).hostname == _HOST):
            raise
        _log.debug("certificado de %s não traz o nome; conferindo por %s",
                   _HOST, _NOME_ALTERNATIVO)
        return urllib.request.urlopen(req, timeout=timeout, context=_contexto_www())
