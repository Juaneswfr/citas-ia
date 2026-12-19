"""Mensajes entrantes de WhatsApp (Kapso): decide qué hacer según el tipo de mensaje.

- Texto → agente de citas.
- Botón de una plantilla (Confirmar / Cancelar / Agendar / No más mensajes) → acción directa o agente.
- Imagen o documento → posible comprobante de pago (receipt_service).
- Audio (nota de voz) → se descarga, se transcribe con Gemini 3.5 Transcribe (audio_transcription) y el texto entra al
  agente como si el cliente lo hubiera escrito. Si no se puede (sin clave, muy pesado, formato no
  admitido, ininteligible) el cliente recibe un aviso y el agente no corre.
- Video → «no puedo ver videos». Tipos desconocidos → «solo leo texto». Sticker, ubicación y
  contacto → se guardan en el chat para el equipo y no se responde nada. Ninguno llega al agente (no
  gasta tokens) y el aviso fijo no se repite si el último mensaje enviado ya era ese mismo.
- Mensaje que el negocio envió desde la app de WhatsApp Business (coexistencia) → se guarda en la
  conversación como respuesta de una persona; no pasa por el agente.

Las respuestas automáticas respetan los interruptores del agente (global y por cliente): si el
negocio lo pausó, el mensaje se guarda pero no se responde.
"""
import asyncio
from contextlib import asynccontextmanager
import logging
import uuid
from typing import Optional

from sqlalchemy import text

from core.config import get_settings
from core.database import AsyncSessionLocal
from services import attachment_service, audio_transcription, audio_usage, followup_service, followup_templates as ft, receipt_service
from services.agent_service import AgentService
from services.conversation_service import ConversationService
from services.whatsapp_provider import KapsoProvider, ProviderError
from services.whatsapp_service import WhatsAppService

log = logging.getLogger(__name__)

ONLY_TEXT = "Por ahora solo puedo leer mensajes de texto. ¿Me cuentas por escrito en qué te ayudo?"
NO_VIDEO = "Por ahora no puedo ver videos. ¿Me cuentas por escrito en qué te ayudo?"
ONLY_TEXT_OR_RECEIPT = ("Por ahora solo puedo leer texto y comprobantes de pago. "
                        "¿Me cuentas por escrito en qué te ayudo?")
TOO_LARGE = "El archivo es muy pesado (máximo 5 MB). ¿Puedes enviarlo como foto?"
FILE_ERROR = "No pude abrir el archivo. ¿Puedes enviarlo de nuevo?"
AUDIO_TOO_LONG = "Tu audio es muy largo para escucharlo. ¿Puedes enviarlo más corto o contármelo por escrito?"
AUDIO_UNREADABLE = "No pude entender tu audio. ¿Me cuentas por escrito en qué te ayudo?"
CONFIRMED = "¡Listo! Tu cita queda confirmada. Te esperamos."
OPTED_OUT = ("Listo, no te enviaremos más mensajes promocionales. "
             "Si quieres agendar, escríbenos cuando quieras.")

_MEDIA_TYPES = ("image", "document")
_LABELS = {"image": "[imagen]", "document": "[documento]", "audio": "[audio]", "video": "[video]",
           "sticker": "[sticker]", "location": "[ubicación]", "contacts": "[contacto]"}
_IGNORED = ("reaction", "template", "system", "unsupported")
# Se guardan en el chat para que el equipo los vea, pero no piden nada que el agente pueda atender.
_SILENT = ("sticker", "location", "contacts")


