"""
Router /workspaces/{workspace_id}/conversations — Trazabilidad de WhatsApp.
Router /workspaces/{workspace_id}/customers — Clientes del negocio.

Principio V: Todo lo que ocurre en el sistema debe poder auditarse.
"""
import logging
import re
from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import FileResponse

from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import text
from core.database import get_db
from core.security import ROLE_HIERARCHY, require_workspace_access
from schemas.conversation import (
    ConversationHit, ConversationOut, CustomerCreate, CustomerOut, CustomerUpdate, MessageOut, MessageSend
)
from schemas.customer_summary import CustomerSummaryOut
from api.routes.search import like_pattern
from services import attachment_service, chat_service, customer_summary_service

log = logging.getLogger(__name__)
router = APIRouter(tags=["conversations", "customers"])

SEARCH_MIN_CHARS = 2
SEARCH_LIMIT = 30


# ── Clientes ──────────────────────────────────────────────────────────────────

@router.get(
    "/workspaces/{workspace_id}/customers",
    response_model=list[CustomerOut],
    summary="Listar clientes del workspace",
    dependencies=[Depends(require_workspace_access("staff"))],
)
async def list_customers(
    workspace_id: str,
    db: AsyncSession = Depends(get_db),
):
    rows = (await db.execute(
        text("SELECT * FROM customers WHERE workspace_id = :workspace_id"),
        {"workspace_id": workspace_id},
    )).mappings().fetchall()
    return [dict(r) for r in rows]


@router.post(
    "/workspaces/{workspace_id}/customers",
    response_model=CustomerOut,
    status_code=201,
    summary="Crear un cliente manualmente (teléfono y nombre requeridos)",
    dependencies=[Depends(require_workspace_access("staff"))],
)
async def create_customer(
    workspace_id: str,
    body: CustomerCreate,
    db: AsyncSession = Depends(get_db),
):
    existing = (await db.execute(
        text("SELECT * FROM customers WHERE workspace_id = :workspace_id AND phone = :phone"),
        {"workspace_id": workspace_id, "phone": body.phone},
    )).mappings().fetchone()
    if existing:
        # Si ya existe, actualiza el nombre y retorna
        row = (await db.execute(
            text("UPDATE customers SET name = :name, updated_at = NOW() WHERE id = :customer_id RETURNING *"),
            {"name": body.name, "customer_id": existing["id"]},
        )).mappings().fetchone()
        await db.commit()
        return dict(row)
    row = (await db.execute(
        text("INSERT INTO customers (workspace_id, phone, name) VALUES (:workspace_id, :phone, :name) RETURNING *"),
        {"workspace_id": workspace_id, "phone": body.phone, "name": body.name},
    )).mappings().fetchone()
    await db.commit()
    log.info("[customers] created | workspace=%s | phone=%s", workspace_id, body.phone)
    return dict(row)


@router.get(
    "/workspaces/{workspace_id}/customers/{customer_id}",
    response_model=CustomerOut,
    summary="Detalle de un cliente",
    dependencies=[Depends(require_workspace_access("staff"))],
)
async def get_customer(
    workspace_id: str,
    customer_id: str,
    db: AsyncSession = Depends(get_db),
):
    row = (await db.execute(
        text("SELECT * FROM customers WHERE id = :customer_id AND workspace_id = :workspace_id"),
        {"customer_id": customer_id, "workspace_id": workspace_id},
    )).mappings().fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="Cliente no encontrado.")
    return dict(row)


@router.get(
    "/workspaces/{workspace_id}/customers/{customer_id}/summary",
    response_model=CustomerSummaryOut,
    summary="Resumen del cliente: citas, estadísticas y pagos (pagos solo manager o superior)",
)
async def get_customer_summary(
    workspace_id: str,
    customer_id: str,
    user: dict = Depends(require_workspace_access("staff")),
    db: AsyncSession = Depends(get_db),
):
    can_see_finance = ROLE_HIERARCHY.get(user.get("role", "viewer"), -1) >= ROLE_HIERARCHY["manager"]
    return await customer_summary_service.get_customer_summary(db, workspace_id, customer_id, can_see_finance)


