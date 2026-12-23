"""Cliente HTTP do PNCP: pacing, retry com backoff, beacon de progresso.

Só stdlib de propósito: os sistemas que consomem este motor são builds
PyInstaller onefile, e o gargalo real (timeout de socket, que não cobre
DNS) é o mesmo em urllib/requests/httpx — trocar não resolve nada e soma
uma dependência nova ao empacotamento. Ver README.md.
"""
import concurrent.futures
import email.utils
import http.client
import itertools
import json
import logging
import random
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone
from typing import Literal

from . import _lista, _ritmo, _tls
from ._resiliencia import Dedup, registrar_manutencao
from .configuracao import Config
from .dominio import DATA_INICIO_PCA
from .excecoes import EstouroDeTempo, ItensIndisponiveis, ListaIncompleta, PncpErro, SyncCancelado

# Janela diária de manutenção do PNCP: 4h às 5h, horário de Brasília (resposta
# oficial do MGI, SEI 66339129). UTC-3 fixo, sem tzdata: o Brasil não tem
# horário de verão desde 2019 (shortcut: se voltar, trocar por zoneinfo).
_BRASILIA = timezone(timedelta(hours=-3))


def _segundos_de_manutencao(agora=None):
    """Segundos até as 5h se `agora` cai entre 4h e 5h (Brasília); senão 0."""
    agora = (agora or datetime.now(_BRASILIA)).astimezone(_BRASILIA)
    if not 4 <= agora.hour < 5:
        return 0.0
    fim = agora.replace(hour=5, minute=0, second=0, microsecond=0)
    return (fim - agora).total_seconds()


def _do_pncp(url_base):
    """A manutenção das 4h às 5h é do PNCP; o BCB (IPCA) segue no ar."""
    return urllib.parse.urlsplit(url_base).hostname == "pncp.gov.br"


USER_AGENT_PADRAO = "motor-pncp/0.1 (coleta de contratacoes; open-source)"

# Logger de biblioteca: sem handler próprio (NullHandler em __init__.py);
# quem consome liga `logging.getLogger("motor_pncp")` se quiser contar
# tentativas, status e latência por requisição. O callback `progresso`
# continua sendo o canal pra UI — isto é diagnóstico.
_log = logging.getLogger("motor_pncp")

# Códigos que o PNCP devolve por sobrecarga, não por defeito no pedido.
# 422 entrou depois de um incidente real: numa madrugada de 429/500/503/504,
# o portal também devolveu 422 numa janela que, refeita depois, respondeu
# 204 normalmente. Um 422 "de verdade" (parâmetro inválido) esgota as
# tentativas e falha do mesmo jeito — custa uma escada a mais numa consulta
# que morreria de qualquer forma, contra confundir portal instável com
# parâmetro errado.
HTTP_TRANSITORIOS = (422, 500, 502, 503, 504)
# Rotas por CNPJ + janela de datas, onde o custo da consulta cresce com a
# janela e o servidor a corta em ~51 s com um HTTP 500 genérico (medido em
# 17/12/2026, 12 de 12 entre 50,4 e 53,1 s). Nelas, estourar o tempo não se
# repete: levanta `EstouroDeTempo` e o `Motor` divide a janela.
ROTA_PCA = "/v1/pca/atualizacao"
ROTAS_DIVISIVEIS = ("/v1/contratos/atualizacao", "/v1/atas/atualizacao", ROTA_PCA)
# os 404 com que a lista de planos do PCA diz que ninguém tem plano no ano, ou
# que este órgão não tem (e que a página passou do fim), medidos em 23/12/2026;
# outro 404 é falha
_SEM_PLANO = ("Nenhum Plano de Contratações Anual cadastrado", "Entidade inválido")
_ACABOU = object()


def dias_alem_do_fim(chave_fim):
    """O PCA (`dataFim`) não inclui o último dia do período: pede-se o
    seguinte. As outras rotas (`dataFinal`) incluem (medido em 22/12/2026)."""
    return timedelta(days=1 if chave_fim == "dataFim" else 0)


def _janela_dividivel(caminho, params):
    """A consulta é de uma rota dividida E a janela tem mais de 1 dia.
    Numa janela de 1 dia (ou nas datas ilegíveis) não há o que dividir, e o
    estouro de tempo segue a escada normal de tentativas e prazos."""
    if caminho not in ROTAS_DIVISIVEIS:
        return False
    ini = params.get("dataInicial") or params.get("dataInicio")
    fim = params.get("dataFinal") or params.get("dataFim")
    try:
        extra = dias_alem_do_fim("dataFim" if "dataFim" in params else "dataFinal")
        return (datetime.strptime(str(fim), "%Y%m%d") - extra
                > datetime.strptime(str(ini), "%Y%m%d"))
    except ValueError:
        return False
