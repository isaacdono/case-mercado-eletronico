"""Integração com Langfuse (OpenTelemetry + LangChain) para observabilidade do agente."""

from contextlib import contextmanager
import logging
import os
from typing import Any, Dict, Iterator, List, Optional

from langfuse import get_client, propagate_attributes
from langfuse.langchain import CallbackHandler

logger = logging.getLogger(__name__)

MAX_PROPAGATED_LEN = 200


def langfuse_habilitado() -> bool:
    """Retorna True quando chaves do Langfuse estão configuradas e o tracing está ativo."""
    if os.getenv("LANGFUSE_TRACING_ENABLED", "true").strip().lower() == "false":
        return False
    public_key = os.getenv("LANGFUSE_PUBLIC_KEY", "").strip()
    secret_key = os.getenv("LANGFUSE_SECRET_KEY", "").strip()
    return bool(public_key and secret_key)


def obter_cliente_langfuse():
    """Retorna o cliente singleton do Langfuse quando habilitado, ou None."""
    if not langfuse_habilitado():
        return None
    try:
        return get_client()
    except Exception as exc:
        logger.warning("Falha ao inicializar cliente Langfuse: %s", exc)
        return None


def criar_langchain_callback() -> Optional[CallbackHandler]:
    """Cria CallbackHandler do Langfuse para o LangChain, ou None se desabilitado."""
    if not langfuse_habilitado():
        return None
    try:
        return CallbackHandler()
    except Exception as exc:
        logger.warning("Falha ao criar CallbackHandler do Langfuse: %s", exc)
        return None


def _truncar_ascii(valor: Optional[str]) -> Optional[str]:
    """Garante valor US-ASCII dentro do limite aceito pelo propagate_attributes."""
    if not valor:
        return None
    ascii_val = valor.strip().encode("ascii", "ignore").decode("ascii")
    return ascii_val[:MAX_PROPAGATED_LEN] or None


@contextmanager
def observar_execucao(
    *,
    nome: str,
    as_type: str = "span",
    input_data: Any = None,
    trace_name: Optional[str] = None,
    session_id: Optional[str] = None,
    tags: Optional[List[str]] = None,
    metadata: Optional[Dict[str, Any]] = None,
) -> Iterator[Any]:
    """Abre observação Langfuse com propagação de atributos, degradando para no-op."""
    client = obter_cliente_langfuse()
    if client is None:
        yield None
        return

    with client.start_as_current_observation(
        name=nome,
        as_type=as_type,
        input=input_data,
    ) as obs:
        session_norm = _truncar_ascii(session_id)
        trace_norm = _truncar_ascii(trace_name)
        if any(v is not None for v in (trace_norm, session_norm, tags, metadata)):
            with propagate_attributes(
                trace_name=trace_norm,
                session_id=session_norm,
                tags=tags,
                metadata=metadata,
            ):
                yield obs
        else:
            yield obs


def atualizar_observacao(
    obs: Any,
    *,
    output: Any = None,
    level: Optional[str] = None,
    status_message: Optional[str] = None,
    metadata: Optional[Dict[str, Any]] = None,
) -> None:
    """Atualiza campos da observação ativa sem propagar falhas de telemetria."""
    if obs is None:
        return
    try:
        campos = {
            chave: valor
            for chave, valor in {
                "output": output,
                "level": level,
                "status_message": status_message,
                "metadata": metadata,
            }.items()
            if valor is not None
        }
        if campos:
            obs.update(**campos)
    except Exception as exc:
        logger.warning("Falha ao atualizar observação Langfuse: %s", exc)


def registrar_score_trace(
    obs: Any,
    *,
    nome: str,
    valor: float,
    data_type: str = "BOOLEAN",
    comment: Optional[str] = None,
) -> None:
    """Registra um score associado ao trace da observação informada."""
    if obs is None:
        return
    client = obter_cliente_langfuse()
    if client is None:
        return
    try:
        client.create_score(
            name=nome,
            value=valor,
            trace_id=obs.trace_id,
            data_type=data_type,
            comment=comment,
        )
    except Exception as exc:
        logger.warning("Falha ao registrar score no Langfuse: %s", exc)


def finalizar_langfuse() -> None:
    """Faz flush e shutdown do cliente Langfuse no encerramento da aplicação."""
    client = obter_cliente_langfuse()
    if client is None:
        return
    try:
        client.flush()
        client.shutdown()
    except Exception as exc:
        logger.warning("Falha ao finalizar cliente Langfuse: %s", exc)
