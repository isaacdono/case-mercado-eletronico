import asyncio
import os
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

from langchain_core.runnables import RunnableLambda
from langfuse import Langfuse
from langfuse._client.resource_manager import LangfuseResourceManager
from langfuse.langchain import CallbackHandler
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

os.environ.setdefault("DATABASE_URL", "sqlite:///:memory:")

from app.agent import runner  # noqa: E402
from app.api import requisicoes as requisicoes_api  # noqa: E402
from app.observability import langfuse as lf_obs  # noqa: E402
from app.schemas.requisicao import DecisaoAgente, ItemEscolhido, PedidoChatInput  # noqa: E402


def _limpar_env_langfuse(monkeypatch):
    for chave in (
        "LANGFUSE_PUBLIC_KEY",
        "LANGFUSE_SECRET_KEY",
        "LANGFUSE_BASE_URL",
        "LANGFUSE_TRACING_ENABLED",
    ):
        monkeypatch.delenv(chave, raising=False)


def test_langfuse_habilitado_variaveis(monkeypatch):
    _limpar_env_langfuse(monkeypatch)
    assert lf_obs.langfuse_habilitado() is False

    monkeypatch.setenv("LANGFUSE_PUBLIC_KEY", "  ")
    monkeypatch.setenv("LANGFUSE_SECRET_KEY", "sk-lf-local")
    assert lf_obs.langfuse_habilitado() is False

    monkeypatch.setenv("LANGFUSE_PUBLIC_KEY", "pk-lf-local")
    assert lf_obs.langfuse_habilitado() is True

    monkeypatch.setenv("LANGFUSE_TRACING_ENABLED", "false")
    assert lf_obs.langfuse_habilitado() is False


def test_noop_quando_langfuse_desabilitado(monkeypatch):
    _limpar_env_langfuse(monkeypatch)

    assert lf_obs.obter_cliente_langfuse() is None
    assert lf_obs.criar_langchain_callback() is None

    with lf_obs.observar_execucao(
        nome="teste-noop",
        input_data={"x": 1},
        trace_name="teste",
        session_id="sess-1",
        tags=["tag1"],
    ) as obs:
        assert obs is None
        lf_obs.atualizar_observacao(obs, output={"ok": True})
        lf_obs.registrar_score_trace(obs, nome="requisicao_emitida", valor=1.0)

    lf_obs.finalizar_langfuse()


def test_hierarquia_spans_langfuse_e_callback(monkeypatch):
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))

    client = Langfuse(
        public_key="pk-lf-unit-test",
        secret_key="sk-lf-unit-test",
        base_url="http://localhost:3000",
        tracer_provider=provider,
        span_exporter=exporter,
        tracing_enabled=True,
    )

    monkeypatch.setenv("LANGFUSE_PUBLIC_KEY", "pk-lf-unit-test")
    monkeypatch.setenv("LANGFUSE_SECRET_KEY", "sk-lf-unit-test")
    monkeypatch.setattr(lf_obs, "obter_cliente_langfuse", lambda: client)

    async def _run():
        with lf_obs.observar_execucao(
            nome="requisicao-compra-b2b",
            as_type="span",
            input_data={"mensagem": "2 laptops"},
            trace_name="requisicao-compra-b2b",
            session_id="sess-abc",
            tags=["me-genius"],
            metadata={"canal": "chat"},
        ) as root_obs:
            assert root_obs is not None
            with lf_obs.observar_execucao(
                nome="executar-agente",
                as_type="agent",
            ) as agent_obs:
                handler = CallbackHandler(public_key="pk-lf-unit-test")
                chain = RunnableLambda(lambda x: {"ok": x["q"]})
                await chain.ainvoke({"q": "laptop"}, config={"callbacks": [handler]})
                lf_obs.atualizar_observacao(agent_obs, output={"itens": 1})
            lf_obs.atualizar_observacao(root_obs, output={"sucesso": True})

    try:
        asyncio.run(_run())
        client.flush()
    finally:
        client.shutdown()
        LangfuseResourceManager._instances.pop("pk-lf-unit-test", None)

    spans = exporter.get_finished_spans()
    nomes = {s.name for s in spans}
    assert {"requisicao-compra-b2b", "executar-agente", "RunnableLambda"}.issubset(nomes)

    trace_ids = {s.context.trace_id for s in spans}
    assert len(trace_ids) == 1

    root_span = next(s for s in spans if s.name == "requisicao-compra-b2b")
    assert root_span.attributes.get("session.id") == "sess-abc"
    assert root_span.attributes.get("langfuse.trace.name") == "requisicao-compra-b2b"


