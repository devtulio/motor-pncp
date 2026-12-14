"""Sinais que decidem paralelismo, nº de tentativas e quando desistir.

Todo limiar (em `Config`) existe por um incidente medido contra o PNCP
real — ver docs no README. Os defaults não devem mudar sem medição nova;
um sistema com perfil diferente ajusta passando seu próprio `Config`.
"""
import collections
import threading
import time

from .configuracao import Config


class Adaptativo:
    """Rastreia bloqueios/sucessos recentes e decide paralelismo e nº de
    tentativas a partir disso.

    Uma instância por `Motor`, não estado de módulo — duas coletas no
    mesmo processo (ou dois testes em sequência) não se pisam.
    """

    def __init__(self, config: Config = Config()):
        self._config = config
        self._bloqueios = collections.deque()
        self._sucessos = collections.deque()
        self._trava = threading.Lock()

    def _registrar(self, fila):
        agora = time.monotonic()
        with self._trava:
            while fila and fila[0] < agora - self._config.janela_eventos:
                fila.popleft()
            fila.append(agora)

    def registrar_bloqueio(self):
        self._registrar(self._bloqueios)

    def registrar_sucesso(self):
        self._registrar(self._sucessos)

    def _recentes(self, fila):
        limite = time.monotonic() - self._config.janela_eventos
        with self._trava:
            while fila and fila[0] < limite:
                fila.popleft()
            return len(fila)

    def bloqueios_recentes(self):
        return self._recentes(self._bloqueios)

    def paralelismo_atual(self):
        """Recua por degraus e volta sozinho quando o portal para de
        reclamar.

        Olha a PROPORÇÃO de tentativas ruins, não a contagem: contagem
        pura escala com o tamanho da fila — numa coleta de milhares de
        contratações, três bloqueios em dois minutos acontecem com o
        portal saudável, e um degrau por contagem prendia a coleta em 1
        conexão (4x mais lenta) sem nenhum ganho real.
        """
        cfg = self._config
        n = self.bloqueios_recentes()
        if not n:
            return cfg.conexoes_paralelas
        taxa = n / (n + self._recentes(self._sucessos))
        if taxa < cfg.taxa_recuo:
            return cfg.conexoes_paralelas
        if n >= 3 and taxa >= cfg.taxa_tregua:
            return 1
        # o degrau intermediário é 2, mas nunca acima do teto: com
        # conexoes_paralelas=1 (o pedido do PNCP), "recuar" para 2 era
        # AUMENTAR o paralelismo justamente quando o portal reclamava
        return min(2, cfg.conexoes_paralelas)

    def tentativas_atual(self):
        """Encurta a escada de retry quando um storm já está confirmado,
        pelo mesmo sinal de `paralelismo_atual`.

        Insistir a escada completa (~5,3min com os timeouts default) numa
        consulta nova só confirma devagar o que as últimas chamadas já
        mostraram. O item que falhar aqui não é descartado — fica
        pendente e volta na próxima passada, como qualquer outra falha.
        """
        cfg = self._config
        n = self.bloqueios_recentes()
        if n < 3:
            return cfg.tentativas_padrao
        taxa = n / (n + self._recentes(self._sucessos))
        return cfg.tentativas_curtas if taxa >= cfg.taxa_tregua else cfg.tentativas_padrao


# Segundos que o processo passou esperando a manutenção do PNCP (4h–5h). O
# Disjuntor os desconta do "tempo sem sucesso": nada foi perguntado ali, e
# sem isso 5 falhas às 5h desistiriam da fase por uma hora que não foi do portal.
_manutencao_s = 0.0


def registrar_manutencao(segundos):
    global _manutencao_s
    _manutencao_s += segundos


class Disjuntor:
    """Decide quando desistir de uma FASE inteira — não de uma requisição.

    Uma instância por fase/chamada: o que interessa é o progresso daquela
    fila específica. Falhas seguidas sozinhas não bastam (fila grande
    tropeça por ruído normal do PNCP mesmo com o portal saudável); só
    desiste quando falhas seguidas E tempo sem nenhum sucesso passam do
    limiar — a combinação que separa "portal fora do ar" de "ruído".
    """

    def __init__(self, config: Config = Config()):
        self._config = config
        self.seguidas = 0
        self._recomecar()

    def _recomecar(self):
        self.desde = time.monotonic()  # último sucesso (ou início da fase)
        self._manutencao0 = _manutencao_s

    def _mudo_s(self):
        """Segundos sem sucesso, sem contar a espera da manutenção."""
        esperado = _manutencao_s - self._manutencao0
        return max(0.0, time.monotonic() - self.desde - esperado)

    def sucesso(self):
        self.seguidas = 0
        self._recomecar()

    def falha(self):
        """True quando é hora de desistir da fase.

        Dois critérios, e basta um: (a) teto absoluto de contagem — cobre
        a falha BARATA (escada curta durante storm), em que o relógio
        sozinho deixaria a fase mastigar centenas de itens; (b) contagem
        mínima E tempo sem sucesso — cobre a falha LENTA, em que a
        contagem sozinha desistiria por ruído normal de fila grande.
        """
        self.seguidas += 1
        if self.seguidas >= self._config.falhas_seguidas_teto:
            return True
        return (self.seguidas >= self._config.falhas_consecutivas_limite
                and self._mudo_s() >= self._config.sem_sucesso_limite)

    @property
    def mudo_ha(self):
        """Minutos desde o último sucesso (ou desde o início da fase)."""
        return round(self._mudo_s() / 60)


class Dedup:
    """Agrupa avisos repetidos da MESMA causa por janela.

    Sem isso, um storm de centenas de falhas idênticas em requisições
    DIFERENTES (não é retry de uma só — é a mesma causa, ex. HTTP 503,
    aparecendo em milhares de contratações) produz uma linha idêntica por
    ocorrência no callback de progresso — o mesmo problema que um logger
    resolve com supressão por janela.

    Uma instância por `Motor` — não estado de módulo, mesmo motivo do
    `Adaptativo`/`Disjuntor`.
    """

    def __init__(self, janela: float = 300):
        self._janela = janela
        self._estado = {}  # chave -> (última emissão, ocorrências desde então)
        self._trava = threading.Lock()

    def registrar(self, chave, mensagem):
        """Devolve a mensagem a emitir agora (com contagem, se algo ficou
        represado), ou `None` se esta ocorrência deve ficar em silêncio —
        dentro da janela de uma emissão recente para a mesma `chave`."""
        agora = time.monotonic()
        with self._trava:
            ultimo, contagem = self._estado.get(chave, (None, 0))
            contagem += 1
            if ultimo is not None and agora - ultimo < self._janela:
                self._estado[chave] = (ultimo, contagem)
                return None
            self._estado[chave] = (agora, 0)
        if contagem > 1:
            return f"{mensagem} (×{contagem} em {self._janela / 60:.0f}min)"
        return mensagem
