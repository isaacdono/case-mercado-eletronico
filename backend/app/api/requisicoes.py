import logging
from typing import List
from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session, joinedload

from app.db.session import get_db
from app.models.requisicao import Requisicao, ItemRequisicao
from app.observability.langfuse import (
    atualizar_observacao,
    observar_execucao,
    registrar_score_trace,
)
from app.schemas.requisicao import (
    ItemEscolhido,
    PedidoChatInput,
    RequisicaoOut,
    RespostaAgente,
)
from app.agent.runner import executar_agente

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/requisicoes", tags=["Requisicoes"])


@router.get("", response_model=List[RequisicaoOut])
def listar_requisicoes(db: Session = Depends(get_db)):
    """Retorna todas as requisições salvas no PostgreSQL com seus itens."""

    # joinedload faz um único SELECT com JOIN nos itens (evita o problema de N+1 queries)
    return (
        db.query(Requisicao)
        .options(joinedload(Requisicao.itens))
        .order_by(Requisicao.criado_em.desc())
        .all()
    )


def _persistir_requisicao(
    db: Session, itens: List[ItemEscolhido], total: float
) -> Requisicao:
    """Persiste a requisição aprovada e seus itens no PostgreSQL dentro de um span Langfuse."""
    with observar_execucao(
        nome="persistir-requisicao-postgres",
        as_type="span",
        input_data={"itens_count": len(itens), "valor_total": total},
    ) as db_obs:
        # Ao passar a lista em `itens=...`, o relationship do SQLAlchemy preenche o requisicao_id sozinho
        nova_requisicao = Requisicao(
            valor_total=total,
            status="CRIADA",
            itens=[
                ItemRequisicao(
                    **it.model_dump(),  # Desempacota o Pydantic em dict para o model do SQLAlchemy
                    subtotal=it.preco_unitario * it.quantidade,
                )
                for it in itens
            ],
        )
        db.add(nova_requisicao)
        db.commit()
        db.refresh(nova_requisicao)  # Recarrega do banco o id e criado_em gerados no INSERT
        atualizar_observacao(
            db_obs,
            output={"requisicao_id": nova_requisicao.id, "status": nova_requisicao.status},
        )
        return nova_requisicao


@router.post("", response_model=RespostaAgente)
async def processar_pedido_chat(pedido: PedidoChatInput, db: Session = Depends(get_db)):  # Injeta a sessão do banco criada pelo get_db()
    """Aciona o agente autônomo e registra a requisição caso aprovada."""

    with observar_execucao(
        nome="requisicao-compra-b2b",
        as_type="span",
        input_data={
            "mensagem": pedido.mensagem,
            "historico_turns": len(pedido.historico),
        },
        trace_name="requisicao-compra-b2b",
        session_id=pedido.session_id,
        tags=["me-genius", "b2b-procurement", "api"],
    ) as root_obs:
        try:
            decisao = await executar_agente(
                pedido.mensagem,
                pedido.historico,
                session_id=pedido.session_id,
            )

            if not decisao.itens:
                logger.info("Nenhuma requisição gerada para o pedido.")
                atualizar_observacao(
                    root_obs,
                    output={"sucesso": False, "mensagem": decisao.mensagem, "itens": 0},
                )
                registrar_score_trace(
                    root_obs,
                    nome="requisicao_emitida",
                    valor=0.0,
                    comment="Sem itens aprovados",
                )
                return RespostaAgente(
                    sucesso=False,
                    mensagem=decisao.mensagem,
                    requisicao=None
                )

            total = sum(it.preco_unitario * it.quantidade for it in decisao.itens)
            nova_requisicao = _persistir_requisicao(db, decisao.itens, total)

            logger.info("Requisição #%d salva no banco com valor total %.2f", nova_requisicao.id, total)
            atualizar_observacao(
                root_obs,
                output={
                    "sucesso": True,
                    "requisicao_id": nova_requisicao.id,
                    "valor_total": total,
                    "itens": len(decisao.itens),
                },
            )
            registrar_score_trace(
                root_obs,
                nome="requisicao_emitida",
                valor=1.0,
                comment=f"REQ #{nova_requisicao.id} | US$ {total:.2f}",
            )

            return RespostaAgente(
                sucesso=True,
                mensagem=decisao.mensagem,
                requisicao=nova_requisicao
            )

        except Exception as exc:
            db.rollback()  # Desfaz qualquer operação pendente na transação em caso de erro
            logger.error("Erro ao processar requisição: %s", exc, exc_info=True)
            atualizar_observacao(
                root_obs,
                level="ERROR",
                status_message=str(exc),
                output={"sucesso": False},
            )
            registrar_score_trace(
                root_obs,
                nome="erro_execucao",
                valor=1.0,
                comment=str(exc)[:200],
            )
            return RespostaAgente(
                sucesso=False,
                mensagem="Desculpe, ocorreu uma instabilidade momentânea ao processar sua requisição. Por favor, tente novamente.",
                requisicao=None
            )
