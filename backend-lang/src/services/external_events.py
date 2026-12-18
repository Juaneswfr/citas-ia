"""Eventos que el negocio crea directo en Google Calendar, para dibujarlos en la agenda de Zumit.

Se leen en vivo de Google (no se copian a la BD): lo que el barbero pone o mueve en su calendario
aparece sin esperar ninguna sincronización. Son solo de lectura: no son citas, no tienen cliente ni
servicio y no entran a la contabilidad. Las citas que creó Zumit se omiten (ya salen como citas).
"""
import asyncio
import logging
import time
from datetime import date, datetime, time as dtime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from services.calendar_service import CalendarService

log = logging.getLogger(__name__)

MAX_DAYS = 62            # un mes con holgura; protege la cuota de Google
CACHE_SECONDS = 30       # el front consulta seguido: no se golpea a Google en cada petición
_cache: dict[tuple, tuple[float, list[dict]]] = {}


def _tz(name: str | None) -> ZoneInfo:
    try:
        return ZoneInfo(name or "America/Bogota")
    except Exception:
        return ZoneInfo("America/Bogota")


def _moment(raw: dict, tz: ZoneInfo, *, end: bool) -> tuple[datetime | None, bool]:
    """(instante, es_todo_el_día). Los de todo el día traen `date` y se anclan a la zona del negocio."""
    if raw.get("dateTime"):
        value = datetime.fromisoformat(raw["dateTime"].replace("Z", "+00:00"))
        return (value if value.tzinfo else value.replace(tzinfo=tz)), False
    if raw.get("date"):
        day = date.fromisoformat(raw["date"])
        return datetime.combine(day, dtime.min, tzinfo=tz), True
    return None, False


def normalize(item: dict, calendar_id: str, tz: ZoneInfo) -> dict | None:
    """Un evento de Google en la forma que usa la agenda, o None si no debe mostrarse."""
    if item.get("status") == "cancelled" or item.get("transparency") == "transparent":
        return None  # cancelado, o marcado «Disponible»: no ocupa (igual que free/busy)
    for attendee in item.get("attendees") or []:
        if attendee.get("self") and attendee.get("responseStatus") == "declined":
            return None
    start, all_day = _moment(item.get("start") or {}, tz, end=False)
    end, _ = _moment(item.get("end") or {}, tz, end=True)
    if not start or not end or end <= start:
        return None
    return {
        "id": item.get("id"),
        "calendar_id": calendar_id,
        "title": (item.get("summary") or "").strip() or "Ocupado",
        "start_at": start,
        "end_at": end,
        "all_day": all_day,
    }


async def list_external_events(
    db: AsyncSession, workspace_id: str, from_date: date, to_date: date,
) -> dict:
    """Eventos de los calendarios activos del negocio entre dos días (en la zona del negocio)."""
    if to_date < from_date:
        from_date, to_date = to_date, from_date
    if (to_date - from_date).days + 1 > MAX_DAYS:
        to_date = from_date + timedelta(days=MAX_DAYS - 1)

    tz_name = (await db.execute(
        text("SELECT timezone FROM workspaces WHERE id = :w"), {"w": workspace_id},
    )).scalar_one_or_none()
    tz = _tz(tz_name)
    start = datetime.combine(from_date, dtime.min, tzinfo=tz)
    end = datetime.combine(to_date + timedelta(days=1), dtime.min, tzinfo=tz)

    calendars = (await db.execute(
        text("SELECT * FROM calendars WHERE workspace_id = :w AND sync_status = 'active'"),
        {"w": workspace_id},
    )).mappings().fetchall()
    # Las citas de Zumit ya salen como citas: se identifican por el id de su evento de Google.
    own_ids = {r for r in (await db.execute(
        text("""SELECT google_event_id FROM appointments
                WHERE workspace_id = :w AND google_event_id IS NOT NULL
                  AND start_at >= :s AND start_at < :e"""),
        {"w": workspace_id, "s": start - timedelta(days=1), "e": end},
    )).scalars().all()}

    async def one(cal) -> tuple[str, list[dict] | None]:
        key = (str(cal["id"]), start, end)
        hit = _cache.get(key)
        if hit and time.monotonic() - hit[0] < CACHE_SECONDS:
            return str(cal["id"]), hit[1]
        try:
            items = await CalendarService(dict(cal)).list_events(start, end)
        except Exception as exc:  # un calendario caído no tumba a los demás
            log.warning("[external_events] no se pudo leer | workspace=%s | calendar=%s | err=%s",
                        workspace_id, cal["id"], exc)
            return str(cal["id"]), None
        events = [e for e in (normalize(i, str(cal["id"]), tz) for i in items) if e]
        if len(_cache) > 500:
            _cache.clear()
        _cache[key] = (time.monotonic(), events)
        return str(cal["id"]), events

    results = await asyncio.gather(*(one(c) for c in calendars))
    events, failed = [], []
    for cal_id, found in results:
        if found is None:
            failed.append(cal_id)
            continue
        events.extend(e for e in found if e["id"] not in own_ids)
    events.sort(key=lambda e: e["start_at"])
    return {"events": events, "failed_calendars": failed}