# 422 retenta, mas pouco: a spec o classifica como erro do cliente (sem
# retry), e o incidente real que o pôs na lista acima foi um 422 espúrio
# sob carga. Duas tentativas cobrem o espúrio; um 422 legítimo (parâmetro
# errado — bug de desenvolvimento) falha em segundos, com o motivo do corpo
# na mensagem, em vez de pagar a escada inteira (~5min) pra descobrir.
TENTATIVAS_422 = 2
# 429 também retenta pouco: o PNCP pede para PARAR e respeitar o bloqueio,
# e toda tentativa extra conta no limite. Uma espera do bloqueio inteiro e
# uma nova tentativa; persistindo, a consulta falha e volta na repescagem.
TENTATIVAS_429 = 2
_LIMITE_MOTIVO = 200
_LIMITE_CORPO = 64 * 1024 * 1024  # resposta maior que isso não é do PNCP
_LIMITE_CORPO_ERRO = 8192  # o motivo útil do erro cabe nos primeiros bytes
_SUPPORT_ID = re.compile(r"Support ID\D{0,80}?(\d{6,})", re.I)


def _corpo(erro):
    """Corpo da resposta de erro como texto numa linha só ("" se ilegível).
    Lido UMA vez por erro e guardado — `read()` não devolve duas vezes."""
    if not hasattr(erro, "_motor_corpo"):
        try:
            texto = " ".join(erro.read(_LIMITE_CORPO_ERRO).decode("utf-8", "replace").split())
        except Exception:
            texto = ""
        try:
            erro._motor_corpo = texto
        except Exception:
            return texto
    return erro._motor_corpo


def _motivo(erro):
    """Trecho do corpo da resposta de erro, pra mensagem dizer o porquê.

    O corpo de um 4xx do PNCP costuma trazer o motivo de verdade (ex.:
    "Data inicial inválida ou anterior a 20210401"). Descartá-lo deixa a
    mensagem só com "HTTP 422 em /caminho" — diagnosticar exige reproduzir
    a chamada à mão. Página HTML não informa motivo; dela só se aproveita
    o Support ID (ver `_support_id`).
    """
    corpo = _corpo(erro)
    if not corpo or corpo.lstrip().startswith("<"):
        return ""
    return f" — {corpo[:_LIMITE_MOTIVO]}"


def _support_id(erro):
    """O número da página "Limite de Requisições Excedido" do PNCP."""
    m = _SUPPORT_ID.search(_corpo(erro))
    return m.group(1) if m else None


def _ler_limitado(resp, caminho):
    """Corpo da resposta, em blocos de 1 MiB, até `_LIMITE_CORPO`.

    `read(n)` não levanta `IncompleteRead` quando a conexão cai antes do
    Content-Length (o `read()` sem argumento levantava): sem a checagem de
    `length`, corpo cortado viraria corpo vazio, isto é, "sem dados".
    Resposta grande demais é determinística: `PncpErro` direto, sem repetir.
    """
    partes, total = [], 0
    while True:
        bloco = resp.read(2 ** 20)
        if not bloco:
            break
        total += len(bloco)
        if total > _LIMITE_CORPO:
            raise PncpErro(f"resposta acima de {_LIMITE_CORPO // 2**20} MiB "
                           f"em {caminho} — descartada")
        partes.append(bloco)
    corpo = b"".join(partes)
    if getattr(resp, "length", None):
        raise http.client.IncompleteRead(corpo, resp.length)
    return corpo


def _espera(tentativa):
    """Backoff exponencial com *full jitter*: sorteio em [0, 2^tentativa].

    Um desvio pequeno somado ao expoente (o desenho anterior, +0,5s) não
    desfaz a sincronização: conexões que falharam juntas voltam dentro de
    meio segundo uma da outra e repetem a rajada. Sortear o intervalo
    inteiro espalha as voltas de verdade (é a variante com menos chamadas
    totais na simulação de Brooker, AWS 2015). O piso de 0s é coberto
    pelo pacing, que vale também em paralelo.
    """
    return random.uniform(0, 2 ** tentativa)


def _retry_after(headers, teto):
    """Segundos pedidos em `Retry-After` (inteiro ou data HTTP, RFC 9110
    §10.2.3), limitados a `teto`; `None` se ausente ou ilegível.

    Vale para 429 e 503 — a spec define o header para os dois. O teto
    existe porque um portal pode pedir uma hora; a coleta não pode ficar
    muda numa thread esse tempo todo.
    """
    valor = (headers.get("Retry-After") or "").strip()
    if not valor:
        return None
    if valor.isdigit():
        segundos = int(valor)
    else:
        try:
            quando = email.utils.parsedate_to_datetime(valor)
        except (TypeError, ValueError):
            return None
        if quando.tzinfo is None:
            quando = quando.replace(tzinfo=timezone.utc)
        segundos = (quando - datetime.now(timezone.utc)).total_seconds()
    return max(0.0, min(float(segundos), teto))