def parse_message(msg: dict) -> dict:
    """Normaliza un mensaje de Kapso/Meta a {kind, text, media_id, payload}.

    kind: 'text' | 'button' | 'media' | 'audio' | 'other' | 'ignore'. Los botones llegan como
    interactive.button_reply {id, title} (documentado por Kapso) o button {payload, text} (formato de
    Meta para respuestas rápidas de plantilla); se aceptan los dos.
    """
    mtype = msg.get("type") or ("text" if msg.get("text") else "")
    if mtype == "text":
        return {"kind": "text", "text": ((msg.get("text") or {}).get("body") or "").strip()}
    if mtype == "interactive":
        reply = (msg.get("interactive") or {}).get("button_reply") or {}
        return {"kind": "button", "payload": str(reply.get("id") or ""), "text": str(reply.get("title") or "").strip()}
    if mtype == "button":
        button = msg.get("button") or {}
        return {"kind": "button", "payload": str(button.get("payload") or ""),
                "text": str(button.get("text") or "").strip()}
    if mtype == "audio":
        # `type` lo lee también handle_kapso_sent para etiquetar un audio que el negocio mandó desde su celular.
        return {"kind": "audio", "type": "audio", "media_id": str((msg.get("audio") or {}).get("id") or "")}
    if mtype in _MEDIA_TYPES:
        media = msg.get(mtype) or {}
        return {"kind": "media", "type": mtype, "media_id": str(media.get("id") or ""),
                "text": str(media.get("caption") or "").strip()}
    if mtype in _IGNORED or not mtype:
        return {"kind": "ignore"}
    return {"kind": "other", "type": mtype}


def extract_profile_name(item: dict) -> Optional[str]:
    """Nombre del perfil de WhatsApp del cliente, si el evento lo trae.

    Meta lo manda en `contacts[].profile.name`; Kapso puede reenviarlo ahí o en `conversation.contact_name`.
    Se miran los sitios conocidos. Si no aparece en ninguno se deja una línea con los nombres de las
    llaves (nunca los valores) para ubicar dónde llega de verdad.
    """
    msg = item.get("message") or {}
    conv = item.get("conversation") or {}
    candidates: list = [conv.get("contact_name"), (msg.get("kapso") or {}).get("contact_name"),
                        (item.get("contact") or {}).get("name")]
    for contacts in (item.get("contacts"), msg.get("contacts")):
        for c in contacts if isinstance(contacts, list) else []:
            if isinstance(c, dict):
                candidates.append((c.get("profile") or {}).get("name"))
    for value in candidates:
        if isinstance(value, str) and value.strip():
            return value.strip()[:120]
    log.info("[inbound] sin nombre de perfil | item=%s | conversation=%s", sorted(item), sorted(conv))
    return None


async def _auto_reply_allowed(workspace_id: str, customer_id: Optional[str]) -> bool:
    """False si el negocio pausó el agente (para todos o para este cliente)."""
    async with AsyncSessionLocal() as db:
        row = (await db.execute(
            text("""
                SELECT COALESCE((SELECT agent_enabled FROM agent_config WHERE workspace_id = :w), TRUE) AS global_on,
                       COALESCE((SELECT agent_enabled FROM customers WHERE id = :c), TRUE) AS customer_on
            """),
            {"w": workspace_id, "c": customer_id},
        )).mappings().fetchone()
    return bool(row["global_on"] and row["customer_on"])


async def _reply(conversation: dict, body: str) -> None:
    """Responde por el canal de la conversación y guarda el mensaje. No responde si el agente está pausado."""
    if not await _auto_reply_allowed(conversation["workspace_id"], conversation.get("customer_id")):
        return
    async with AsyncSessionLocal() as db:
        channel = (await db.execute(
            text("SELECT phone_number_id, provider FROM channels WHERE id = :id"),
            {"id": conversation["channel_id"]},
        )).mappings().fetchone()
    if not channel:
        return
    sent = await WhatsAppService.send_text(
        to=conversation["customer_phone"], text=body,
        phone_number_id=channel["phone_number_id"], provider=channel["provider"],
    )
    if not sent.ok:
        log.warning("[inbound] respuesta no enviada | conv=%s | err=%s", conversation["id"], sent.error)
        return
    await ConversationService.save_message(
        conversation_id=conversation["id"], workspace_id=conversation["workspace_id"],
        channel_id=conversation["channel_id"], customer_id=conversation.get("customer_id"),
        direction="outbound", sender_type="system", content=body,
        provider_message_id=sent.message_id or None,
    )


async def _last_outbound(conversation: dict) -> Optional[str]:
    """Texto del último mensaje que salió en la conversación, o None si no hay."""
    async with AsyncSessionLocal() as db:
        return (await db.execute(
            text("""
                SELECT content FROM messages
                WHERE conversation_id = :c AND workspace_id = :w AND direction = 'outbound'
                ORDER BY created_at DESC LIMIT 1
            """),
            {"c": conversation["id"], "w": conversation["workspace_id"]},
        )).scalar_one_or_none()