@router.patch(
    "/workspaces/{workspace_id}/customers/{customer_id}",
    response_model=CustomerOut,
    summary="Actualizar notas o datos del cliente",
    dependencies=[Depends(require_workspace_access("staff"))],
)
async def update_customer(
    workspace_id: str,
    customer_id: str,
    body: CustomerUpdate,
    db: AsyncSession = Depends(get_db),
):
    data = body.model_dump(exclude_none=True)
    if data.get("email") == "":
        data["email"] = None  # correo vacío = borrarlo (NULL)
    if not data:
        row = (await db.execute(
            text("SELECT * FROM customers WHERE id = :customer_id AND workspace_id = :workspace_id"),
            {"customer_id": customer_id, "workspace_id": workspace_id},
        )).mappings().fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Cliente no encontrado.")
        return dict(row)

    set_clause = ", ".join(f"{f} = :{f}" for f in data.keys())
    params = {"customer_id": customer_id, "workspace_id": workspace_id, **data}

    row = (await db.execute(
        text(f"UPDATE customers SET {set_clause} WHERE id = :customer_id AND workspace_id = :workspace_id RETURNING *"),
        params,
    )).mappings().fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="Cliente no encontrado.")
    await db.commit()
    return dict(row)


# ── Conversaciones ────────────────────────────────────────────────────────────

@router.get(
    "/workspaces/{workspace_id}/conversations",
    response_model=list[ConversationOut],
    summary="Listar conversaciones del workspace",
    dependencies=[Depends(require_workspace_access("staff"))],
)
async def list_conversations(
    workspace_id: str,
    status: str = None,
    db: AsyncSession = Depends(get_db),
):
    rows = (await db.execute(
        text(f"""
            SELECT c.*, {chat_service.LAST_INBOUND_SQL} AS last_inbound_at
            FROM conversations c
            WHERE c.workspace_id = :workspace_id
              AND (CAST(:status AS text) IS NULL OR c.status = :status)
            ORDER BY c.last_message_at DESC
        """),
        {"workspace_id": workspace_id, "status": status},
    )).mappings().fetchall()
    return [dict(r) for r in rows]


@router.get(
    "/workspaces/{workspace_id}/conversations/search",
    response_model=list[ConversationHit],
    summary="Buscar conversaciones por cliente (nombre, teléfono) o por texto de un mensaje",
    dependencies=[Depends(require_workspace_access("staff"))],
)
async def search_conversations(
    workspace_id: str,
    q: str = Query("", max_length=80),
    db: AsyncSession = Depends(get_db),
):
    # Va antes de /conversations/{conversation_id}: si no, «search» se tomaría por un id.
    term = q.strip()
    if len(term) < SEARCH_MIN_CHARS:
        return []
    params: dict = {"w": workspace_id, "p": like_pattern(term), "n": SEARCH_LIMIT}
    digits = re.sub(r"\D", "", term)  # «300 111» debe encontrar 573001112233
    phone_clause = ""
    if len(digits) >= 3:
        params["d"] = f"%{digits}%"
        phone_clause = " OR regexp_replace(cu.phone, '[^0-9]', '', 'g') LIKE :d"

    def customer_sql(with_whatsapp_name: bool) -> str:
        wa = " OR cu.whatsapp_name ILIKE :p ESCAPE '\\'" if with_whatsapp_name else ""
        return f"""
            SELECT c.id AS conversation_id FROM conversations c JOIN customers cu ON cu.id = c.customer_id
            WHERE c.workspace_id = :w
              AND (cu.name ILIKE :p ESCAPE '\\' OR cu.phone ILIKE :p ESCAPE '\\'{wa}{phone_clause})
            ORDER BY c.last_message_at DESC NULLS LAST LIMIT :n"""

    try:  # sin la migración 029 no existe whatsapp_name: se busca solo por nombre y teléfono
        async with db.begin_nested():
            by_customer = (await db.execute(text(customer_sql(True)), params)).mappings().fetchall()
    except Exception:
        by_customer = (await db.execute(text(customer_sql(False)), params)).mappings().fetchall()

    by_message = (await db.execute(
        text("""
            SELECT DISTINCT ON (m.conversation_id) m.conversation_id, m.id AS message_id, m.content, m.created_at
            FROM messages m
            WHERE m.workspace_id = :w AND m.content ILIKE :p ESCAPE '\\'
            ORDER BY m.conversation_id, m.created_at DESC
        """),
        {"w": workspace_id, "p": params["p"]},
    )).mappings().fetchall()

    hits: dict[str, dict] = {r["conversation_id"]: {"conversation_id": r["conversation_id"], "matched": "customer"}
                             for r in by_customer}
    for r in sorted(by_message, key=lambda r: r["created_at"], reverse=True)[:SEARCH_LIMIT]:
        hits[r["conversation_id"]] = {  # un texto que coincide es más útil que solo el cliente: lleva al mensaje
            "conversation_id": r["conversation_id"], "matched": "message", "message_id": r["message_id"],
            "snippet": _snippet(r["content"] or "", term)}
    return list(hits.values())[:SEARCH_LIMIT]


