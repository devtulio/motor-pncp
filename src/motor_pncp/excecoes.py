"""Exceções do motor de coleta do PNCP."""


class PncpErro(Exception):
    """Falha de comunicação com o PNCP após esgotar as tentativas.

    Quando vem de uma fase em lote (`contratacoes`,
    `contratacoes_do_orgao`, `contratos`, `atas`, `pca`),
    `consultas_falhas` lista as `(rótulo, params)` que falharam ou nem
    foram tentadas — passe o erro a `Motor.refazer(erro)` pra
    repetir só elas. Vazio nos demais casos.
    """

    consultas_falhas: list = []
    support_id: str | None = None
    """Número que o PNCP mostra na página de erro do 429 ("Seu Support ID
    é ..."). Guarde-o: é o que o suporte do PNCP pede para investigar uma
    reclamação. `None` quando a resposta não trouxe."""


class EstouroDeTempo(PncpErro):
    """O servidor estourou o tempo de uma consulta por janela de datas.

    Levantada (sem repetir a mesma chamada) pelas rotas `/atualizacao`
    por CNPJ, em janela de mais de 1 dia, quando o PNCP responde HTTP 500
    depois de `Config.corte_lento_s` ou quando o prazo de leitura da
    chamada esgota (o servidor recebeu o pedido e não respondeu a tempo).
    Na janela de 1 dia (nada a dividir; no PCA, depois de tentar os planos
    do dia na API de Integração) a chamada segue a escada normal de
    tentativas e prazos e, esgotada, também sai como `EstouroDeTempo`:
    medido em 17/12/2026, esse 500 é o corte de ~51 s do servidor, e
    repetir a MESMA janela só gasta outros ~51 s (a resposta de erro não
    entra no cache do portal). O `Motor` trata este erro dividindo a
    janela ao meio; a de 1 dia que estoura vira falha da consulta
    (repescagem, `consultas_falhas`), e o erro final da fase é
    `EstouroDeTempo` se só sobraram falhas desse tipo.
    """


class ListaIncompleta(PncpErro):
    """O portal respondeu, mas a lista não fecha com o total que ele anuncia.

    Mudou durante a leitura e a releitura também não bastou, ou o portal
    não entregou tudo (página vazia no meio da lista; no PCA, também quando os itens de um plano não
    batem). Vira falha da consulta (repescagem, `consultas_falhas`), mas o
    disjuntor a ignora: não é portal fora do ar, nem consulta concluída. O erro final da fase é
    `ListaIncompleta` se só sobraram falhas desse tipo.
    """


class SyncCancelado(Exception):
    """Quem chama pediu para parar a coleta.

    Não herda de PncpErro de propósito: se herdasse, um `except PncpErro`
    de quem persiste engoliria o cancelamento e a coleta seguiria para a
    fase seguinte — o contrário do pedido. Quem levanta esta exceção é o
    próprio callback `progresso` passado ao `Motor`; ele é chamado em todo
    ponto natural da coleta (inclusive durante retry), e por isso a
    parada acontece no próximo desses pontos, não no meio de uma
    requisição em voo.
    """


class ItensIndisponiveis(PncpErro):
    """O portal respondeu 404 na listagem de itens de uma contratação.

    Não é o mesmo que "esta contratação não tem item nenhum" — um 404 sob
    carga é portal ocupado. Tratar como ausência faz quem persiste
    carimbar a contratação como concluída, e ela nunca mais é revisitada:
    os itens dela desaparecem do acervo em silêncio. Quem recebe esta
    exceção não deve marcar a contratação como sincronizada.
    """
