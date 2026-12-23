"""Uma lista paginada inteira, mesmo que o portal a mude durante a leitura.

Registro que sai da lista, ou que é atualizado e vai para o fim, faz os
seguintes subirem uma posição: um deles cai numa página já lida e se
perderia sem aviso. A leitura normal confere (o total não pode cair, e os
registros distintos têm de alcançá-lo) e, se não conferir, a lista é relida.

Releitura da ÚLTIMA página para a primeira: vai ao encontro de quem sobe,
não perde ninguém e termina mesmo numa lista grande que não para de mudar.
Só é segura em ordem crescente do campo que muda na atualização; fora dela
perderia calada, por isso a ordem é conferida e as rotas sem essa ordem
(atas seguem a inclusão) releem na ordem normal.

O PCA tem outro defeito, no portal: as páginas vêm embaralhadas, sempre do
mesmo jeito, com itens repetidos no lugar de outros. O número de linhas de
cada plano está certo; o plano com repetidos é buscado inteiro em outra rota.
"""
import collections
import json
import typing

from .excecoes import ListaIncompleta, PncpErro

# o que as rotas ordenam, medido no portal em 22/12/2026
ORDEM = {
    "/v1/contratacoes/atualizacao": "dataAtualizacaoGlobal",
    "/v1/contratacoes/publicacao": "dataPublicacaoPncp",
    "/v1/contratos/atualizacao": "dataAtualizacaoGlobal",
}
RELEITURAS = 2  # na ordem normal
FOLGA = 20      # consultas além de uma leitura inteira: sem teto, um portal
                # que prometesse sempre mais uma página não teria fim


class NaoConfere(ListaIncompleta):
    """O plano do PCA e a rota de itens não batem: pode ter mudado agora."""


class Pagina(typing.NamedTuple):
    registros: list
    restantes: int
    total: "int | None"


class Acervo:
    """O que já foi lido: cada registro uma vez, na versão mais nova."""

    def __init__(self):
        self._por_chave, self._unidades, self.total = {}, set(), None
        self.maior = 0  # maior total visto nesta leitura
        self.linhas = collections.Counter()  # plano do PCA -> itens, com repetidos
        self._sem_itens = set()  # planos do PCA que vieram vazios
        self.parada = False  # lida até o fim sem o total cair

    @property
    def registros(self):
        return list(self._por_chave.values())

    def guardar(self, pagina):
        if pagina.total is not None:
            self.total = pagina.total
            self.maior = max(self.maior, pagina.total)
        for r in pagina.registros:
            chave, unidades = _identificar(r)
            self._unidades.update(unidades)
            self._por_chave[chave] = r
            if isinstance(r, dict) and r.get("idPcaPncp"):
                self.linhas[r["idPcaPncp"]] += len(unidades)
                if not unidades:
                    self._sem_itens.add(chave)

    def embaralhado(self):
        """PCA em que veio o número de linhas anunciado, mas há repetidos."""
        linhas = sum(self.linhas.values())
        return (self.parada and linhas > len(self._unidades)
                and self.total in (linhas, linhas + len(self._sem_itens)))

    def completar_planos(self, buscar_plano):
        """Troca cada plano com repetidos por um registro só, com todos os
        itens. `buscar_plano(plano, quantos)` lê a outra rota."""
        distintos = collections.Counter(plano for plano, _ in self._unidades)
        saida = {}
        for chave, r in self._por_chave.items():
            plano = r.get("idPcaPncp")
            if distintos[plano] == self.linhas[plano]:
                saida[chave] = r
            elif plano not in saida:
                pedacos = [o for o in self._por_chave.values()
                           if o.get("idPcaPncp") == plano]
                if any({**o, "itens": 0} != {**r, "itens": 0} for o in pedacos):
                    raise NaoConfere(f"plano {plano} em pedaços com cabeçalhos diferentes")
                modelo = next(o["itens"][0] for o in pedacos if o.get("itens"))
                saida[plano] = {**r, "itens": [
                    _com_os_nomes_da_lista(i, modelo)
                    for i in buscar_plano(plano, self.linhas[plano])]}
        self._por_chave = saida

    def tem(self, registro):
        """Já lido, nesta mesma versão."""
        return self._por_chave.get(_identificar(registro)[0]) == registro

    def completo(self):
        # não se sabe se o portal conta um plano sem itens como uma linha:
        # aceita as duas contas, mas a segunda só sem nenhum repetido
        n = len(self._unidades)
        return self.total is None or n >= self.total or (
            n == sum(self.linhas.values()) and n + len(self._sem_itens) >= self.total)

    def __str__(self):
        return f"{len(self._unidades)} de {self.total}"