async def _reply_once(conversation: dict, body: str) -> None:
    """Aviso fijo que no se repite: cinco audios seguidos no deben dar cinco avisos iguales."""
    if await _last_outbound(conversation) == body:
        return
    await _reply(conversation, body)


async def _store_media(workspace_id: str, data: Optional[bytes]) -> Optional[tuple[str, str, int]]:
    """Guarda en disco el archivo de un mensaje (foto, audio, documento) para que el equipo lo vea en el chat.

    Devuelve (storage_key, tipo, bytes) o None. Nunca lanza: si no se puede guardar, el mensaje queda con su etiqueta.
    """
    if not data:
        return None
    try:
        kind = attachment_service.detect_chat_media_type(data)
        if not kind:
            return None
        key = await attachment_service.store_file(workspace_id, data, kind, folder="chat")
        return key, kind, len(data)
    except Exception as exc:
        log.warning("[inbound] no se guardó el archivo del chat | workspace=%s | err=%s", workspace_id, type(exc).__name__)
        return None


async def _attach(saved: dict, workspace_id: str, stored: Optional[tuple[str, str, int]]) -> None:
    """Liga el archivo al mensaje; si no se pudo, borra el archivo para no dejarlo huérfano."""
    if not stored or not saved.get("id"):
        return
    if not await ConversationService.attach_media(str(saved["id"]), workspace_id, *stored):
        try:
            attachment_service.remove_file(stored[0])
        except Exception:
            pass


async def _save_inbound(conversation: dict, content: str, message_type: str = "text",
                        media: Optional[tuple[str, str, int]] = None) -> dict:
    saved = await ConversationService.save_message(
        conversation_id=conversation["id"], workspace_id=conversation["workspace_id"],
        channel_id=conversation["channel_id"], customer_id=conversation.get("customer_id"),
        direction="inbound", sender_type="customer", content=content, message_type=message_type,
    )
    await _attach(saved, conversation["workspace_id"], media)
    return saved


def _is_uuid(value: str) -> bool:
    try:
        uuid.UUID(value)
        return True
    except ValueError:
        return False


async def _handle_button(conversation: dict, payload: str, title: str) -> None:
    """Respuesta a un botón de plantilla. El payload es '<accion>' o '<accion>:<id de la cita>'."""
    action, _, ref = payload.partition(":")
    await _save_inbound(conversation, title or action or "[botón]", "button")
    workspace_id, customer_id = conversation["workspace_id"], conversation.get("customer_id")

    if action == ft.PAYLOAD_CONFIRM:
        # El id viene del cliente: se valida y la consulta exige que la cita sea suya.
        if customer_id and _is_uuid(ref) and await followup_service.confirm_appointment(workspace_id, customer_id, ref):
            await _reply(conversation, CONFIRMED)
            return
        # La cita ya no existe o ya pasó: que el agente lo aclare con el cliente.
        await AgentService.run(conversation=conversation, message="Quiero confirmar mi cita")
    elif action == ft.PAYLOAD_CANCEL:
        await AgentService.run(conversation=conversation, message="Quiero cancelar mi cita")
    elif action == ft.PAYLOAD_BOOK:
        await AgentService.run(conversation=conversation, message="Quiero agendar una cita")
    elif action == ft.PAYLOAD_OPT_OUT and customer_id:
        await followup_service.set_marketing_opt_out(workspace_id, customer_id)
        await _reply(conversation, OPTED_OUT)
    elif title:
        await AgentService.run(conversation=conversation, message=title)


