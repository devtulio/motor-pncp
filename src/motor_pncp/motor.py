"""Motor de coleta do PNCP — API pública do pacote.

Fronteira deliberada: o motor faz HTTP + resiliência contra o portal e
devolve registros tipados que embrulham o JSON cru do PNCP (`.raw`
continua sendo a fonte da verdade — ver `tipos.py`). Quem persiste decide
schema, upsert e o que já tem gravado; o motor não conhece banco nenhum.
Sistemas diferentes persistem de jeitos diferentes (um grava SQLite
direto, outro tem storage próprio); o motor não escolhe por eles.

Ver README.md para o porquê de cada limiar de resiliência (em `Config`).
"""
import concurrent.futures
import logging
import time
import warnings
from collections.abc import Iterable, Iterator
from datetime import date, datetime, timedelta

from . import bcb
from ._http import USER_AGENT_PADRAO, Cliente, dias_alem_do_fim
from ._resiliencia import Adaptativo, Disjuntor
from .configuracao import Config
from .dominio import (
    DATA_INICIO_PCA,
    DATA_INICIO_PNCP,
    JANELA_MAX_DIAS,
    MODALIDADES,
    amd,
    janelas,
)
from .excecoes import EstouroDeTempo, ItensIndisponiveis, ListaIncompleta, PncpErro, SyncCancelado
from .tipos import Ata, Contratacao, Contrato, Item, Orgao, PlanoPca, Resultado, TermoAditivo

_log = logging.getLogger("motor_pncp")


BASE = "https://pncp.gov.br/api/consulta"
# Itens, resultados, termos aditivos e órgãos ficam na API interna do
# portal, não na de consulta; alguns endpoints devolvem array puro (sem
# envelope data/totalPaginas).
BASE_PNCP = "https://pncp.gov.br/api/pncp"

__all__ = [
    "Motor", "Config", "PncpErro", "SyncCancelado", "ItensIndisponiveis",
    "MODALIDADES", "DATA_INICIO_PNCP", "DATA_INICIO_PCA", "JANELA_MAX_DIAS",
    "janelas", "amd",
]


class _Rotulo(str):
    """Rótulo de consulta que lembra a posição dela no lote."""

    def __new__(cls, texto, indice):
        self = super().__new__(cls, texto)
        self.indice = indice
        return self