def _snippet(content: str, term: str, radius: int = 40) -> str:
    """Trozo del mensaje alrededor de la coincidencia, en una línea."""
    flat = " ".join(content.split())
    i = flat.lower().find(term.lower())
    if i < 0:
        return flat[:radius * 2]
    start, end = max(0, i - radius), min(len(flat), i + len(term) + radius)
    return ("…" if start else "") + flat[start:end] + ("…" if end < len(flat) else "")


@router.get(
    "/workspaces/{workspace_id}/conversations/{conversation_id}",
    response_model=ConversationOut,
    summary="Detalle de conversación",
    dependencies=[Depends(require_workspace_access("staff"))],
)
async def get_conversation(
    workspace_id: str,
    conversation_id: str,
    db: AsyncSession = Depends(get_db),
):
    row = (await db.execute(
        text(f"""
            SELECT c.*, {chat_service.LAST_INBOUND_SQL} AS last_inbound_at
            FROM conversations c
            WHERE c.id = :conversation_id AND c.workspace_id = :workspace_id
        """),
        {"conversation_id": conversation_id, "workspace_id": workspace_id},
    )).mappings().fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="Conversación no encontrada.")
    return dict(row)


@router.get(
    "/workspaces/{workspace_id}/conversations/{conversation_id}/messages",
    response_model=list[MessageOut],
    summary="Mensajes de una conversación",
    dependencies=[Depends(require_workspace_access("staff"))],
)
async def list_messages(
    workspace_id: str,
    conversation_id: str,
    db: AsyncSession = Depends(get_db),
):
    rows = (await db.execute(
        text("SELECT * FROM messages WHERE conversation_id = :conversation_id AND workspace_id = :workspace_id ORDER BY COALESCE(sent_at, received_at, created_at)"),
        {"conversation_id": conversation_id, "workspace_id": workspace_id},
    )).mappings().fetchall()
    return [{**r, "has_media": bool(r.get("media_key"))} for r in map(dict, rows)]


@router.get(
    "/workspaces/{workspace_id}/conversations/{conversation_id}/messages/{message_id}/media",
    summary="Archivo (foto, audio, documento) de un mensaje",
    dependencies=[Depends(require_workspace_access("staff"))],
)
async def get_message_media(
    workspace_id: str,
    conversation_id: str,
    message_id: str,
    db: AsyncSession = Depends(get_db),
):
    try:
        row = (await db.execute(
            text("""SELECT media_key, media_type FROM messages
                    WHERE id = :m AND conversation_id = :c AND workspace_id = :w"""),
            {"m": message_id, "c": conversation_id, "w": workspace_id},
        )).mappings().fetchone()
    except Exception:  # sin la migración 030 no hay columnas: ningún mensaje tiene archivo
        await db.rollback()
        row = None
    if not row or not row["media_key"]:
        raise HTTPException(status_code=404, detail="Este mensaje no tiene archivo.")
    path = attachment_service.resolve_path(row["media_key"])
    if not path.is_file():
        log.error("[chat] archivo ausente en disco | message=%s", message_id)
        raise HTTPException(status_code=404, detail="El archivo ya no está disponible.")
    return FileResponse(
        path, media_type=row["media_type"], content_disposition_type="inline",
        headers={"X-Content-Type-Options": "nosniff", "Cache-Control": "private, max-age=3600"},
    )


@router.post(
    "/workspaces/{workspace_id}/conversations/{conversation_id}/messages",
    response_model=MessageOut,
    status_code=201,
    summary="Responder al cliente desde Hilo (solo dentro de la ventana de 24 h de WhatsApp)",
    dependencies=[Depends(require_workspace_access("staff"))],
)
async def send_message(
    workspace_id: str,
    conversation_id: str,
    body: MessageSend,
    db: AsyncSession = Depends(get_db),
):
    content = body.text.strip()
    if not content:
        raise HTTPException(status_code=422, detail="El mensaje está vacío.")
    try:
        return await chat_service.send_reply(db, workspace_id, conversation_id, content)
    except chat_service.ChatError as e:
        raise HTTPException(status_code=e.status, detail=e.detail)