async def _handle_media(conversation: dict, parsed: dict, phone_number_id: str) -> None:
    """Imagen o documento: si es un comprobante queda pendiente de revisión en Finanzas."""
    saved = await _save_inbound(conversation, parsed["text"] or _LABELS[parsed["type"]], parsed["type"])
    if not parsed["media_id"]:
        await _reply(conversation, FILE_ERROR)
        return
    result = await receipt_service.ingest(
        workspace_id=conversation["workspace_id"], customer_id=conversation.get("customer_id"),
        conversation_id=conversation["id"], message_id=saved.get("id"),
        media_id=parsed["media_id"], phone_number_id=phone_number_id,
    )
    await _attach(saved, conversation["workspace_id"],
                  await _store_media(conversation["workspace_id"], result.get("data")))
    outcome = result["outcome"]
    if outcome == "receipt":
        amount = result.get("amount_cop")
        detail = f" por {ft.format_cop(amount)}" if amount else ""
        await _reply(conversation, f"Recibí tu comprobante{detail}. El equipo lo revisa y te confirmamos. ¡Gracias!")
    elif outcome == "too_large":
        await _reply(conversation, TOO_LARGE)
    elif outcome == "error":
        await _reply(conversation, FILE_ERROR)
    elif parsed["text"]:  # no es comprobante pero trae texto: lo atiende el agente
        await AgentService.run(conversation=conversation, message=parsed["text"])
    else:
        await _reply(conversation, ONLY_TEXT_OR_RECEIPT)


async def _handle_audio(conversation: dict, parsed: dict, phone_number_id: str) -> None:
    """Nota de voz: se transcribe y el texto lo atiende el agente como un mensaje escrito.

    La descarga y la transcripción van antes del candado de la conversación (tardan segundos y no deben
    frenar a los demás mensajes); el agente sí corre dentro de él, igual que con el texto.
    """
    label = _LABELS["audio"]
    settings = get_settings()
    if not settings.google_api_key:  # transcripción no configurada: se comporta como antes
        await _save_inbound(conversation, label, "audio")
        await _reply_once(conversation, ONLY_TEXT)
        return
    if not parsed["media_id"]:
        await _save_inbound(conversation, label, "audio")
        await _reply(conversation, FILE_ERROR)
        return

    notice: Optional[str] = None
    transcript: Optional[str] = None
    stored = None
    try:
        provider = KapsoProvider(settings.kapso_api_key, settings.kapso_base_url)
        data = await provider.download_media(
            parsed["media_id"], phone_number_id, audio_transcription.MAX_AUDIO_BYTES)
    except ProviderError as e:
        notice = AUDIO_TOO_LONG if e.error == "too_large" else FILE_ERROR
        log.error("[inbound] no se pudo descargar el audio | workspace=%s | err=%s", conversation["workspace_id"], e.error)
    else:
        # Se guarda antes de transcribir: el equipo puede escucharlo aunque la transcripción falle.
        stored = await _store_media(conversation["workspace_id"], data)
        result = await audio_transcription.transcribe(data)
        if result is not None:
            # Se cobra aunque no haya voz (silencio): se registra antes de decidir qué se le responde al cliente.
            await audio_usage.record(conversation["workspace_id"], result)
            transcript = result.text
        if not transcript:
            notice = AUDIO_UNREADABLE

    if not transcript:
        await _save_inbound(conversation, label, "audio", stored)
        # El aviso de «muy largo» o «no entendí» no se repite si ya fue lo último que se le dijo.
        await (_reply if notice == FILE_ERROR else _reply_once)(conversation, notice or AUDIO_UNREADABLE)
        return

    # El chat del equipo muestra lo que dijo el cliente, marcado como voz.
    await _save_inbound(conversation, f"🎤 {transcript}", "audio", stored)
    async with _conversation_lock(str(conversation["id"])):
        await AgentService.run(conversation=conversation, message=transcript)


def _is_business_echo(msg: dict) -> bool:
    """El negocio escribió desde la app de WhatsApp Business (número en coexistencia)."""
    return (msg.get("kapso") or {}).get("origin") == "business_app"


