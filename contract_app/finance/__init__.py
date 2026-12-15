"""Finance question workflow."""


def ask(exchange, rerank=None, client=None, label=""):
    """Run an already-created exchange through the same graph as the HTTP endpoint."""
    from .graph import QuestionRun, run_question

    run_question(QuestionRun(exchange=exchange, client=client, rerank=rerank, label=label))
    return exchange