class Motor:
    """Uma coleta do PNCP.

    Crie uma instância nova por sincronização: todo o estado adaptativo
    (bloqueios/sucessos recentes, pacing) é por instância, não de módulo
    — duas coletas no mesmo processo não se atrapalham, e o beacon nunca
    aponta para o `progresso` de uma coleta que já terminou.

    `config`, se passado, troca os limiares de resiliência (paralelismo,
    nº de tentativas, quando o disjuntor desiste) pelos do seu sistema —
    ver `Config`. O default é o medido contra o PNCP real.

    `progresso`, se passado, é chamado com uma string a cada ponto natural
    da coleta — inclusive durante retry, o "beacon" que evita minutos de
    silêncio indistinguíveis de travamento. Levantar `SyncCancelado` de
    dentro dele interrompe a coleta no próximo ponto de checagem (não no
    meio de uma requisição em voo).

    `cancelado`, se passado, é um `threading.Event`: acioná-lo interrompe
    a coleta antes da próxima requisição e acorda na hora qualquer espera
    de backoff/`Retry-After` em andamento — o beacon `progresso` não
    chega nesses trechos (fica silenciado pelo agrupamento de avisos
    repetidos), então a parada por ele pode demorar minutos num storm.
    Os dois mecanismos convivem; este é o mais rápido.

    `evento`, se passado, é chamado com um `dict` por acontecimento da
    coleta, sem o agrupamento do `progresso` (serve de contagem). Todo
    evento traz `tipo` e `t` (`time.time()`); os tipos e campos estão no
    MANUAL (seção "Eventos estruturados"). Pode ser chamado de várias
    threads ao mesmo tempo. Exceção dentro dele é logada e ignorada,
    `SyncCancelado` inclusive: para parar, use `cancelado`.
    """

    def __init__(self, *, config: Config = Config(), user_agent=USER_AGENT_PADRAO,
                 progresso=None, cancelado=None, evento=None, base=BASE,
                 base_pncp=BASE_PNCP):
        self._config = config
        self._user_agent = user_agent
        self._adaptativo = Adaptativo(config)
        self._cliente = Cliente(self._adaptativo, config=config,
                                user_agent=user_agent, progresso=progresso,
                                cancelado=cancelado, evento=evento,
                                base_pncp=base_pncp)
        self._base = base
        self._base_pncp = base_pncp

    # ── sonda ────────────────────────────────────────────────────────────

    def sonda(self) -> float:
        """Uma requisição barata pra saber se `api/consulta` responde.

        Bate em `/v1/atas` (vigência de hoje, 10 registros) — o endpoint
        que o monitor independente do PNCP usa como health-check por ser
        o mais rápido — com UMA tentativa, sem escada de retry. Devolve o
        tempo de resposta em segundos; levanta `PncpErro` se não
        respondeu. Serve pra decidir em 1s se vale iniciar uma coleta ou
        se é melhor esperar o portal — não diz nada sobre `api/pncp`
        (itens/resultados), que cai separado.
        """
        hoje = amd(date.today())
        inicio = time.monotonic()
        self._cliente.get(self._base, "/v1/atas",
                          {"dataInicial": hoje, "dataFinal": hoje,
                           "pagina": 1, "tamanhoPagina": 10},
                          tentativas=1, modo_404="retry")
        return time.monotonic() - inicio

    # ── infraestrutura comum das fases baixadas em paralelo com disjuntor ─

    def _baixar_com_disjuntor(self, caminho, consultas, *, rotulo_fase, tipo,
                              tamanho_pagina=500, dividir=None):
        """Baixa uma lista de `(rótulo, params)` com disjuntor e beacon de
        progresso, gerando os registros (já embrulhados em `tipo`)
        conforme chegam.

        Compartilhada por toda fase que baixa uma lista fixa de consultas
        (contratações por município ou por órgão, contratos, atas, PCA) —
        a única diferença entre
        elas é como cada uma monta `consultas` e em que tipo embrulha o
        resultado; a resiliência é uma preocupação só, não uma por fase.

        **Repescagem:** as consultas que falharam na primeira passada são
        repetidas UMA vez ao fim do lote, depois de
        `Config.repescagem_pausa` segundos. O caso medido que motivou: o
        WAF do portal barra 1 ou 2 consultas de 26 com 429 e libera
        sozinho em ~15s — sem isto, quem consome refazia a janela inteira
        por causa de uma consulta. É retry de transporte, não
        orquestração: a lista de consultas é a mesma, nada é inferido.

        Levanta `PncpErro` — cedo, se o disjuntor desistir da fase, ou no
        fim, se alguma consulta seguiu falhando depois da repescagem. Em
        ambos os casos o erro carrega `consultas_falhas` (as que falharam
        E as que nem foram tentadas), pra `Motor.refazer(erro)` repetir só
        elas. O que já foi gerado antes quem consome já processou (falha
        ≠ ausência; não avance sua marca d'água sobre uma falha parcial).

        **Divisão da janela:** com `dividir=(chave_inicio, chave_fim)`, uma
        consulta que levanta `EstouroDeTempo` (o corte de ~51 s do
        servidor) não é dada como falha nem repetida: é trocada por duas
        metades da mesma janela, consultadas na sequência, até 1 dia. A
        divisão conta no disjuntor (é tempo gasto sem resposta), pra um
        portal travado não fazer a fase consultar a árvore inteira. Só
        a janela de 1 dia que estoura segue como falha comum (repescagem,
        `consultas_falhas`). Nenhum período fica de fora: as duas metades
        cobrem exatamente a janela dividida.

        **Lista que não fecha** (`ListaIncompleta`) é falha da consulta, mas
        o disjuntor a ignora: o portal respondeu, só não entregou tudo.
        """
        disjuntor = Disjuntor(self._config)
        total = len(consultas)
        # rótulo não é único (o mesmo nome de modalidade se repete a cada
        # janela); o índice viaja junto pra saber QUAL consulta voltou,
        # sem mudar o protocolo (rótulo, lote, erro) de `Cliente.baixar`
        pendentes = dict(enumerate(consultas))
        proximo_indice = len(pendentes)
        feitas = 0
        falhas = {}  # índice -> (rótulo, última falha) da consulta

        def erro_final(mensagem):
            # só falhas de um mesmo tipo (janelas de 1 dia que o servidor não
            # conseguiu responder, ou listas que não fecham): subclasse, pra
            # quem está por cima saber que repetir a fase inteira não adianta
            sobraram = [falhas[i][1] if i in falhas else None for i in pendentes]
            classe = next((c for c in (EstouroDeTempo, ListaIncompleta) if sobraram
                           and all(isinstance(e, c) for e in sobraram)), PncpErro)
            erro = classe(mensagem)
            erro.consultas_falhas = [pendentes[i] for i in sorted(pendentes)]
            erro._refazer = (caminho, tamanho_pagina, rotulo_fase, tipo, dividir)
            return erro

        def parar_fase(motivo):
            mensagem = (
                f"{rotulo_fase}: parado após {disjuntor.seguidas} "
                f"falhas seguidas e {disjuntor.mudo_ha}min sem "
                f"nenhuma resposta boa — {len(pendentes)} "
                f"consultas por fazer — {motivo}")
            self._cliente.emitir(
                "disjuntor", rotulo_fase=rotulo_fase,
                mensagem=mensagem, seguidas=disjuntor.seguidas,
                mudo_min=disjuntor.mudo_ha, pendentes=len(pendentes))
            raise erro_final(mensagem)

        for passada in (1, 2):
            if passada == 2:
                self._cliente.emitir("repescagem", rotulo_fase=rotulo_fase,
                                     pendentes=len(pendentes),
                                     pausa_s=self._config.repescagem_pausa)
                self._cliente.avisar_progresso(
                    f"{rotulo_fase} — repetindo {len(pendentes)} consulta(s) "
                    f"que falharam, em {self._config.repescagem_pausa:.0f}s…")
                self._cliente._dormir(self._config.repescagem_pausa)
            lote_atual = [(_Rotulo(r, i), p) for i, (r, p) in pendentes.items()]
            while lote_atual:
                metades_novas = []  # janelas que estouraram e viraram duas
                gerador = self._cliente.baixar(self._base, caminho, lote_atual,
                                               tamanho_pagina, com_medida=True)
                try:
                    for rotulo, lote, erro, *resto in gerador:
                        medida = resto[0] if resto else {}
                        indice = getattr(rotulo, "indice", None)
                        filhas = (self._metades(pendentes[indice][1], dividir)
                                  if erro and dividir and indice in pendentes
                                  and isinstance(erro, EstouroDeTempo) else None)
                        if passada == 1 and not filhas:
                            feitas += 1
                        # sai quando a consulta TERMINA: sem reticência (parecia
                        # início) e com o erro, que antes não aparecia aqui
                        self._cliente.avisar_progresso(
                            f"{rotulo_fase} — {rotulo} ({feitas}/{total})"
                            + (f" — falhou: {erro}" if erro else ""))
                        self._cliente.emitir(
                            "consulta_fim", rotulo_fase=rotulo_fase,
                            rotulo=str(rotulo), indice=indice, total=total,
                            feitas=feitas, passada=passada,
                            registros=len(lote),
                            erro=None if filhas else (str(erro) if erro else None),
                            dividida=bool(filhas), **medida)
                        if filhas:
                            # estouro de tempo do servidor: a consulta não é
                            # dada como falha nem se repete a mesma janela;
                            # troca por duas metades
                            del pendentes[indice]
                            for rotulo_filha, params_filha in filhas:
                                pendentes[proximo_indice] = (rotulo_filha, params_filha)
                                metades_novas.append(
                                    (_Rotulo(rotulo_filha, proximo_indice), params_filha))
                                proximo_indice += 1
                            if passada == 1:
                                total += 1  # a pai saiu e entraram duas
                            self._cliente.emitir(
                                "janela_dividida", rotulo_fase=rotulo_fase,
                                rotulo=str(rotulo),
                                metades=[[p[dividir[0]], p[dividir[1]]]
                                         for _, p in filhas])
                            self._cliente.avisar_progresso(
                                f"{rotulo_fase} — {rotulo} estourou o tempo do "
                                "servidor; dividindo a janela ao meio")
                            # a divisão não é falha da consulta, mas é tempo
                            # gasto sem resposta: conta no disjuntor, senão um
                            # portal travado consultaria a árvore inteira
                            # (~45x os pedidos) antes de alguém desistir
                            if disjuntor.falha():
                                parar_fase(f"{rotulo}: {erro}")
                            continue
                        if erro:
                            falhas[indice] = rotulo, erro
                            # lista que não fecha não conta: o portal respondeu
                            # (não é falha), mas nada foi entregue (nem sucesso)
                            if not isinstance(erro, ListaIncompleta) and disjuntor.falha():
                                parar_fase(f"{rotulo}: {erro}")
                            continue
                        disjuntor.sucesso()
                        pendentes.pop(indice, None)
                        for raw in lote:
                            yield tipo(raw)
                finally:
                    gerador.close()
                lote_atual = metades_novas
            if not pendentes:
                return
        rotulo, erro = falhas[min(pendentes)]
        raise erro_final(
            f"{rotulo_fase}: {len(pendentes)} de {total} consultas falharam "
            f"(mesmo depois de repetidas) — {rotulo}: {erro}")

    def refazer(self, erro: PncpErro) -> Iterator:
        """Repete só as consultas que falharam numa fase em lote.

        `erro` é o `PncpErro` levantado por `contratacoes`,
        `contratacoes_do_orgao`, `contratos`, `atas` ou `pca` (volta pela
        mesma rota da fase de origem). Gera os mesmos registros tipados daquela fase,
        só das consultas em `erro.consultas_falhas` — em vez de refazer a
        janela inteira por causa de uma consulta. Se alguma seguir
        falhando, levanta outro `PncpErro`, com as que sobraram; pode
        chamar de novo com ele. Só avance sua marca d'água quando um
        `refazer` terminar sem erro.
        """
        if not getattr(erro, "_refazer", None):
            raise ValueError(
                "este erro não veio de uma fase em lote do Motor "
                "(contratacoes/contratos/atas/pca) — não há o que refazer")
        caminho, tamanho_pagina, rotulo_fase, tipo, dividir = erro._refazer
        yield from self._baixar_com_disjuntor(
            caminho, list(erro.consultas_falhas), rotulo_fase=rotulo_fase,
            tipo=tipo, tamanho_pagina=tamanho_pagina, dividir=dividir)

    @staticmethod
    def _metades(params, chaves):
        """Divide ao meio a janela de datas de uma consulta: duas
        `(rótulo, params)` que cobrem exatamente [início, fim], ou `None`
        se a janela já tem 1 dia (ou as datas não são AAAAMMDD)."""
        ini_chave, fim_chave = chaves
        extra = dias_alem_do_fim(fim_chave)
        try:
            a = datetime.strptime(params[ini_chave], "%Y%m%d").date()
            b = datetime.strptime(params[fim_chave], "%Y%m%d").date() - extra
        except (KeyError, ValueError):
            return None
        if b <= a:
            return None
        meio = a + timedelta(days=(b - a).days // 2)
        return [(amd(x), {**params, ini_chave: amd(x), fim_chave: amd(y + extra)})
                for x, y in ((a, meio), (meio + timedelta(days=1), b))]

    def _janela_generica(self, caminho, params_extra, inicio, fim, *, rotulo_fase,
                         tipo, chaves_data=("dataInicial", "dataFinal"),
                         tamanho_pagina=500):
        """Monta as consultas de uma fase que consulta por CNPJ + janela
        de datas, sem o loop de modalidade de `contratacoes` (contratos,
        atas, PCA), e delega o download pra `_baixar_com_disjuntor`."""
        ini_chave, fim_chave = chaves_data
        extra = dias_alem_do_fim(fim_chave)
        consultas = [(amd(a), {**params_extra, ini_chave: amd(a), fim_chave: amd(b + extra)})
                    for a, b in janelas(inicio, fim)]
        yield from self._baixar_com_disjuntor(
            caminho, consultas, rotulo_fase=rotulo_fase, tipo=tipo,
            tamanho_pagina=tamanho_pagina,
            dividir=chaves_data if self._config.dividir_janelas else None)

    # ── contratações ─────────────────────────────────────────────────────

    @staticmethod
    def _modalidades(modalidades):
        """`None` = as 20 de `MODALIDADES`; senão a lista pedida, validada.
        Código desconhecido levanta `ValueError` — ignorá-lo em silêncio
        seria buraco no acervo (falha ≠ ausência)."""
        if modalidades is None:
            return dict(MODALIDADES)
        modalidades = list(modalidades)
        ruins = [m for m in modalidades if m not in MODALIDADES]
        if ruins or not modalidades:
            raise ValueError(f"modalidades inválidas: {ruins or 'lista vazia'} "
                             f"(válidas: {sorted(MODALIDADES)})")
        return {m: MODALIDADES[m] for m in modalidades}

    def contratacoes(self, codigo_ibge, inicio: date, fim: date,
                     modalidades=None) -> Iterator[Contratacao]:
        """Gera `Contratacao` atualizadas de um município, por modalidade e
        janela de datas.

        São 20 modalidades (`MODALIDADES`) × janelas de até 364 dias, todas independentes
        (a API exige o loop por modalidade mesmo quando a maioria não
        devolve nada para um município pequeno). Baixadas em paralelo
        conforme a saúde do portal.

        Levanta `PncpErro` se alguma consulta falhar — o que já foi
        gerado antes disso quem consome já processou; não avance sua
        marca d'água de sincronização se isso acontecer, ou o buraco
        fica no acervo pra sempre (falha ≠ ausência). Se o disjuntor
        decidir que a fase morreu (muitas falhas seguidas, tempo demais
        sem nenhum sucesso), as consultas restantes nem são tentadas.

        `modalidades`: lista de códigos de `MODALIDADES` para restringir o
        laço (ex.: reler só as 14–20); `None` = as 20. Código fora da
        tabela levanta `ValueError`.
        """
        consultas = [(nome, {"dataInicial": amd(a), "dataFinal": amd(b),
                             "codigoModalidadeContratacao": codigo,
                             "codigoMunicipioIbge": codigo_ibge})
                    for codigo, nome in self._modalidades(modalidades).items()
                    for a, b in janelas(inicio, fim)]
        yield from self._baixar_com_disjuntor(
            "/v1/contratacoes/atualizacao", consultas, rotulo_fase="Contratações",
            tipo=Contratacao, tamanho_pagina=50)

    def contar_contratacoes(self, codigo_ibge, inicio: date = DATA_INICIO_PNCP,
                            fim: date | None = None) -> dict:
        """Quantas contratações um município tem, sem baixar nenhuma.

        Lê `totalRegistros` do envelope da primeira página de cada
        consulta — paginar tudo só pra contar custa centenas de
        requisições e, num município grande, não termina. Devolve
        `{"total": int, "parcial": bool}`; `parcial=True` quando alguma
        consulta falhou (o total é subestimado, nunca superestimado).
        """
        return self._contar("/v1/contratacoes/atualizacao",
                            {"codigoMunicipioIbge": str(codigo_ibge)}, inicio, fim)

    def contratacoes_do_orgao(self, cnpj, inicio: date, fim: date,
                              modalidades=None) -> Iterator[Contratacao]:
        """Gera `Contratacao` de UM órgão (por CNPJ), publicadas na janela.

        Para observar um órgão fora do município que você sincroniza — um
        tribunal de contas, uma secretaria estadual — sem baixar a cidade
        inteira em que as unidades dele ficam. Mesmas 20 modalidades ×
        janelas de até 364 dias, mesma resiliência e mesmo erro de
        `contratacoes` (repescagem, `PncpErro.consultas_falhas`,
        `Motor.refazer`).

        **Usa a rota de PUBLICAÇÃO, não a de atualização.** As duas
        declaram o filtro `cnpj`, mas `/v1/contratacoes/atualizacao` com
        ele responde HTTP 500 ou não responde (medido em dois dias
        diferentes); `/v1/contratacoes/publicacao` responde e devolve só o
        órgão pedido. Consequência que muda a sua sincronização: a janela
        aqui é da data de PUBLICAÇÃO. Uma contratação publicada antes da
        janela e alterada depois (homologação, retificação) não volta.
        **Não use marca d'água incremental com este método: releia a
        janela inteira do órgão a cada sincronização** e deixe o seu
        upsert absorver o que mudou. Para um órgão só, o volume costuma
        ser pequeno — confira com `contar_contratacoes_do_orgao`.

        `modalidades`: como em `contratacoes` (`None` = as 20).
        """
        consultas = [(nome, {"dataInicial": amd(a), "dataFinal": amd(b),
                             "codigoModalidadeContratacao": codigo,
                             "cnpj": cnpj})
                    for codigo, nome in self._modalidades(modalidades).items()
                    for a, b in janelas(inicio, fim)]
        yield from self._baixar_com_disjuntor(
            "/v1/contratacoes/publicacao", consultas,
            rotulo_fase="Contratações do órgão", tipo=Contratacao, tamanho_pagina=50)

    def contratacoes_da_uf(self, uf, inicio: date, fim: date,
                           modalidades=None) -> Iterator[Contratacao]:
        """Gera `Contratacao` atualizadas de uma UF inteira (ex.: "SP"),
        pela rota de ATUALIZAÇÃO com o filtro `uf` — mesma semântica de
        `contratacoes` (marca d'água incremental vale), sem o loop por
        município. Serve para releitura em massa (medido em 09/12/2026:
        modalidades 14–20 de SP em 3 janelas = 21 consultas, em vez de
        milhares por município) e para carga inicial de um estado.

        `modalidades`: como em `contratacoes` (`None` = as 20). Mesma
        resiliência e mesmo erro (repescagem, `PncpErro.consultas_falhas`,
        `Motor.refazer`). Uma UF com muitos registros pagina muito: para
        modalidades grandes (ex.: pregão) confira antes o volume.
        """
        uf = str(uf).strip().upper()
        if len(uf) != 2 or not uf.isalpha():
            raise ValueError(f"UF inválida: {uf!r} (esperado a sigla, ex.: 'SP')")
        consultas = [(nome, {"dataInicial": amd(a), "dataFinal": amd(b),
                             "codigoModalidadeContratacao": codigo, "uf": uf})
                    for codigo, nome in self._modalidades(modalidades).items()
                    for a, b in janelas(inicio, fim)]
        yield from self._baixar_com_disjuntor(
            "/v1/contratacoes/atualizacao", consultas, rotulo_fase=f"Contratações {uf}",
            tipo=Contratacao, tamanho_pagina=50)

    def contar_contratacoes_do_orgao(self, cnpj, inicio: date = DATA_INICIO_PNCP,
                                     fim: date | None = None) -> dict:
        """Quantas contratações um órgão publicou, sem baixar nenhuma —
        mesmo envelope, mesma rota de publicação e mesmo retorno de
        `contar_contratacoes`. Serve pra decidir se reler a janela inteira
        a cada sincronização é barato (quase sempre é)."""
        return self._contar("/v1/contratacoes/publicacao", {"cnpj": cnpj}, inicio, fim)

    def _contar(self, caminho, filtro, inicio, fim):
        fim = fim or date.today()
        consultas = [{"dataInicial": amd(a), "dataFinal": amd(b),
                     "codigoModalidadeContratacao": codigo, **filtro,
                     "pagina": 1, "tamanhoPagina": 10}
                    for codigo in MODALIDADES
                    for a, b in janelas(inicio, fim)]
        conexoes = min(self._adaptativo.paralelismo_atual(), len(consultas))
        falhas = 0

        def uma(params):
            nonlocal falhas
            try:
                d = self._cliente.get(self._base, caminho, params, modo_404="retry")
            except PncpErro:
                falhas += 1
                return 0
            return (d or {}).get("totalRegistros") or 0

        if conexoes <= 1:
            total = sum(uma(p) for p in consultas)
        else:
            with concurrent.futures.ThreadPoolExecutor(conexoes) as ex:
                total = sum(ex.map(uma, consultas))
        return {"total": total, "parcial": falhas > 0}

    # ── contratos, atas, PCA (fase 2 — por CNPJ de órgão) ───────────────

    def contratos(self, cnpj, inicio: date, fim: date) -> Iterator[Contrato]:
        """Gera `Contrato` de um órgão atualizados na janela — a API não
        filtra por município, só por CNPJ."""
        yield from self._janela_generica("/v1/contratos/atualizacao",
                                         {"cnpjOrgao": cnpj}, inicio, fim,
                                         rotulo_fase="Contratos", tipo=Contrato)

    def atas(self, cnpj, inicio: date, fim: date) -> Iterator[Ata]:
        """Gera `Ata` de registro de preços de um órgão atualizadas na
        janela."""
        yield from self._janela_generica("/v1/atas/atualizacao",
                                         {"cnpj": cnpj}, inicio, fim,
                                         rotulo_fase="Atas", tipo=Ata)

    def pca(self, cnpj, inicio: date, fim: date) -> Iterator[PlanoPca]:
        """Gera `PlanoPca` (Plano de Contratações Anual) de um órgão
        cuja data de atualização do PLANO cai na janela. Alteração só de
        item que não move a data do plano não aparece: janela de
        04–07/11/2026 devolveu 0 planos com itens alterados em 04–06/11
        (medido em 17/11/2026). Pegar item alterado exige janela larga ou leitura
        do plano inteiro — decisão do consumidor.

        Plano grande vem do portal em vários registros. Quando a rota repete
        itens entre as páginas e omite outros, o plano sai num registro só,
        com os itens completos, buscados na API de Integração. É também de lá que
        vêm os planos de um dia único que estoura o tempo do servidor.

        Este endpoint usa `dataInicio`/`dataFim` — os demais usam
        `dataInicial`/`dataFinal` (verificado contra a API real,
        2026-07-29) — e rejeita datas anteriores a `DATA_INICIO_PCA`. O dia
        `fim` entra: o portal não inclui o `dataFim`, e o motor pede o seguinte.
        """
        inicio = max(inicio, DATA_INICIO_PCA)
        if inicio > fim:
            return
        yield from self._janela_generica("/v1/pca/atualizacao", {"cnpj": cnpj},
                                         inicio, fim, rotulo_fase="PCA",
                                         tipo=PlanoPca,
                                         chaves_data=("dataInicio", "dataFim"))

    # ── órgãos ───────────────────────────────────────────────────────────

    def consultar_orgao(self, cnpj) -> Orgao | None:
        """`Orgao` do CNPJ no PNCP (razão social, esfera) — `None` se o
        CNPJ não existe no portal."""
        raw = self._cliente.get(self._base_pncp, f"/v1/orgaos/{cnpj}", {})
        return Orgao(raw) if raw else None

    def consultar_contratacao(self, cnpj, ano, sequencial) -> Contratacao | None:
        """UMA `Contratacao` pelo órgão, ano e sequencial (API de Consulta),
        sem baixar a janela — `None` se o portal não a tem."""
        raw = self._cliente.get(
            self._base, f"/v1/orgaos/{cnpj}/compras/{ano}/{sequencial}", {})
        return Contratacao(raw) if raw else None

    def modalidades_ativas(self) -> dict[int, str]:
        """Tabela viva de modalidades do PNCP (`/v1/modalidades`): código →
        nome, só as ativas. Serve para conferir se `MODALIDADES` ficou para
        trás — o motor nunca pede um código que não esteja nela."""
        raw = self._cliente.get(self._base_pncp, "/v1/modalidades", {})
        return {m["id"]: m["nome"] for m in raw or [] if m.get("statusAtivo")}

    # ── itens e resultados ───────────────────────────────────────────────

    def itens_da_compra(self, cnpj, ano, sequencial) -> Iterator[Item]:
        """Gera `Item` de uma contratação (endpoint devolve array puro,
        paginado — sem envelope `totalPaginas`; o único sinal de fim é a
        página vir com MENOS de `tamanhoPagina`).

        Levanta `ItensIndisponiveis` em 404 — não confundir com "esta
        contratação não tem item nenhum" (ver a exceção).

        Página vazia é fim, em qualquer posição — inclusive depois de uma
        página cheia. Não dá pra ter aqui o guard de `Cliente.paginar`
        ("página 2+ vazia = portal engasgado"): sem envelope, uma página
        cheia obriga a pedir a próxima, e numa contratação com múltiplo
        exato de 100 itens a próxima vem legitimamente `[]` (verificado
        contra o portal: além do fim é 200 com array vazio, não 404).
        Um guard ali condenava essas contratações a falhar pra sempre —
        achado de teste de propriedade, não de incidente. O soluço real
        do portal chega como 5xx/timeout/HTML, que o retry cobre.
        """
        pagina = 1
        while True:
            lote = self._cliente.get(
                self._base_pncp,
                f"/v1/orgaos/{cnpj}/compras/{ano}/{sequencial}/itens",
                {"pagina": pagina, "tamanhoPagina": 100}, modo_404="erro")
            if not lote:
                return
            for raw in lote:
                yield Item(raw)
            if len(lote) < 100:
                return
            pagina += 1

    def resultado_do_item(self, cnpj, ano, sequencial, numero_item,
                          pacing=True) -> Resultado | None:
        """`Resultado` homologado de um item: vencedor e valor unitário
        fechado, ou `None` se o item ainda não tem resultado.

        `pacing=False` desliga o intervalo mínimo só nesta chamada — o
        motor não usa mais isso (o pacing vale também em paralelo); o
        parâmetro fica por compatibilidade."""
        lote = self._cliente.get(
            self._base_pncp,
            f"/v1/orgaos/{cnpj}/compras/{ano}/{sequencial}/itens/"
            f"{numero_item}/resultados", {}, pacing=pacing)
        if not lote:
            return None
        # o mais recente não cancelado é o que vale
        validos = [r for r in lote if not r.get("dataCancelamento")]
        return Resultado((validos or lote)[0])

    @staticmethod
    def _avisar_item(on_item, contratacao, feitos, total):
        """Chama `on_item` como cortesia: o que ele levantar não derruba a
        coleta, exceto o pedido de parada."""
        if on_item is None:
            return
        try:
            on_item(contratacao, feitos, total)
        except SyncCancelado:
            raise
        except Exception:
            pass

    def itens_e_resultados(
            self, contratacoes: Iterable[dict], *, pendente=None, on_erro=None,
            on_item=None,
    ) -> Iterator[tuple[dict, list[tuple[Item, Resultado | None]]]]:
        """Para cada contratação, busca itens e resultados homologados.

        `contratacoes`: iterável de dicts com pelo menos `orgao_cnpj`,
        `ano`, `sequencial` — qualquer outra chave passa intacta para
        `pendente`/o registro gerado, útil pra você casar de volta com a
        sua própria linha.

        `pendente(contratacao, item: Item) -> bool`, opcional (default:
        todos os itens): decide se um item precisa de resultado buscado
        de novo. Sem isso, todo item com `temResultado` busca resultado
        sempre — caro numa contratação já conhecida onde só a
        `dataAtualizacao` cosmética mudou. Você decide com base no que já
        tem gravado; o motor não sabe. Para decidir QUAIS contratações
        entram aqui, compare `Contratacao.data_atualizacao_global`, não
        `data_atualizacao`: só a global muda quando itens ou resultados
        mudam. **Cuidado ao implementar**: não
        basta comparar `item.data_atualizacao` com o que você já tem —
        uma coleta anterior pode ter sido interrompida DEPOIS de listar o
        item mas ANTES de buscar o resultado dele; nesse caso a
        `dataAtualizacao` não muda, e um `pendente` que só olha a data
        deixa esse item sem resultado pra sempre. Trate como pendente
        também quando `item.tem_resultado` é `True` mas o resultado que
        você já tem gravado pra ele é `None`.

        `on_erro(contratacao, excecao)`, opcional: chamado a cada
        contratação que falhar. O motor continua as demais e só desiste
        da fase inteira via disjuntor (mesmo critério de `contratacoes`:
        falhas seguidas E tempo sem nenhum sucesso) — uma contratação
        quebrada não pode travar a fila inteira.

        `on_item(contratacao, feitos: int, total: int)`, opcional:
        progresso DENTRO de uma contratação. `total` é quantos resultados
        serão buscados nela — os itens com `temResultado`, depois do
        filtro `pendente`. É chamado uma vez com `feitos=0` logo depois
        da listagem dos itens (antes da primeira resposta) e de novo a
        cada resultado que chega, até `feitos == total`. Contratação sem
        resultado a buscar recebe uma única chamada `(0, 0)`. Existe
        porque o registro só é gerado depois de TODOS os resultados: numa
        compra com centenas de itens e o portal lento, isso são dezenas
        de minutos sem nenhum sinal — indistinguível de travamento.
        Se a busca de um resultado falhar, a contratação vai pro
        `on_erro` e `feitos` não chega a `total`.

        Exceção levantada dentro de `on_item` é cortesia, como no
        `progresso`: é engolida e NÃO derruba a coleta — exceto
        `SyncCancelado`, que propaga e para tudo. `on_item` é chamado
        sempre da thread que está iterando este gerador, nunca das
        threads que buscam os resultados: dá pra gravar no banco de
        dentro dele sem se preocupar com conexão por thread.

        Gera `(contratacao, [(Item, Resultado | None), ...])` — uma
        tupla por contratação, só depois que TODOS os itens dela (e
        resultados, buscados em paralelo) chegaram. Contratação com 404
        na listagem de itens não aparece nesta chamada — fica pendente
        para a próxima; as demais continuam normalmente.
        """
        pendente = pendente or (lambda contratacao, item: True)
        disjuntor = Disjuntor(self._config)
        pendentes = list(contratacoes)
        for i, c in enumerate(pendentes, 1):
            self._cliente.avisar_progresso(
                f"Itens — contratação {i} de {len(pendentes)}…")
            try:
                todos = list(self.itens_da_compra(c["orgao_cnpj"], c["ano"],
                                                   c["sequencial"]))
                itens = [item for item in todos if pendente(c, item)]
                com_resultado = [item for item in itens if item.tem_resultado]
                resultados = {}
                total = len(com_resultado)
                self._avisar_item(on_item, c, 0, total)
                if com_resultado:
                    # os resultados são independentes entre si: buscar em
                    # paralelo
                    conexoes = min(self._adaptativo.paralelismo_atual(),
                                  len(com_resultado))
                    ex = concurrent.futures.ThreadPoolExecutor(conexoes)
                    try:
                        futuros = {
                            ex.submit(self.resultado_do_item, c["orgao_cnpj"],
                                     c["ano"], c["sequencial"], item.numero_item):
                                item.numero_item
                            for item in com_resultado}
                        # `as_completed` roda na thread que itera este
                        # gerador: é dela que `on_item` é chamado, não das
                        # threads do pool
                        for feitos, f in enumerate(
                                concurrent.futures.as_completed(futuros), 1):
                            resultados[futuros[f]] = f.result()
                            self._avisar_item(on_item, c, feitos, total)
                    finally:
                        ex.shutdown(wait=True, cancel_futures=True)
                disjuntor.sucesso()
                yield c, [(item, resultados.get(item.numero_item))
                         for item in itens]
            except ItensIndisponiveis as e:
                if on_erro:
                    on_erro(c, e)
                if disjuntor.falha():
                    raise PncpErro(
                        f"parado após {disjuntor.seguidas} listagens de "
                        f"itens seguidas sem resposta (404) e "
                        f"{disjuntor.mudo_ha}min sem nenhuma contratação "
                        f"concluída, em {i} de {len(pendentes)} "
                        "contratações") from e
            except PncpErro as e:
                if on_erro:
                    on_erro(c, e)
                if disjuntor.falha():
                    raise PncpErro(
                        f"parado após {disjuntor.seguidas} falhas seguidas "
                        f"e {disjuntor.mudo_ha}min sem nenhuma contratação "
                        f"concluída, em {i} de {len(pendentes)} "
                        f"contratações — {e}") from e

    # ── termos aditivos (fase opcional — contratos já sincronizados) ────

    def _quantidade_termos(self, cnpj, ano, sequencial):
        """Chamada barata antes da cara: pula contrato sem aditivo
        nenhum, sem pagar o custo de listar termos que não existem."""
        r = self._cliente.get(
            self._base_pncp,
            f"/v1/orgaos/{cnpj}/contratos/{ano}/{sequencial}/termos/quantidade",
            {}, modo_404="erro")
        if isinstance(r, dict):
            return r.get("quantidade", 0)
        return r or 0

    def _termos_do_contrato(self, cnpj, ano, sequencial, quantidade):
        """A rota pagina, mas sem parâmetros devolveu a lista inteira em
        tudo o que foi medido (até 24 termos). Só se vier menos que
        `quantidade` pede as páginas. Página curta não é fim: o teto de
        `tamanhoPagina` desta rota é desconhecido; o fim é a página vazia
        (medido: além do fim vem 204)."""
        caminho = f"/v1/orgaos/{cnpj}/contratos/{ano}/{sequencial}/termos"
        termos = self._cliente.get(self._base_pncp, caminho, {}, modo_404="erro") or []
        vistos = {t.get("sequencialTermoContrato") for t in termos}
        # teto: se `pagina` funciona, cada página traz ao menos um termo
        for pagina in range(1, quantidade + 2):
            if len(termos) >= quantidade:
                break
            try:
                lote = self._cliente.get(
                    self._base_pncp, caminho,
                    {"pagina": pagina, "tamanhoPagina": 100}, modo_404="erro")
            except ItensIndisponiveis:
                break  # 404 além do fim: não descarta a lista que já veio
            if not lote:
                break
            # a página 1 costuma repetir o que a chamada sem parâmetros trouxe
            novos = [t for t in lote if t.get("sequencialTermoContrato") not in vistos]
            termos += novos
            vistos.update(t.get("sequencialTermoContrato") for t in novos)
        if len(termos) < quantidade:
            # sem "em host/rota": essa forma é a das falhas de requisição
            _log.warning("termos do contrato %s/%s/%s incompletos: %d de %d",
                         cnpj, ano, sequencial, len(termos), quantidade)
        return termos

    def termos_aditivos(self, contratos: Iterable[dict], *,
                        on_erro=None) -> Iterator[tuple[dict, list[TermoAditivo]]]:
        """Para cada contrato, busca os termos aditivos (se houver).

        `contratos`: iterável de dicts com pelo menos `orgao_cnpj`, `ano`,
        `sequencial`. `on_erro`, mesmo contrato do `itens_e_resultados`.

        Gera `(contrato, [TermoAditivo, ...])` — lista vazia quando o
        contrato não tem aditivo (ainda assim é gerado, pra você saber
        que já foi verificado e não precisa checar de novo). Termo
        aditivo é evento raro e definitivo por contrato — ao contrário de
        itens, não há necessidade de revisitar o que já foi verificado.
        Exceção: se o portal entregar menos termos do que anuncia, a lista
        sai incompleta, com um `WARNING` no logger `motor_pncp`.
        """
        disjuntor = Disjuntor(self._config)
        pendentes = list(contratos)
        for i, c in enumerate(pendentes, 1):
            self._cliente.avisar_progresso(
                f"Termos aditivos — contrato {i} de {len(pendentes)}…")
            try:
                qtd = self._quantidade_termos(c["orgao_cnpj"], c["ano"],
                                              c["sequencial"])
                termos = []
                if qtd:
                    termos = [TermoAditivo(t) for t in self._termos_do_contrato(
                        c["orgao_cnpj"], c["ano"], c["sequencial"], qtd)]
                disjuntor.sucesso()
                yield c, termos
            except ItensIndisponiveis as e:
                if on_erro:
                    on_erro(c, e)
                if disjuntor.falha():
                    raise PncpErro(
                        f"parado após {disjuntor.seguidas} consultas de "
                        f"termos seguidas sem resposta (404) e "
                        f"{disjuntor.mudo_ha}min sem nenhum contrato "
                        f"concluído, em {i} de {len(pendentes)} "
                        "contratos") from e
            except PncpErro as e:
                if on_erro:
                    on_erro(c, e)
                if disjuntor.falha():
                    raise PncpErro(
                        f"parado após {disjuntor.seguidas} falhas seguidas "
                        f"e {disjuntor.mudo_ha}min sem nenhum contrato "
                        f"concluído, em {i} de {len(pendentes)} "
                        f"contratos — {e}") from e

    # ── correção monetária (DEPRECADO — ver `motor_pncp.ipca`) ──────────

    def ipca(self, inicio: str | None = None) -> Iterator[dict]:
        """DEPRECADO desde 1.2.0; sai em 2.0.0. Use `motor_pncp.ipca(inicio,
        config=..., user_agent=...)` — mesma saída, mas com cliente próprio:
        uma falha do BCB não suja mais o contador de bloqueios do PNCP.
        """
        warnings.warn(
            "Motor.ipca() está deprecado desde 1.2.0 e sai em 2.0.0; use "
            "motor_pncp.ipca(inicio, config=..., user_agent=...)",
            DeprecationWarning, stacklevel=2)
        return bcb.ipca(inicio, config=self._config, user_agent=self._user_agent)