async def handle_kapso_sent(item: dict) -> None:
    """Procesa un evento whatsapp.message.sent: guarda lo que el negocio respondió desde su celular.

    Solo interesan los mensajes con origin 'business_app'. Lo que sale por la API (agente, chat de
    Hilo, seguimientos) ya lo guardó quien lo envió.
    """
    msg = item.get("message") or {}
    if not _is_business_echo(msg):
        return
    customer_phone = msg.get("to") or (item.get("conversation") or {}).get("phone_number")
    phone_number_id = item.get("phone_number_id")
    parsed = parse_message(msg)
    if not customer_phone or not phone_number_id or parsed["kind"] == "ignore":
        return
    content = parsed.get("text") or _LABELS.get(parsed.get("type", ""), "[archivo]")
    message_type = parsed.get("type") or "text"

    conversation = await ConversationService.find_or_create(
        customer_phone=str(customer_phone).lstrip("+"), phone_number_id=phone_number_id)
    wamid = str(msg.get("id") or "")
    if wamid and await ConversationService.message_exists(conversation["workspace_id"], wamid):
        return
    stored = None
    if parsed.get("media_id") and parsed["kind"] in ("media", "audio"):  # lo que el negocio mandó desde su celular
        try:
            s = get_settings()
            data = await KapsoProvider(s.kapso_api_key, s.kapso_base_url).download_media(
                parsed["media_id"], str(phone_number_id), audio_transcription.MAX_AUDIO_BYTES)
            stored = await _store_media(conversation["workspace_id"], data)
        except Exception as exc:  # falla abierto: el mensaje se guarda igual con su etiqueta
            log.warning("[inbound] no se descargó el archivo del celular | err=%s", type(exc).__name__)
    saved = await ConversationService.save_message(
        conversation_id=conversation["id"], workspace_id=conversation["workspace_id"],
        channel_id=conversation["channel_id"], customer_id=conversation.get("customer_id"),
        direction="outbound", sender_type="human", content=content, message_type=message_type,
        provider_message_id=wamid or None, sent_via="business_app",
    )
    await _attach(saved, conversation["workspace_id"], stored)


_LOCKS: dict[str, asyncio.Lock] = {}


@asynccontextmanager
async def _conversation_lock(conversation_id: str):
    """Una sola ejecución del agente por conversación, también entre los 2 procesos de uvicorn.

    Candado en memoria (barato, mismo proceso) + candado de Postgres `pg_advisory_xact_lock`, que se suelta solo
    al cerrar la sesión. Si la BD no responde se sigue sin ese segundo candado: nunca debe tumbar la respuesta.
    """
    if len(_LOCKS) > 2000:
        for k in [k for k, v in _LOCKS.items() if not v.locked()]:
            _LOCKS.pop(k, None)
    async with _LOCKS.setdefault(conversation_id, asyncio.Lock()):
        async with AsyncSessionLocal() as lock_session:
            try:
                await lock_session.execute(
                    text("SELECT pg_advisory_xact_lock(hashtext(:k))"), {"k": f"conv:{conversation_id}"})
            except Exception as exc:
                log.warning("[conv] sin candado de BD | conv=%s | err=%s", conversation_id, type(exc).__name__)
            yield


async def handle_kapso_message(item: dict) -> None:
    """Procesa un evento whatsapp.message.received. Lanza si algo falla (el webhook libera la clave)."""
    msg = item.get("message") or {}
    if _is_business_echo(msg) or (msg.get("kapso") or {}).get("direction") == "outbound":
        # No es un mensaje del cliente: nunca debe llegar al agente.
        await handle_kapso_sent(item)
        return
    customer_phone = msg.get("from")
    phone_number_id = item.get("phone_number_id")
    parsed = parse_message(msg)
    if not customer_phone or not phone_number_id or parsed["kind"] == "ignore":
        return
    if parsed["kind"] == "text" and not parsed["text"]:
        return

    conversation = await ConversationService.find_or_create(
        customer_phone=customer_phone, phone_number_id=phone_number_id,
        whatsapp_name=extract_profile_name(item))
    conversation["customer_phone"] = customer_phone

    if parsed["kind"] == "text":
        await _save_inbound(conversation, parsed["text"])
        # Un cliente que escribe seguido no debe disparar dos ejecuciones a la vez: cada una vería
        # un historial distinto y repetiría o contradiría preguntas. Se atienden en fila.
        async with _conversation_lock(str(conversation["id"])):
            await AgentService.run(conversation=conversation, message=parsed["text"])
    elif parsed["kind"] == "button":
        await _handle_button(conversation, parsed["payload"], parsed["text"])
    elif parsed["kind"] == "media":
        await _handle_media(conversation, parsed, str(phone_number_id))
    elif parsed["kind"] == "audio":
        await _handle_audio(conversation, parsed, str(phone_number_id))
    else:
        await _save_inbound(conversation, _LABELS.get(parsed["type"], "[archivo]"), parsed["type"])
        if parsed["type"] in _SILENT:
            return
        await _reply_once(conversation, NO_VIDEO if parsed["type"] == "video" else ONLY_TEXT)
