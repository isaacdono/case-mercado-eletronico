import asyncio
import os
import sys
from pathlib import Path
from unittest.mock import AsyncMock

from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage
from langfuse import Langfuse
from langfuse._client.resource_manager import LangfuseResourceManager
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

os.environ.setdefault("OPENROUTER_MODEL", "test-model")
os.environ.setdefault("OPENROUTER_API_KEY", "test-key")

from app.agent import runner  # noqa: E402
from app.schemas.requisicao import DecisaoAgente  # noqa: E402


class _FakeStructuredLLM(GenericFakeChatModel):
    def bind_tools(self, tools, **kwargs):
        return self


def _fake_mcp_adapter():
    adapter = AsyncMock()
    adapter.__aenter__.return_value = adapter
    adapter.__aexit__.return_value = False
    adapter.list_tools.return_value = []
    return adapter


def test_executar_agente_registra_spans_no_langfuse(monkeypatch):
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))

    client = Langfuse(
        public_key="pk-lf-test",
        secret_key="sk-lf-test",
        tracer_provider=provider,
        span_exporter=exporter,
    )

    fake_llm = _FakeStructuredLLM(
        messages=iter([
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": "DecisaoAgente",
                        "args": {"mensagem": "Olá!", "itens": []},
                        "id": "call_1",
                    }
                ],
            )
        ])
    )
    monkeypatch.setattr(runner, "llm", fake_llm)
    monkeypatch.setattr(runner, "MCPAdapter", lambda url: _fake_mcp_adapter())

    try:
        decisao = asyncio.run(runner.executar_agente("oi"))
        client.flush()
    finally:
        client.shutdown()
        LangfuseResourceManager._instances.pop("pk-lf-test", None)

    assert decisao == DecisaoAgente(mensagem="Olá!", itens=[])

    spans = exporter.get_finished_spans()
    nomes = {s.name for s in spans}
    assert "executar-agente" in nomes
    assert len(spans) > 1
    assert len({s.context.trace_id for s in spans}) == 1


def test_executar_agente_sem_chaves_langfuse(monkeypatch):
    monkeypatch.delenv("LANGFUSE_PUBLIC_KEY", raising=False)
    monkeypatch.delenv("LANGFUSE_SECRET_KEY", raising=False)

    fake_llm = _FakeStructuredLLM(
        messages=iter([
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": "DecisaoAgente",
                        "args": {"mensagem": "Sem chaves ok", "itens": []},
                        "id": "call_2",
                    }
                ],
            )
        ])
    )
    monkeypatch.setattr(runner, "llm", fake_llm)
    monkeypatch.setattr(runner, "MCPAdapter", lambda url: _fake_mcp_adapter())

    decisao = asyncio.run(runner.executar_agente("oi"))
    assert decisao == DecisaoAgente(mensagem="Sem chaves ok", itens=[])