_RITMOS = {}
_RITMOS_TRAVA = threading.Lock()


def _ritmo_para(config):
    """Um `Ritmo` por pasta, compartilhado por todo Cliente do processo
    (o Motor e o `ipca` têm clientes próprios, mas o limite é por IP).
    Sem ritmo compartilhado, cada Cliente tem o seu, só em memória."""
    if not config.ritmo_compartilhado:
        return _ritmo.Ritmo(None)
    pasta = str(config.pasta_ritmo or _ritmo.pasta_padrao())
    with _RITMOS_TRAVA:
        if pasta not in _RITMOS:
            _RITMOS[pasta] = _ritmo.Ritmo(pasta)
        return _RITMOS[pasta]


class Cliente:
    """Uma conexão lógica com o PNCP — pacing e retry por instância, não
    de módulo, para não vazar estado entre coletas."""

    def __init__(self, adaptativo, *, config: Config = Config(),
                 user_agent=USER_AGENT_PADRAO, progresso=None, cancelado=None,
                 evento=None, base_pncp="https://pncp.gov.br/api/pncp"):
        self._adaptativo = adaptativo
        self._base_pncp = base_pncp  # só para completar planos do PCA
        self._evento = evento
        # consulta em andamento NESTA thread (rótulo, tentativas, páginas):
        # é o que deixa `get` dizer a que consulta pertence uma tentativa
        self._ctx = threading.local()
        self._config = config
        self._dedup = Dedup(config.janela_operacional)
        self._user_agent = user_agent
        self._progresso = progresso
        self._cancelado = cancelado
        self._ritmo = _ritmo_para(config)
        # o teto contém relógio adiantado/arquivo corrompido, mas nunca um
        # bloqueio que a própria configuração pediu
        self._teto_ritmo = max(_ritmo.TETO_ESPERA_S, config.bloqueio_429,
                               config.retry_after_teto)

    def _intervalo(self, url_base):
        if "/api/consulta" in url_base:
            return self._config.intervalo_consulta
        return self._config.intervalo_min

    def _aguardar_manutencao(self):
        """Dentro da janela de manutenção do PNCP, dorme até as 5h (acorda
        se `cancelado`). Falha ali não é dado ausente: nem tenta."""
        espera = _segundos_de_manutencao() if self._config.esperar_manutencao else 0
        if espera <= 0:
            return
        self._avisar_causa_recorrente(
            "manutencao", "manutenção do PNCP (4h–5h): aguardando até as 5h")
        self.emitir("manutencao", espera_s=round(espera))
        self._dormir(espera)
        registrar_manutencao(espera)

    def _timeout(self, tentativa):
        timeouts = self._config.timeouts
        return timeouts[min(tentativa, len(timeouts) - 1)]

    def _checar_cancelado(self):
        if self._cancelado is not None and self._cancelado.is_set():
            raise SyncCancelado("coleta cancelada")

    def _dormir(self, segundos):
        """`time.sleep` que acorda na hora se `cancelado` for acionado.

        Sem isto, o backoff (até 8s) e a espera de `Retry-After` são o
        único trecho da coleta em que o pedido de parada não chega: o
        callback `progresso` (o outro ponto de checagem) pode estar
        silenciado pelo `Dedup` dentro da janela de uma causa repetida.
        """
        if self._cancelado is None:
            time.sleep(segundos)
        elif self._cancelado.wait(segundos):
            raise SyncCancelado("coleta cancelada")

    def avisar_progresso(self, msg):
        """Beacon: chamado a cada tentativa de retry (não só no fim de uma
        fase) — sem isso, os até ~5min de retry de uma única requisição
        ficam mudos, indistinguíveis de travamento de verdade."""
        if not self._progresso:
            return
        try:
            self._progresso(msg)
        except SyncCancelado:
            raise  # parada a pedido não é cortesia
        except Exception:
            pass  # aviso é cortesia; não pode derrubar o retry por isso

    def emitir(self, tipo, **campos):
        """Evento estruturado (ver `Motor`, parâmetro `evento`). Fora do
        `Dedup`: cada ocorrência vira um evento, pra quem consome contar.
        Exceção no callback é logada e engolida — inclusive
        `SyncCancelado`: cancelar é pelo `cancelado`, e o evento nunca muda
        o fluxo da coleta."""
        if not self._evento:
            return
        try:
            self._evento({"tipo": tipo, "t": time.time(), **campos})
        except Exception:
            _log.warning("callback de evento falhou (%s)", tipo, exc_info=True)

    def _rotulo_atual(self):
        return getattr(self._ctx, "rotulo", None)

    def _avisar_causa_recorrente(self, chave, mensagem):
        """Como `avisar_progresso`, mas agrupado por `chave` — ver `Dedup`.
        Usado só nos avisos de retry por falha (a fonte real do storm de
        linhas repetidas); progresso de item/contratação não passa por
        aqui, cada um já é informação nova."""
        emitir = self._dedup.registrar(chave, mensagem)
        if emitir:
            self.avisar_progresso(emitir)

    def get(self, url_base, caminho, params, *, tentativas=None, pacing=True,
            modo_404: Literal["ausente", "erro", "retry"] = "ausente",
            estouro_sobe=False):
        """GET com pacing e retry/backoff. Dict do JSON, ou None sem dados.

        `modo_404` decide o que um 404 significa — não é sempre a mesma
        coisa no PNCP, e as três leituras têm cada uma um consumidor real
        (por isso um valor só, não dois booleanos independentes: as três
        opções são mutuamente exclusivas por natureza, nunca "um pouco de
        cada").

        `"ausente"` (default): 404 é semântico — "CNPJ não existe", "item
        sem resultado homologado" — devolve `None`.

        `"retry"`: para LISTAGENS (contratações/itens/contratos/atas/
        PCA), onde "sem registros" é 204/corpo vazio, nunca 404 — um 404
        aqui é falha transitória do portal; sem isso ele vira "janela
        vazia" e quem persiste avança a marca d'água sobre dados nunca
        baixados. Retenta e, se persistir, levanta `PncpErro`.

        `"erro"`: 404 vira `ItensIndisponiveis` na hora — usado em
        listagens de UM registro específico (itens de uma contratação,
        termos de um contrato), onde 404 também não significa "sem
        registro" (ver `ItensIndisponiveis`).

        `estouro_sobe`: o 1º estouro de tempo levanta `EstouroDeTempo` mesmo
        sem janela para dividir (quem chama tem outro caminho).
        """
        if tentativas is None:
            tentativas = self._adaptativo.tentativas_atual()
        # `caminho` carrega cnpj/ano/sequencial vindos de quem consome (às
        # vezes digitados por um usuário final): escapar tudo menos "/"
        # impede que um "?", "#" ou espaço reescreva a requisição. O host é
        # fixo, então não há SSRF — é só não deixar a entrada mudar a rota.
        url = (f"{url_base}{urllib.parse.quote(caminho, safe='/')}"
               f"?{urllib.parse.urlencode(params)}")
        # no log vai o host também: Consulta e Integração têm limites
        # diferentes, e quem filtra o log precisa distinguir as duas
        rota = url_base.split("://", 1)[-1] + caminho

        def retentar(chave, mensagem, espera, teto=None):
            teto = teto or tentativas
            mensagem = f"{mensagem} · tentativa {tentativa + 1} de {teto}"
            self.emitir("tentativa", caminho=caminho, rotulo=self._rotulo_atual(),
                        pagina=params.get("pagina"), n=tentativa + 1, max=teto,
                        causa=chave, espera_s=round(espera, 1))
            # caminho comum de toda falha transitória: conta como bloqueio
            # (o paralelismo cai sozinho na próxima leva, em vez de insistir
            # com várias conexões contra quem já pede trégua), avisa uma vez
            # por causa, loga e dorme — acordando se a coleta for cancelada
            self._adaptativo.registrar_bloqueio()
            self._avisar_causa_recorrente(chave, mensagem)
            _log.debug("retry %s tentativa=%d causa=%s espera=%.1fs",
                       rota, tentativa + 1, chave, espera)
            self._dormir(espera)

        for tentativa in range(tentativas):
            self._checar_cancelado()
            if hasattr(self._ctx, "tentativas"):
                self._ctx.tentativas += 1
            if pacing:
                # intervalo por HOST, valendo entre threads e (com ritmo
                # compartilhado) entre processos — o PNCP limita por IP; e
                # se um 429 abriu bloqueio, espera ele acabar
                if _do_pncp(url_base):
                    self._aguardar_manutencao()
                self._ritmo.aguardar(_ritmo.chave_do_host(url_base),
                                     self._intervalo(url_base), self._dormir,
                                     self._teto_ritmo)
            inicio = time.monotonic()
            try:
                req = urllib.request.Request(
                    url, headers={"User-Agent": self._user_agent,
                                  "Accept": "application/json"})
                with _tls.abrir(req, self._timeout(tentativa)) as resp:
                    # resposta boa é o contrapeso dos bloqueios: sem contar
                    # as que dão certo, o paralelismo/tentativas adaptativos
                    # não sabem se alguns 429 numa janela são o portal
                    # recusando ou o ruído normal de uma fila grande andando
                    self._adaptativo.registrar_sucesso()
                    if tentativa:
                        self.emitir("recuperado", caminho=caminho,
                                    rotulo=self._rotulo_atual(), n=tentativa + 1)
                    _log.debug("GET %s status=%d tentativa=%d %.2fs", rota,
                               resp.status, tentativa + 1, time.monotonic() - inicio)
                    if resp.status == 204:
                        return None
                    corpo = _ler_limitado(resp, caminho)
                    # alguns endpoints (ex.: PCA) devolvem 200 com corpo
                    # vazio quando não há registros na janela
                    return json.loads(corpo) if corpo.strip() else None
            except urllib.error.HTTPError as e:
                if e.code == 404 and modo_404 == "erro":
                    _log.debug("GET %s status=404 tentativa=%d (itens indisponíveis)",
                               rota, tentativa + 1)
                    raise ItensIndisponiveis(f"HTTP 404 em {caminho}") from e
                if e.code == 404 and modo_404 == "retry":
                    if tentativa < tentativas - 1:
                        retentar("http404", f"PNCP com HTTP 404 em {caminho}",
                                 _espera(tentativa))
                        continue
                    _log.warning("HTTP 404 persistente em %s", rota)
                    raise PncpErro(
                        f"HTTP 404 persistente em {caminho} — listagem não "
                        "responde; abortando para não gravar a janela como "
                        "vazia") from e
                if e.code in (204, 404):
                    # sem registros para o filtro — loga como o GET de
                    # sucesso, senão a chamada some de quem conta pelo log
                    _log.debug("GET %s status=%d tentativa=%d (sem registros)",
                               rota, e.code, tentativa + 1)
                    return None
                if e.code == 429:
                    sid = _support_id(e)
                    _log.warning("HTTP 429 em %s tentativa=%d support_id=%s", rota,
                                 tentativa + 1, sid or "-")
                if e.code == 429 and tentativa < min(tentativas, TENTATIVAS_429) - 1:
                    pedido = _retry_after(e.headers, self._config.retry_after_teto)
                    # sem header (o PNCP não manda): o bloqueio inteiro que o
                    # PNCP informou — repetir antes cai dentro dele e conta
                    # como novo excesso. O bloqueio vai pro ritmo, então TODO
                    # processo que compartilha o ritmo espera junto.
                    espera = pedido if pedido is not None else self._config.bloqueio_429
                    self._ritmo.bloquear(_ritmo.chave_do_host(url_base), espera,
                                         self._dormir, self._teto_ritmo)
                    retentar("http429", f"PNCP pedindo pra esperar (429) em {caminho}",
                             0 if pacing else espera,
                             min(tentativas, TENTATIVAS_429))
                    continue
                duracao = time.monotonic() - inicio
                if (e.code == 500 and self._config.dividir_janelas
                        and (estouro_sobe or _janela_dividivel(caminho, params))
                        and duracao >= self._config.corte_lento_s):
                    # uma linha por requisição também quando vira divisão: no
                    # padrão "HTTP N em ... após N tentativa(s)" que quem mede
                    # o PNCP pelo log já lê
                    _log.warning("HTTP 500 em %s após %d tentativa(s) "
                                 "(estouro de tempo do servidor, %.0fs)",
                                 rota, tentativa + 1, duracao)
                    raise EstouroDeTempo(
                        f"HTTP 500 em {caminho} após {duracao:.0f}s — "
                        "estouro de tempo do servidor") from e
                teto = min(tentativas, TENTATIVAS_422) if e.code == 422 else tentativas
                if e.code in HTTP_TRANSITORIOS and tentativa < teto - 1:
                    pedido = (_retry_after(e.headers, self._config.retry_after_teto)
                              if e.code == 503 else None)
                    retentar(f"http{e.code}", f"PNCP respondeu HTTP {e.code} em {caminho}",
                             pedido if pedido is not None else _espera(tentativa),
                             teto)
                    continue
                # o corpo do 4xx do PNCP costuma trazer o motivo de
                # verdade — descartá-lo deixa só o código, sem nada pra
                # diagnosticar sem reproduzir a chamada à mão
                _log.warning("HTTP %d em %s após %d tentativa(s)", e.code, rota,
                             tentativa + 1)
                sid = _support_id(e)
                # 500 lento numa rota /atualizacao que já não dá para dividir
                # (janela de 1 dia): esgotada a escada, o consumidor recebe o
                # sinal de estouro de tempo em vez de um PncpErro genérico
                classe = (EstouroDeTempo
                          if (e.code == 500 and self._config.dividir_janelas
                              and caminho in ROTAS_DIVISIVEIS
                              and duracao >= self._config.corte_lento_s)
                          else PncpErro)
                erro = classe(f"HTTP {e.code} em {caminho}{_motivo(e)}"
                              + (f" (Support ID {sid})" if sid else ""))
                erro.support_id = sid
                raise erro from e
            except (ValueError, RecursionError) as e:
                # 200 com corpo que não é JSON: o portal devolve página de
                # erro HTML sob carga. json.loads levanta ValueError, que
                # não é OSError nem HTTPException — sem este ramo a exceção
                # escapa inteira e mata a coleta sem log nenhum do lado de
                # quem chama.
                if tentativa < tentativas - 1:
                    retentar("corpo_invalido",
                             f"PNCP devolveu resposta ilegível em {caminho}",
                             _espera(tentativa))
                    continue
                _log.warning("resposta ilegível em %s após %d tentativa(s)",
                             rota, tentativa + 1)
                raise PncpErro(
                    f"o PNCP devolveu resposta ilegível em {caminho} "
                    f"(não era JSON: {e})") from e
            except (urllib.error.URLError, TimeoutError, OSError,
                    http.client.HTTPException) as e:
                # http.client.HTTPException (ex.: IncompleteRead, resposta
                # cortada no meio) não é OSError — sem tratar aqui, escapa
                # inteira e mata a coleta sem log nenhum do lado de quem
                # chama.
                # TimeoutError "cru" = o servidor recebeu o pedido e não
                # respondeu a tempo (leitura). Tempo esgotado ao CONECTAR vem
                # embrulhado em URLError: é rede/WAF, não tamanho de janela, e
                # dividir só multiplicaria os pedidos
                if (self._config.dividir_janelas
                        and (estouro_sobe or _janela_dividivel(caminho, params))
                        and isinstance(e, TimeoutError)):
                    _log.warning("rede em %s após %d tentativa(s): %s "
                                 "(estouro de tempo)", rota, tentativa + 1,
                                 type(e).__name__)
                    raise EstouroDeTempo(
                        f"o PNCP não respondeu em {self._timeout(tentativa)}s "
                        f"em {caminho} — estouro de tempo") from e
                if tentativa < tentativas - 1:
                    retentar(f"rede:{type(e).__name__}",
                             f"PNCP lento ou fora do ar em {caminho} "
                             f"({type(e).__name__})",
                             _espera(tentativa))
                    continue
                _log.warning("rede em %s após %d tentativa(s): %s", rota,
                             tentativa + 1, type(e).__name__)
                # "sem conexão" faz o usuário procurar defeito na internet
                # dele; o que costuma acontecer de fato é o portal demorar
                if "timed out" in str(e).lower() or isinstance(e, TimeoutError):
                    classe = (EstouroDeTempo
                              if (isinstance(e, TimeoutError)
                                  and self._config.dividir_janelas
                                  and caminho in ROTAS_DIVISIVEIS)
                              else PncpErro)
                    raise classe(
                        f"o PNCP não respondeu em {self._timeout(tentativa)}s "
                        "— o portal está lento ou fora do ar") from e
                raise PncpErro(f"sem conexão com o PNCP ({e})") from e

    def paginar(self, url_base, caminho, params, tamanho_pagina, pacing=True,
                estouro_sobe=False):
        """Todos os registros de uma consulta, cada um uma vez, conferidos
        contra o `totalRegistros` do envelope; se a lista mudou durante a
        leitura, é relida (ver `_lista`).

        Página 1 vazia é legítima (consulta sem nenhum registro). Página
        2+ vazia num envelope que ainda anuncia registros **não é** — é o
        portal engasgado no meio da listagem. Devolver o que já veio
        gravaria a janela como completa e a marca d'água engoliria o resto
        pra sempre (incidente real em produção); por isso levanta
        `ListaIncompleta`, como quando, relida, a lista segue incompleta.
        """
        def buscar(pagina):
            dados = self.get(url_base, caminho,
                             {**params, "pagina": pagina,
                              "tamanhoPagina": tamanho_pagina},
                             pacing=pacing, modo_404="retry",
                             estouro_sobe=estouro_sobe)
            if hasattr(self._ctx, "paginas"):
                self._ctx.paginas += 1
            if not dados:
                return _lista.Pagina([], 0, None)
            if not dados.get("data"):
                if pagina > 1:
                    raise ListaIncompleta(
                        f"paginação interrompida em {caminho}: página "
                        f"{pagina} veio vazia mas havia mais anunciadas")
                return _lista.Pagina([], 0, dados.get("totalRegistros"))
            # `paginasRestantes` é o campo que a spec indica pra decidir se
            # continua; `totalPaginas` é o reserva. Sem NENHUM dos dois num
            # envelope com dados, assumir "só esta página" seria truncar em
            # silêncio — a mesma perda que a guarda acima evita, por outra
            # porta. Falhar alto e deixar a janela pendente.
            restantes = dados.get("paginasRestantes")
            if restantes is None:
                total = dados.get("totalPaginas")
                if total is None:
                    raise PncpErro(
                        f"envelope sem paginasRestantes/totalPaginas em "
                        f"{caminho} (página {pagina}) — não dá pra saber se "
                        "acabou; não gravar a janela como completa")
                restantes = total - pagina
            return _lista.Pagina(dados["data"], max(restantes, 0),
                                 dados.get("totalRegistros"))

        def ao_reler():
            _log.info("a lista de %s mudou durante a leitura; lendo de novo", caminho)
            self.avisar_progresso("a lista mudou durante a leitura; lendo de novo…")

        try:
            acervo, completa = _lista.ler(buscar, _lista.ORDEM.get(caminho), ao_reler,
                                          self._plano_embaralhado)
        except (TypeError, AttributeError, ValueError, LookupError) as e:
            raise PncpErro(f"registro em formato inesperado em {caminho}: {e}") from e
        if not completa:
            raise ListaIncompleta(
                f"lista incompleta em {caminho}: {acervo} registros anunciados "
                "— mudou durante a leitura ou o portal não entregou tudo; não "
                "gravar a janela como completa")
        return acervo.registros

    def _plano_embaralhado(self, plano, quantos):
        _log.info("PCA %s com itens repetidos entre as páginas; buscando os %d itens",
                  plano, quantos)
        self.avisar_progresso(f"o PNCP embaralhou as páginas do plano {plano}; "
                              f"buscando os {quantos} itens em outra rota…")
        return self._itens_do_plano(plano, quantos)

    def _itens_do_plano(self, plano, quantos):
        """Os `quantos` itens de um plano do PCA, pela API de Integração.
        Página curta não é fim se ainda falta item."""
        partes = re.fullmatch(r"(\d+)-\d+-(\d+)/(\d{4})", plano)
        if not partes:
            raise PncpErro(f"número de plano do PCA em formato inesperado: {plano}")
        cnpj, sequencial, ano = partes.groups()
        itens = []
        for pagina in range(1, quantos + 2):
            lote = self.get(self._base_pncp,
                            f"/v1/orgaos/{cnpj}/pca/{ano}/{int(sequencial)}/itens",
                            {"pagina": pagina, "tamanhoPagina": 5000}, modo_404="retry")
            if hasattr(self._ctx, "paginas"):
                self._ctx.paginas += 1
            itens += lote or []
            if not lote or len(itens) > quantos or (
                    len(itens) == quantos and len(lote) < 5000):
                break
        distintos = len({json.dumps(i, sort_keys=True) for i in itens})
        if not len(itens) == distintos == quantos:
            raise _lista.NaoConfere(
                f"plano {plano} não confere na rota de itens: {len(itens)} itens, "
                f"{distintos} distintos, de {quantos} — não gravar como completo")
        return itens

    def _ler_consulta(self, url_base, caminho, params, tamanho_pagina):
        """Os registros de uma consulta. No PCA, o dia único que estoura o
        tempo não tem o que dividir: tenta a rota de reserva e, se ela não
        servir, segue com as tentativas de sempre."""
        if caminho == ROTA_PCA and not _janela_dividivel(caminho, params):
            try:
                return list(self.paginar(url_base, caminho, params, tamanho_pagina,
                                         estouro_sobe=True))
            except EstouroDeTempo:
                self.avisar_progresso("o PNCP não deu conta deste dia do PCA; "
                                      "buscando os planos em outra rota…")
            try:
                return self._planos_do_dia(params)
            except PncpErro as e:
                _log.info("PCA de %s, dia %s: a rota de reserva não serviu (%s)",
                          params.get("cnpj"), params.get("dataInicio"), e)
        return list(self.paginar(url_base, caminho, params, tamanho_pagina))

    def _planos_do_dia(self, params):
        """Os planos do PCA atualizados num dia, pela API de Integração, no
        formato da lista. Nenhum plano é erro, não «dia vazio»: a lista
        demorou, e esta rota não tem total que prove a ausência."""
        try:
            dia = datetime.strptime(params["dataInicio"], "%Y%m%d").date()
            cnpj, fins = params["cnpj"], []
            planos = [p for ano in range(DATA_INICIO_PCA.year, dia.year + 3)
                      for p in self._planos_do_ano(cnpj, ano, fins)
                      if date.fromisoformat(p["dataAtualizacaoGlobalPCA"][:10]) == dia]
            if not planos:
                raise PncpErro("nenhum plano com atualização nesse dia")
            # um 404 por engano esconderia os planos daquele ano: cada um é
            # perguntado de novo, no fim, para não pegar o mesmo engano
            for ano, pagina in fins:
                if self._pagina_de_planos(cnpj, ano, pagina) is not _ACABOU:
                    raise PncpErro(f"lista de planos de {ano}: o fim não se confirmou")
            _log.info("PCA de %s, dia %s: %d plano(s) pela rota de reserva",
                      cnpj, dia, len(planos))
            return [_lista.plano_da_reserva(
                p, [] if p["quantidade"] == 0 else
                self._itens_do_plano(p["numeroControlePNCP"], p["quantidade"]))
                for p in planos]
        except (TypeError, AttributeError, ValueError, LookupError) as e:
            raise PncpErro(f"plano do PCA em formato inesperado: {e!r}") from e

    def _pagina_de_planos(self, cnpj, ano, pagina):
        """Uma página da lista de planos, ou `_ACABOU`."""
        try:
            lote = self.get(self._base_pncp,
                            f"/v1/orgaos/{cnpj}/pca/{ano}/consolidado/unidades",
                            {"pagina": pagina, "tamanhoPagina": 500},
                            tentativas=2, modo_404="erro")
        except ItensIndisponiveis as e:
            if any(m in _corpo(e.__cause__) for m in _SEM_PLANO):
                return _ACABOU
            raise
        if hasattr(self._ctx, "paginas"):
            self._ctx.paginas += 1
        return lote

    def _planos_do_ano(self, cnpj, ano, fins):
        """Todos os planos de um ano, sem os itens. Lê até o portal dizer que
        acabou, com o 404: página curta não prova o fim (ele pode limitar o
        tamanho), nem página vazia (pode ser falha). O fim vai para `fins`."""
        planos = {}
        for pagina in itertools.count(1):
            lote = self._pagina_de_planos(cnpj, ano, pagina)
            if lote is _ACABOU:
                fins.append((ano, pagina))
                return planos.values()
            novos = {p["numeroControlePNCP"]: p for p in lote or []}
            # plano repetido entre páginas é sinal de outro pulado
            if not novos or len(novos) != len(lote) or novos.keys() & planos.keys():
                raise PncpErro(f"lista de planos de {ano}: página {pagina} vazia ou repetida")
            planos.update(novos)

    def _consulta(self, rotulo, url_base, caminho, params, tamanho_pagina):
        """Uma consulta paginada inteira, medida: (registros, erro|None,
        medida). A medida (páginas, tentativas, duração) vem do contexto
        da thread que `get`/`paginar` incrementam."""
        self._ctx.rotulo, self._ctx.tentativas, self._ctx.paginas = rotulo, 0, 0
        inicio = time.monotonic()
        try:
            lote, erro = self._ler_consulta(url_base, caminho, params,
                                            tamanho_pagina), None
        except PncpErro as e:
            lote, erro = [], e
        finally:
            medida = {"paginas": self._ctx.paginas,
                      "tentativas": self._ctx.tentativas,
                      "duracao_s": round(time.monotonic() - inicio, 1)}
            del self._ctx.rotulo, self._ctx.tentativas, self._ctx.paginas
        return lote, erro, medida

    def baixar(self, url_base, caminho, consultas, tamanho_pagina, *,
               com_medida=False):
        """Baixa várias consultas independentes: gera (rótulo, registros,
        erro|None) conforme cada uma termina — com `com_medida`, um 4º
        item: dict com paginas, tentativas e duracao_s da consulta.

        Só as requisições vão para as threads — quem consome decide o que
        fazer com a falha; o que ela não pode fazer é dar a fase por
        completa, porque aí a marca d'água de quem persiste avança sobre
        uma janela nunca baixada.
        """
        # Em levas curtas de propósito: é ENTRE uma leva e outra que o
        # paralelismo adaptativo é relido. Com uma leva única cobrindo
        # tudo, a escada de recuo nunca seria relida e a fase inteira
        # seguiria no paralelismo original contra um portal já recusando.
        pendentes = list(consultas)
        while pendentes:
            conexoes = min(self._adaptativo.paralelismo_atual(), len(pendentes))
            leva, pendentes = pendentes[:4 * conexoes], pendentes[4 * conexoes:]
            if conexoes <= 1:
                for rotulo, params in leva:
                    lote, erro, medida = self._consulta(
                        rotulo, url_base, caminho, params, tamanho_pagina)
                    yield (rotulo, lote, erro, medida) if com_medida else (
                        rotulo, lote, erro)
                continue
            ex = concurrent.futures.ThreadPoolExecutor(conexoes)
            try:
                futuros = {ex.submit(self._consulta, rotulo, url_base, caminho,
                                     p, tamanho_pagina): rotulo
                           for rotulo, p in leva}
                for f in concurrent.futures.as_completed(futuros):
                    lote, erro, medida = f.result()
                    yield (futuros[f], lote, erro, medida) if com_medida else (
                        futuros[f], lote, erro)
            finally:
                # Isto é um GERADOR: se quem consome parar de iterar antes
                # do fim (o disjuntor de quem chama fazendo break/raise), o
                # GeneratorExit chega aqui. `shutdown(wait=True)` (padrão)
                # ficaria esperando as até `4*conexoes` consultas já
                # enfileiradas da leva pagarem o orçamento cheio de retry —
                # a "parada cedo" continuaria minutos em silêncio depois de
                # decidir parar. `wait=False` não segura a saída pelo que
                # já está em voo (termina sozinho, sem ninguém esperando);
                # `cancel_futures` descarta o que ainda nem começou.
                ex.shutdown(wait=False, cancel_futures=True)