def test_executar_agente_injeta_callback_quando_habilitado(monkeypatch):
    decisao_esperada = DecisaoAgente(
        mensagem="Requisição emitida com sucesso.",
        itens=[
            ItemEscolhido(
                produto_id=10,
                nome_produto="Laptop Pro",
                preco_unitario=1500.0,
                quantidade=1,
                categoria="laptops",
                frete="Envio em 3 dias úteis",
            )
        ],
    )

    fake_adapter = AsyncMock()
    fake_adapter.__aenter__.return_value = fake_adapter
    fake_adapter.__aexit__.return_value = False
    fake_tool = SimpleNamespace(name="buscar_produtos")
    fake_adapter.list_tools.return_value = [fake_tool]

    fake_agent = MagicMock()
    fake_agent.ainvoke = AsyncMock(
        return_value={"messages": [], "structured_response": decisao_esperada}
    )

    fake_callback = object()
    monkeypatch.setattr(runner, "_obter_llm", lambda: MagicMock())
    monkeypatch.setattr(runner, "MCPAdapter", lambda url: fake_adapter)
    monkeypatch.setattr(runner, "create_agent", lambda **kwargs: fake_agent)
    monkeypatch.setattr(runner, "criar_langchain_callback", lambda: fake_callback)

    decisao = asyncio.run(
        runner.executar_agente(
            "Compre 1 laptop",
            historico=[],
            session_id="sess-test-1",
        )
    )

    assert decisao == decisao_esperada
    fake_agent.ainvoke.assert_awaited_once()
    _, kwargs = fake_agent.ainvoke.call_args
    assert kwargs["config"] == {"callbacks": [fake_callback]}


def test_processar_pedido_chat_registra_score_sem_itens(monkeypatch):
    decisao = DecisaoAgente(mensagem="Atuo apenas em compras B2B.", itens=[])
    scores_registrados = []

    monkeypatch.setattr(
        requisicoes_api,
        "executar_agente",
        AsyncMock(return_value=decisao),
    )
    monkeypatch.setattr(
        requisicoes_api,
        "registrar_score_trace",
        lambda obs, **kw: scores_registrados.append(kw),
    )

    db_mock = MagicMock()
    resp = asyncio.run(
        requisicoes_api.processar_pedido_chat(
            PedidoChatInput(mensagem="Quanto é 2+2?", historico=[], session_id="sess-2"),
            db=db_mock,
        )
    )

    assert resp.sucesso is False
    assert resp.requisicao is None
    assert len(scores_registrados) == 1
    assert scores_registrados[0]["nome"] == "requisicao_emitida"
    assert scores_registrados[0]["valor"] == 0.0
    db_mock.add.assert_not_called()


def test_processar_pedido_chat_persiste_e_registra_score_aprovado(monkeypatch):
    decisao = DecisaoAgente(
        mensagem="Requisição emitida.",
        itens=[
            ItemEscolhido(
                produto_id=1,
                nome_produto="Laptop",
                preco_unitario=1000.0,
                quantidade=2,
            )
        ],
    )
    scores_registrados = []
    req_fake = SimpleNamespace(
        id=42,
        valor_total=2000.0,
        status="CRIADA",
        criado_em="2026-11-19T16:45:00",
        itens=[],
    )

    monkeypatch.setattr(
        requisicoes_api,
        "executar_agente",
        AsyncMock(return_value=decisao),
    )
    monkeypatch.setattr(
        requisicoes_api,
        "_persistir_requisicao",
        lambda db, itens, total: req_fake,
    )
    monkeypatch.setattr(
        requisicoes_api,
        "registrar_score_trace",
        lambda obs, **kw: scores_registrados.append(kw),
    )

    resp = asyncio.run(
        requisicoes_api.processar_pedido_chat(
            PedidoChatInput(mensagem="Compre 2 laptops", historico=[], session_id="sess-3"),
            db=MagicMock(),
        )
    )

    assert resp.sucesso is True
    assert resp.requisicao.id == 42
    assert len(scores_registrados) == 1
    assert scores_registrados[0]["nome"] == "requisicao_emitida"
    assert scores_registrados[0]["valor"] == 1.0


def test_processar_pedido_chat_registra_score_em_erro(monkeypatch):
    scores_registrados = []
    monkeypatch.setattr(
        requisicoes_api,
        "executar_agente",
        AsyncMock(side_effect=RuntimeError("Falha MCP")),
    )
    monkeypatch.setattr(
        requisicoes_api,
        "registrar_score_trace",
        lambda obs, **kw: scores_registrados.append(kw),
    )

    db_mock = MagicMock()
    resp = asyncio.run(
        requisicoes_api.processar_pedido_chat(
            PedidoChatInput(mensagem="Compre 1 laptop", historico=[]),
            db=db_mock,
        )
    )

    assert resp.sucesso is False
    assert resp.requisicao is None
    db_mock.rollback.assert_called_once()
    assert len(scores_registrados) == 1
    assert scores_registrados[0]["nome"] == "erro_execucao"
    assert scores_registrados[0]["valor"] == 1.0