def _identificar(r):
    """(chave, unidades que ele vale em `totalRegistros`). No PCA o total
    conta ITENS e um plano grande vem repartido em vários registros."""
    r = r if isinstance(r, dict) else {"": r}
    if r.get("idPcaPncp"):
        return (json.dumps(r, sort_keys=True),
                [(r["idPcaPncp"], i.get("numeroItem")) for i in r.get("itens") or []])
    chave = (r.get("numeroControlePNCPAta") or r.get("numeroControlePNCP")
             or json.dumps(r, sort_keys=True))
    return chave, [chave]


# nome na lista -> nome na rota de itens do plano; os demais são iguais
_NOMES = {"descricaoItem": "descricao", "quantidadeEstimada": "quantidade",
          "nomeClassificacaoCatalogo": "nomeClassificacao"}


def _com_os_nomes_da_lista(item, modelo):
    """Os campos de `modelo`, e só eles: quem consome não vê a troca de rota."""
    faltam = [c for c in modelo if _NOMES.get(c, c) not in item]
    if faltam:
        raise PncpErro(f"item de PCA sem os campos {faltam} na rota de itens")
    return {c: item[_NOMES.get(c, c)] for c in modelo}


# o registro de plano da lista, montado com a rota de reserva
_CABECALHO = {"idPcaPncp": "numeroControlePNCP", "anoPca": "anoPca",
              "orgaoEntidadeCnpj": "cnpj", "orgaoEntidadeRazaoSocial": "razaoSocial",
              "codigoUnidade": "codigoUnidade", "nomeUnidade": "nomeUnidade",
              "dataPublicacaoPNCP": "dataPublicacaoPncp",
              "dataAtualizacaoGlobalPCA": "dataAtualizacaoGlobalPCA"}
_CAMPOS_DO_ITEM = (
    "numeroItem", "descricaoItem", "categoriaItemPcaNome", "classificacaoCatalogoId",
    "nomeClassificacaoCatalogo", "classificacaoSuperiorCodigo",
    "classificacaoSuperiorNome", "pdmCodigo", "pdmDescricao", "codigoItem",
    "grupoContratacaoCodigo", "grupoContratacaoNome", "unidadeRequisitante",
    "unidadeFornecimento", "quantidadeEstimada", "valorUnitario", "valorTotal",
    "valorOrcamentoExercicio", "dataDesejada", "dataInclusao", "dataAtualizacao")


def plano_da_reserva(plano, itens):
    return {**{c: plano[o] for c, o in _CABECALHO.items()},
            "itens": [_com_os_nomes_da_lista(i, _CAMPOS_DO_ITEM) for i in itens]}


