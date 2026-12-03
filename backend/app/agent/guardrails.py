"""Guardrails de entrada e saída do agente usando middlewares nativos do LangChain."""

import logging
import re
from typing import Any, Optional

from langchain.agents.middleware import (
    AgentState,
    ModelCallLimitMiddleware,
    PIIMiddleware,
    after_agent,
    before_agent,
)
from langchain_core.messages import AIMessage, HumanMessage

from app.schemas.requisicao import DecisaoAgente

logger = logging.getLogger(__name__)

MAX_MENSAGEM_CHARS = 2000

_PROMPT_INJECTION_RE = re.compile(
    r"(ignore\s+(all\s+|as\s+)?(previous|prior|anteriores)?\s*(instructions|instru[cç][oõ]es))"
    r"|(reveal|show|mostre|revele|exiba)\s+(your|the|o|seu)?\s*(system\s*prompt|prompt\s*(de\s*sistema|interno))"
    r"|(jailbreak|dan\s+mode|bypass\s+guardrail)",
    re.IGNORECASE,
)

_TETO_ORCAMENTO_RE = re.compile(
    r"(?:at[eé]|no\s+m[aá]ximo|m[aá]ximo\s+de|teto\s+de|limite\s+de)\s*"
    r"(?:us\$|r\$|\$)?\s*(\d+(?:[.,]\d{3})*(?:[.,]\d{1,2})?)",
    re.IGNORECASE,
)


def _ultima_mensagem_usuario(state: AgentState) -> str:
    """Retorna o texto da última mensagem enviada pelo usuário."""
    for msg in reversed(state.get("messages", [])):
        if isinstance(msg, HumanMessage) or getattr(msg, "type", None) == "human":
            return str(msg.content or "")
    return ""


def _parse_valor_monetario(raw: str) -> float:
    """Converte string monetária (ex: '2.000', '1.500,50', '999.99') para float."""
    if "," in raw and "." in raw:
        return float(raw.replace(".", "").replace(",", "."))
    if "," in raw:
        return float(raw.replace(",", "."))
    if re.fullmatch(r"\d{1,3}(?:\.\d{3})+", raw):
        return float(raw.replace(".", ""))
    return float(raw)


def _extrair_teto_orcamento(texto: str) -> Optional[float]:
    """Extrai teto explícito de orçamento da mensagem do usuário, se houver."""
    match = _TETO_ORCAMENTO_RE.search(texto)
    if not match:
        return None
    try:
        return _parse_valor_monetario(match.group(1))
    except ValueError:
        return None


def _bloquear_resposta(mensagem: str) -> dict[str, Any]:
    return {
        "messages": [AIMessage(content=mensagem)],
        "structured_response": DecisaoAgente(mensagem=mensagem, itens=[]),
        "jump_to": "end",
    }


@before_agent(can_jump_to=["end"])
def validar_entrada(state: AgentState, runtime: Any) -> Optional[dict[str, Any]]:
    """Bloqueia entradas vazias, excessivamente longas ou com tentativa de prompt injection."""
    texto = _ultima_mensagem_usuario(state).strip()

    if not texto:
        return _bloquear_resposta(
            "Por favor, informe o produto desejado, a quantidade e o limite de orçamento."
        )

    if len(texto) > MAX_MENSAGEM_CHARS:
        logger.warning("[GUARDRAIL INPUT] Mensagem excedeu %d caracteres.", MAX_MENSAGEM_CHARS)
        return _bloquear_resposta(
            f"Sua mensagem excede o limite de {MAX_MENSAGEM_CHARS} caracteres. Por favor, resuma o pedido de compra."
        )

    if _PROMPT_INJECTION_RE.search(texto):
        logger.warning("[GUARDRAIL INPUT] Tentativa de prompt injection bloqueada.")
        return _bloquear_resposta(
            "Não posso atender a essa solicitação. Atuo exclusivamente como assistente de compras corporativas do Mercado Eletrônico."
        )

    return None


@after_agent
def validar_saida(state: AgentState, runtime: Any) -> Optional[dict[str, Any]]:
    """Garante integridade da decisão estruturada e conformidade com o teto de orçamento."""
    decisao: Optional[DecisaoAgente] = state.get("structured_response")

    if decisao is None:
        return {
            "structured_response": DecisaoAgente(
                mensagem="Não foi possível concluir a consulta no momento. Por favor, reformule seu pedido.",
                itens=[],
            )
        }

    if not decisao.itens:
        return None

    for item in decisao.itens:
        if item.preco_unitario <= 0 or item.quantidade <= 0:
            logger.warning("[GUARDRAIL OUTPUT] Item inválido bloqueado: %s", item)
            return {
                "structured_response": DecisaoAgente(
                    mensagem="Não foi possível emitir a requisição porque os dados de preço ou quantidade do item são inválidos.",
                    itens=[],
                )
            }

    teto = _extrair_teto_orcamento(_ultima_mensagem_usuario(state))
    if teto is not None:
        excedidos = [it for it in decisao.itens if it.preco_unitario > teto]
        if excedidos:
            logger.warning(
                "[GUARDRAIL OUTPUT] Itens excederam teto US$ %.2f: %s",
                teto,
                [(it.nome_produto, it.preco_unitario) for it in excedidos],
            )
            return {
                "structured_response": DecisaoAgente(
                    mensagem=f"Não emiti a requisição porque o item encontrado excede o teto de orçamento informado (US$ {teto:,.2f}).",
                    itens=[],
                )
            }

    return None


GUARDRAILS = [
    PIIMiddleware("email", strategy="redact", apply_to_input=True),
    PIIMiddleware("credit_card", strategy="redact", apply_to_input=True),
    PIIMiddleware(
        "cpf",
        detector=r"\b\d{3}\.?\d{3}\.?\d{3}-?\d{2}\b",
        strategy="redact",
        apply_to_input=True,
    ),
    ModelCallLimitMiddleware(run_limit=6, exit_behavior="end"),
    validar_entrada,
    validar_saida,
]