def ler(buscar, campo_da_ordem, ao_reler, buscar_plano):
    """`buscar(numero) -> Pagina`. Devolve (acervo, está completa?).
    Releitura vazia de uma lista que tinha registros não é completa."""
    totais = []

    def anotar(numero, _buscar=buscar):
        pagina = _buscar(numero)
        if pagina.total is not None:
            totais.append(pagina.total)
        return pagina

    buscar = anotar
    acervo, completa, ultima = _em_ordem(buscar)
    for releituras in range(RELEITURAS + 1):
        if releituras:
            acervo, completa, _ = _em_ordem(buscar)
            completa = completa and bool(acervo.registros)
        if completa:
            return acervo, True
        if acervo.embaralhado():
            try:
                acervo.completar_planos(buscar_plano)
                return acervo, True
            except NaoConfere:
                # plano que mudou no meio da leitura também vem repetido
                if releituras == RELEITURAS:
                    raise
        elif ultima == 1:
            break
        if not releituras:
            ao_reler()
            invertida = campo_da_ordem and _ao_contrario(buscar, campo_da_ordem, ultima)
            if invertida:
                acervo, completa = invertida
                # Total que só cai é registro saindo: vale o último. Se também
                # subiu, as páginas podem ser de versões diferentes da lista, e
                # o total da mais velha aceitaria registro faltando: vale o maior.
                if any(a < b for a, b in zip(totais, totais[1:])):
                    acervo.total = acervo.maior
                    completa = completa and acervo.completo()
                return acervo, completa and bool(acervo.registros)
    return acervo, False


def _em_ordem(buscar):
    acervo, encolheu, numero = Acervo(), False, 1
    pagina = buscar(1)
    limite = 1 + pagina.restantes + FOLGA
    while True:
        # vazia além da primeira: a lista encolheu
        encolheu = encolheu or (numero > 1 and not pagina.registros) or (
            None not in (pagina.total, acervo.total) and pagina.total < acervo.total)
        acervo.guardar(pagina)
        if not pagina.restantes or numero == limite:
            acervo.parada = not (encolheu or pagina.restantes)
            return acervo, acervo.parada and acervo.completo(), numero
        numero += 1
        pagina = buscar(numero)


def _ao_contrario(buscar, campo, ultima):
    """(acervo, completa?), ou `None` se a lista não estava em ordem."""
    acervo, inicio_da_seguinte, corte = Acervo(), None, None
    for numero in range(ultima, 0, -1):
        pagina = buscar(numero)
        datas = [r.get(campo) or "" for r in pagina.registros]
        if datas and (not datas[0] or datas != sorted(datas)):
            return None
        if datas:
            corte = corte or datas[-1]
        # a emenda não se confere com quem subiu da página seguinte entre os dois
        # pedidos: já foi lido, ou é mais novo que o começo desta leitura
        novas = [r[campo] for r in pagina.registros
                 if not acervo.tem(r) and r[campo] <= corte]
        if novas:
            if inicio_da_seguinte and novas[-1] > inicio_da_seguinte:
                return None
            inicio_da_seguinte = novas[0]
        elif datas and not any(acervo.tem(r) for r in pagina.registros):
            return None  # página inteira mais nova que o fim: fora de ordem
        acervo.guardar(pagina)
    # Quem mudou no caminho foi para o fim, com data >= `corte` (a mais nova
    # quando a volta começou): basta descer do fim até passar dela. Quem muda
    # de novo durante uma volta de várias páginas fica para a volta seguinte;
    # a que cabe em UMA página, ou não acha nada mais novo que a volta
    # anterior, é um retrato do fim, e encerra.
    numero, topo, repetida = ultima, None, False
    for _ in range(ultima + FOLGA):
        pagina = buscar(numero)
        acervo.guardar(pagina)
        datas = [r.get(campo) or "" for r in pagina.registros]
        if datas != sorted(datas):
            return None
        if topo is None and pagina.restantes:
            numero += pagina.restantes  # a lista cresceu: o fim é mais adiante
            continue
        comeco = topo is None
        if comeco and datas:
            topo, ultima = datas[-1], numero
            if repetida and topo <= corte:
                return acervo, acervo.completo()
        if numero == 1 or (datas and corte and datas[0] < corte):
            if comeco:
                return acervo, acervo.completo()
            numero, corte, topo, repetida = ultima, topo or corte, None, True
        else:
            numero -= 1
    return acervo, False
