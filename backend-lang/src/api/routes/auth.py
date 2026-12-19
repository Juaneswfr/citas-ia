"""
Router /auth — Autenticación y sesión sin Supabase.

Usa bcrypt + JWT propio + SQLAlchemy async (Postgres directo).
Seguridad (Principio XI):
- POST /login y /refresh no requieren JWT (son de entrada).
- Errores de auth no exponen detalles internos.
"""
import logging
import urllib.parse
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request, status

from core.database import get_db
from core.oauth_state import sign_state, verify_state
from core.security import create_access_token, decode_token, get_current_user, require_workspace_access
from core.throttle import client_ip, limit_or_429, too_many
from services import subscription_service
from schemas.auth import (
    ForgotPasswordRequest, GoogleTicketRequest, GoogleTicketResponse, LoginRequest, OAuthLinkRequest, ProfileUpdate,
    RefreshRequest, RegisterRequest, ResetPasswordRequest, TokenResponse,
)

from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import text
import bcrypt as _bcrypt


class _BcryptCtx:
    @staticmethod
    def hash(password: str) -> str:
        return _bcrypt.hashpw(password.encode(), _bcrypt.gensalt()).decode()

    @staticmethod
    def verify(password: str, hashed: str) -> bool:
        return _bcrypt.checkpw(password.encode(), hashed.encode())


bcrypt_ctx = _BcryptCtx()

log = logging.getLogger(__name__)
router = APIRouter(prefix="/auth", tags=["auth"])


@router.post(
    "/register",
    response_model=TokenResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Registrar nuevo dueño de negocio",
)
async def register(body: RegisterRequest, db: AsyncSession = Depends(get_db)):
    """
    Onboarding en un paso: crea usuario + workspace + membership atómicamente.
    """
    password_hash = bcrypt_ctx.hash(body.password)

    # La consulta de email va DENTRO de la transacción: en SQLAlchemy 2.0 cualquier consulta
    # abre una transacción sola, y un `db.begin()` posterior falla con «A transaction is already begun».
    async with db.begin():
        # 0. Verificar email disponible
        existing = (await db.execute(
            text("SELECT id FROM users WHERE email = :email"),
            {"email": body.email},
        )).mappings().fetchone()
        if existing:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="No se pudo crear la cuenta. El email puede estar en uso.",
            )

        # 1. Crear usuario
        user_id = (await db.execute(
            text("""
            INSERT INTO users (email, password_hash, name, role, is_active)
            VALUES (:email, :password_hash, :name, 'workspace_owner', TRUE)
            RETURNING id
            """),
            {"email": body.email, "password_hash": password_hash, "name": body.email.split("@")[0]},
        )).scalar_one_or_none()

        # 2. Crear workspace
        workspace_id = (await db.execute(
            text("""
            INSERT INTO workspaces (name, slug, timezone, country, is_active)
            VALUES (:name, :slug, :timezone, 'CO', TRUE)
            RETURNING id
            """),
            {"name": body.workspace_name, "slug": body.workspace_slug, "timezone": body.timezone},
        )).scalar_one_or_none()

        # 3. Vincular usuario al workspace
        await db.execute(
            text("""
            INSERT INTO workspace_members (workspace_id, user_id, member_role, status)
            VALUES (:workspace_id, :user_id, 'workspace_owner', 'active')
            """),
            {"workspace_id": workspace_id, "user_id": user_id},
        )

        # 4. Prueba de 7 días sin tarjeta (en un SAVEPOINT: si falla, el registro sigue)
        await subscription_service.create_trial(db, workspace_id)

    token = create_access_token({
        "sub": user_id,
        "email": body.email,
        "role": "workspace_owner",
        "workspace_id": workspace_id,
    })

    log.info("[auth] register | user=%s | workspace=%s", user_id, workspace_id)
    return TokenResponse(access_token=token, expires_in=3600, workspace_id=workspace_id)


@router.post(
    "/login",
    response_model=TokenResponse,
    summary="Iniciar sesión con email y contraseña",
)
async def login(body: LoginRequest, db: AsyncSession = Depends(get_db)):
    row = (await db.execute(
        text("""
        SELECT u.id, u.email, u.password_hash, u.role, u.is_active,
               wm.workspace_id, w.is_active AS workspace_active
        FROM users u
        LEFT JOIN workspace_members wm
            ON wm.user_id = u.id AND wm.status = 'active'
        LEFT JOIN workspaces w ON w.id = wm.workspace_id
        WHERE u.email = :email
        LIMIT 1
        """),
        {"email": body.email},
    )).mappings().fetchone()

    # No exponer si el email existe o no (Principio XI)
    invalid = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED, detail="Credenciales inválidas."
    )

    if not row or not row["password_hash"]:
        raise invalid
    if not bcrypt_ctx.verify(body.password, row["password_hash"]):
        raise invalid
    if not row["is_active"]:
        raise invalid
    # Negocio suspendido desde el panel de plataforma: solo el super_admin sigue entrando.
    if row["workspace_active"] is False and row["role"] != "super_admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Este negocio está suspendido. Escríbenos para reactivarlo.",
        )

    workspace_id = str(row["workspace_id"]) if row["workspace_id"] else ""
    token = create_access_token({
        "sub": str(row["id"]),
        "email": row["email"],
        "role": row["role"] or "viewer",
        "workspace_id": workspace_id,
    })

    log.info("[auth] login | user_id=%s", row["id"])
    return TokenResponse(access_token=token, expires_in=3600, workspace_id=workspace_id)


@router.post(
    "/refresh",
    response_model=TokenResponse,
    summary="Renovar token — pasa el JWT actual en el body",
)
async def refresh(body: RefreshRequest):
    """Valida el JWT existente y emite uno nuevo con la misma identidad."""
    try:
        payload = decode_token(body.refresh_token)
    except HTTPException:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="Token de refresco inválido."
        )
    token = create_access_token({
        "sub": payload.get("sub"),
        "email": payload.get("email"),
        "role": payload.get("role"),
        "workspace_id": payload.get("workspace_id"),
    })
    return TokenResponse(
        access_token=token,
        expires_in=3600,
        workspace_id=payload.get("workspace_id", ""),
    )


@router.get("/me", summary="Datos del usuario autenticado actual")
async def me(current_user: dict = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    name = (await db.execute(
        text("SELECT name FROM users WHERE id = :id"), {"id": current_user.get("sub")},
    )).scalar_one_or_none()
    return {
        "user_id": current_user.get("sub"),
        "email": current_user.get("email"),
        "name": name,
        "role": current_user.get("role"),
        "workspace_id": current_user.get("workspace_id"),
    }


@router.patch("/me", summary="Cambiar el nombre de mi cuenta")
async def update_me(
    body: ProfileUpdate,
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    # Solo el nombre, y solo el de quien tiene la sesión: nada llega desde la URL.
    row = (await db.execute(
        text("UPDATE users SET name = :name WHERE id = :id RETURNING name"),
        {"name": body.name, "id": current_user.get("sub")},
    )).mappings().fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="Usuario no encontrado.")
    await db.commit()
    return {"name": row["name"]}


GOOGLE_SCOPES = "openid email profile https://www.googleapis.com/auth/calendar.events https://www.googleapis.com/auth/calendar.events.freebusy"
TICKET_TTL_SECONDS = 120  # el ticket solo tiene que sobrevivir a la redirección del navegador


def _google_auth_url(settings, state: str, intent: str = "signup") -> str:
    params = {
        "client_id": settings.google_client_id,
        "redirect_uri": settings.google_redirect_uri,
        "response_type": "code",
        "scope": GOOGLE_SCOPES,
        "access_type": "offline",
        "state": state,
    }
    if intent == "login":
        # Quien ya tiene cuenta no vuelve a ver los permisos: Google solo los pide si faltan alcances.
        params["include_granted_scopes"] = "true"
        params["prompt"] = "select_account"
    else:
        params["prompt"] = "consent"  # garantiza el refresh_token del calendario de la cuenta nueva
    return "https://accounts.google.com/o/oauth2/auth?" + urllib.parse.urlencode(params)


@router.get(
    "/google/login/url",
    summary="URL para crear cuenta o iniciar sesión con Google (y sincronizar el calendario de una vez)",
)
async def google_login_url(intent: str = "signup"):
    """`intent=login` no crea cuentas ni repite el consentimiento; cualquier otro valor es `signup`."""
    from core.config import get_settings
    settings = get_settings()
    if not settings.google_client_id or not settings.google_redirect_uri:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Google no está configurado en este servidor.",
        )
    intent = "login" if intent == "login" else "signup"
    state = sign_state(settings.jwt_secret, {"kind": "signin", "intent": intent})
    return {"url": _google_auth_url(settings, state, intent)}


@router.post(
    "/google/ticket",
    response_model=GoogleTicketResponse,
    summary="Cambia el ticket del callback de Google por la sesión",
)
async def google_ticket(body: GoogleTicketRequest, db: AsyncSession = Depends(get_db)):
    """El callback no pone el JWT en la URL: entrega un ticket firmado de 2 minutos y el front lo cambia aquí."""
    from core.config import get_settings
    data = verify_state(get_settings().jwt_secret, body.ticket)
    invalid = HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="El acceso con Google venció. Inténtalo de nuevo.")
    if not data or data.get("kind") != "ticket" or not data.get("uid"):
        raise invalid
    row = (await db.execute(
        text("""
            SELECT u.id, u.email, u.role, u.is_active, w.is_active AS workspace_active
            FROM users u
            LEFT JOIN workspaces w ON w.id = :ws
            WHERE u.id = :uid
        """),
        {"uid": data["uid"], "ws": data.get("ws") or None},
    )).mappings().fetchone()
    # Se revisa de nuevo: la cuenta pudo bloquearse o el negocio suspenderse entre el callback y el canje.
    if not row or not row["is_active"] or (row["workspace_active"] is False and row["role"] != "super_admin"):
        raise invalid
    workspace_id = str(data.get("ws") or "")
    token = create_access_token({
        "sub": str(row["id"]), "email": row["email"], "role": row["role"] or "viewer", "workspace_id": workspace_id,
    })
    log.info("[auth] google ticket canjeado | user=%s | nuevo=%s", row["id"], bool(data.get("new")))
    return GoogleTicketResponse(access_token=token, expires_in=3600, workspace_id=workspace_id,
                                is_new=bool(data.get("new")))


LINK_TTL_SECONDS = 600   # el tiempo que tiene la persona para escribir su contraseña y vincular
RESET_TTL_SECONDS = 3600


def _pw_fingerprint(password_hash: str | None) -> str:
    """Huella de la contraseña actual: va en el token de restablecer y lo vuelve de un solo uso."""
    import hashlib
    return hashlib.sha256((password_hash or "").encode()).hexdigest()[:16]


@router.post(
    "/oauth/link",
    response_model=GoogleTicketResponse,
    summary="Vincula Google o Facebook a una cuenta de correo y contraseña ya existente",
)
async def oauth_link(body: OAuthLinkRequest, request: Request, db: AsyncSession = Depends(get_db)):
    """Exige la contraseña de la cuenta: sin ella, quien registró el correo de otra persona no se la puede quedar."""
    from core.config import get_settings
    settings = get_settings()
    limit_or_429(f"link:ip:{client_ip(request)}", 20, 600)
    invalid = HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="El enlace venció. Vuelve a intentarlo.")
    data = verify_state(settings.jwt_secret, body.ticket)
    if not data or data.get("kind") != "link" or not data.get("uid") or not data.get("sub") \
            or data.get("provider") not in PROVIDER_COLUMNS:
        raise invalid
    limit_or_429(f"link:uid:{data['uid']}", 8, 600)  # fuerza bruta contra la contraseña de esa cuenta
    col = PROVIDER_COLUMNS[data["provider"]]
    try:
        row = (await db.execute(
            text(f"""
                SELECT u.id, u.email, u.name, u.password_hash, u.role, u.is_active, u.{col} AS provider_sub,
                       wm.id AS member_id, wm.workspace_id, w.is_active AS workspace_active
                FROM users u
                LEFT JOIN workspace_members wm ON wm.user_id = u.id AND wm.status = 'active'
                LEFT JOIN workspaces w ON w.id = wm.workspace_id
                WHERE u.id = :uid
                LIMIT 1
            """),
            {"uid": data["uid"]},
        )).mappings().fetchone()
        if not row or not row["is_active"] or not row["password_hash"] \
                or (row["workspace_active"] is False and row["role"] != "super_admin"):
            raise invalid
        if not bcrypt_ctx.verify(body.password, row["password_hash"]):
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="La contraseña no es correcta.")
        if row["provider_sub"] not in (None, data["sub"]):
            raise HTTPException(status_code=status.HTTP_409_CONFLICT,
                                detail="Esta cuenta ya está vinculada a otra cuenta de ese proveedor.")

        await db.execute(
            text(f"UPDATE users SET {col} = :sub WHERE id = :uid AND {col} IS NULL"),
            {"sub": data["sub"], "uid": str(row["id"])},
        )
        cal_token, workspace_id = data.get("cal") or "", str(row["workspace_id"] or "")
        if cal_token and row["member_id"]:
            status_now = (await db.execute(
                text("SELECT sync_status FROM calendars WHERE workspace_id = :w AND member_id = :m"),
                {"w": workspace_id, "m": str(row["member_id"])},
            )).scalar_one_or_none()
            if status_now is None:
                await _upsert_member_calendar(db, workspace_id, str(row["member_id"]), row["name"] or data["email"], cal_token)
            elif status_now != "disconnected":
                await db.execute(
                    text("""
                        UPDATE calendars SET oauth_refresh_token_encrypted = :token, sync_enabled = TRUE, sync_status = 'active'
                        WHERE workspace_id = :w AND member_id = :m
                    """),
                    {"token": cal_token, "w": workspace_id, "m": str(row["member_id"])},
                )
        await db.commit()
    except HTTPException:
        await db.rollback()
        raise
    except Exception as e:
        await db.rollback()
        log.error("[auth] vincular %s falló | err=%s: %s", data["provider"], type(e).__name__, e)
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                            detail="No pudimos vincular la cuenta. Inténtalo de nuevo.")

    log.info("[auth] %s vinculado a cuenta existente | user=%s", data["provider"], row["id"])
    jwt = create_access_token({
        "sub": str(row["id"]), "email": row["email"], "role": row["role"] or "viewer", "workspace_id": workspace_id,
    })
    return GoogleTicketResponse(access_token=jwt, expires_in=3600, workspace_id=workspace_id, is_new=False)


@router.post(
    "/forgot-password",
    summary="Envía por correo el enlace para elegir una contraseña nueva",
)
async def forgot_password(body: ForgotPasswordRequest, request: Request, background: BackgroundTasks,
                          db: AsyncSession = Depends(get_db)):
    """Responde siempre lo mismo, exista o no el correo: no revela quién tiene cuenta."""
    from core.config import get_settings
    from services.email_service import EmailService
    settings = get_settings()
    email = body.email.strip().lower()
    limit_or_429(f"forgot:ip:{client_ip(request)}", 10, 900)
    reply = {"ok": True}
    if too_many(f"forgot:email:{email}", 3, 900):
        return reply  # no se manda otro correo, y tampoco se avisa
    row = (await db.execute(
        text("SELECT id, email, name, password_hash, is_active FROM users WHERE lower(email) = :email LIMIT 1"),
        {"email": email},
    )).mappings().fetchone()
    if row and row["is_active"]:
        token = sign_state(settings.jwt_secret, {
            "kind": "reset", "uid": str(row["id"]), "fp": _pw_fingerprint(row["password_hash"]),
        }, ttl=RESET_TTL_SECONDS)
        url = f"{settings.frontend_url}/login#reset_token={token}"
        background.add_task(EmailService.send_password_reset, row["email"], row["name"] or "", url, RESET_TTL_SECONDS // 60)
        log.info("[auth] enlace de restablecer enviado | user=%s", row["id"])
    return reply


@router.post(
    "/reset-password",
    summary="Cambia la contraseña con el enlace que llegó por correo",
)
async def reset_password(body: ResetPasswordRequest, request: Request, db: AsyncSession = Depends(get_db)):
    from core.config import get_settings
    settings = get_settings()
    limit_or_429(f"reset:ip:{client_ip(request)}", 20, 900)
    invalid = HTTPException(status_code=status.HTTP_400_BAD_REQUEST,
                            detail="El enlace venció o ya se usó. Pide uno nuevo.")
    data = verify_state(settings.jwt_secret, body.token)
    if not data or data.get("kind") != "reset" or not data.get("uid"):
        raise invalid
    row = (await db.execute(
        text("SELECT id, password_hash, is_active FROM users WHERE id = :uid"),
        {"uid": data["uid"]},
    )).mappings().fetchone()
    # La huella cambia al guardar la contraseña nueva: el mismo enlace no sirve dos veces.
    if not row or not row["is_active"] or data.get("fp") != _pw_fingerprint(row["password_hash"]):
        raise invalid
    await db.execute(
        text("UPDATE users SET password_hash = :h WHERE id = :uid"),
        {"h": bcrypt_ctx.hash(body.password), "uid": str(row["id"])},
    )
    await db.commit()
    log.info("[auth] contraseña restablecida | user=%s", row["id"])
    return {"ok": True}


RETURN_TO = ("onboarding", "settings", "equipo")
MANAGER_ROLES = ("super_admin", "workspace_owner", "manager")


@router.get(
    "/google/calendar/url",
    summary="Genera la URL de autorización OAuth de Google Calendar",
)
async def google_calendar_authorize_url(
    workspace_id: str,
    return_to: str = "onboarding",
    member_id: str = "",
    current_user: dict = Depends(require_workspace_access("staff")),
    db: AsyncSession = Depends(get_db),
):
    """Un calendario por persona: sin `member_id` se conecta el de quien está logueado.

    Cada quien conecta el suyo; conectar el de otra persona exige ser dueño o administrador.
    """
    from core.config import get_settings
    settings = get_settings()

    if not settings.google_client_id or not settings.google_redirect_uri:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Google Calendar no está configurado en este servidor.",
        )

    own_member = (await db.execute(
        text("SELECT id FROM workspace_members WHERE workspace_id = :w AND user_id = :u"),
        {"w": workspace_id, "u": current_user.get("sub")},
    )).scalar_one_or_none()
    target = member_id.strip() or own_member
    if not target:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                            detail="Elige a quién pertenece el calendario.")
    if target != own_member and current_user.get("role") not in MANAGER_ROLES:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN,
                            detail="Solo el dueño o un administrador puede conectar el calendario de otra persona.")
    in_workspace = (await db.execute(
        text("SELECT 1 FROM workspace_members WHERE id = :m AND workspace_id = :w"),
        {"m": target, "w": workspace_id},
    )).scalar_one_or_none()
    if not in_workspace:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Esa persona no está en este negocio.")

    state = sign_state(settings.jwt_secret, {
        "workspace_id": workspace_id,
        "member_id": str(target),
        "return_to": return_to if return_to in RETURN_TO else "onboarding",
    })
    params = {
        "client_id": settings.google_client_id,
        "redirect_uri": settings.google_redirect_uri,
        "response_type": "code",
        "scope": "https://www.googleapis.com/auth/calendar.events https://www.googleapis.com/auth/calendar.events.freebusy",
        "access_type": "offline",
        "prompt": "consent",
        "state": state,
    }
    url = "https://accounts.google.com/o/oauth2/auth?" + urllib.parse.urlencode(params)
    return {"url": url}


@router.get(
    "/google/callback",
    summary="Callback OAuth de Google Calendar",
)
async def google_oauth_callback(
    code: str = "",
    state: str = "",
    error: str = "",
    db: AsyncSession = Depends(get_db),
):
    from fastapi.responses import RedirectResponse
    from integrations.google_calendar import exchange_oauth_code
    from core.config import get_settings
    settings = get_settings()
    frontend = settings.frontend_url

    # El state viene firmado por /google/calendar/url: nadie puede fabricar uno para otro negocio.
    parsed = verify_state(settings.jwt_secret, state)
    cancelled = bool(error) or not code  # la persona canceló o rechazó los permisos en Google
    if parsed and parsed.get("kind") == "signin":
        if cancelled:
            return RedirectResponse(url=f"{frontend}/login?auth_error=denied", status_code=302)
        return await _google_signin(code, db, settings, "login" if parsed.get("intent") == "login" else "signup")
    return_to = parsed.get("return_to", "onboarding") if parsed else "onboarding"

    def error_redirect():
        if return_to in ("settings", "equipo"):
            return RedirectResponse(url=f"{frontend}/{'equipo' if return_to == 'equipo' else 'settings'}?calendar_error=1", status_code=302)
        return RedirectResponse(url=f"{frontend}/onboarding?step=2&calendar_error=1", status_code=302)

    workspace_id = (parsed or {}).get("workspace_id", "")
    member_id = (parsed or {}).get("member_id", "")
    if cancelled or not workspace_id or not member_id:
        log.warning("[auth] callback de Google con state inválido, vencido o sin persona")
        return error_redirect()

    result = await exchange_oauth_code(code)
    if not result:
        return error_redirect()

    try:
        member_name = (await db.execute(
            text(
                "SELECT u.name FROM workspace_members wm JOIN users u ON u.id = wm.user_id "
                "WHERE wm.id = :member_id AND wm.workspace_id = :workspace_id"
            ),
            {"member_id": member_id, "workspace_id": workspace_id},
        )).scalar_one_or_none() or "Google Calendar"
        await _upsert_member_calendar(db, workspace_id, member_id, member_name, result["encrypted_refresh_token"])
        await db.commit()
        log.info("[auth] Google Calendar conectado | workspace=%s | member=%s", workspace_id, member_id)
    except Exception as e:
        log.error("[auth] Error guardando calendario | workspace=%s | err=%s", workspace_id, e)
        return error_redirect()

    if return_to in ("settings", "equipo"):
        return RedirectResponse(url=f"{frontend}/{'equipo' if return_to == 'equipo' else 'settings'}?calendar_connected=1", status_code=302)
    return RedirectResponse(url=f"{frontend}/onboarding?step=2&calendar_connected=1", status_code=302)


async def _upsert_member_calendar(db: AsyncSession, workspace_id: str, member_id: str, name: str, token: str) -> None:
    """Una conexión por persona: si ya tenía (o la había desconectado) se renueva la misma fila."""
    await db.execute(
        text("""
        INSERT INTO calendars
            (workspace_id, name, google_calendar_id, member_id,
             oauth_refresh_token_encrypted, sync_enabled, sync_status)
        VALUES (:workspace_id, :name, 'primary', :member_id, :token, TRUE, 'active')
        ON CONFLICT (workspace_id, member_id) WHERE member_id IS NOT NULL
            DO UPDATE SET oauth_refresh_token_encrypted = EXCLUDED.oauth_refresh_token_encrypted,
                          name = EXCLUDED.name, sync_enabled = TRUE, sync_status = 'active'
        """),
        {"workspace_id": workspace_id, "name": name, "member_id": member_id, "token": token},
    )


def _slugify(value: str) -> str:
    import re
    import unicodedata
    plain = unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", "-", plain).strip("-") or "negocio"


async def _google_signin(code: str, db: AsyncSession, settings, intent: str = "signup"):
    """Crear cuenta o iniciar sesión con Google; si la cuenta es nueva, el calendario queda sincronizado.

    Un solo consentimiento da identidad y calendario. `intent="login"` solo entra a cuentas que ya
    existen (si no hay, `no_account`); `intent="signup"` solo crea (si ya hay, `account_exists`).
    """
    from fastapi.responses import RedirectResponse
    from integrations.google_calendar import exchange_oauth_code_with_identity

    result = await exchange_oauth_code_with_identity(code, require_refresh=(intent != "login"))
    if not result:
        return RedirectResponse(url=f"{settings.frontend_url}/login?auth_error=oauth", status_code=302)
    identity = result["identity"]
    if not identity["email"] or not identity["email_verified"]:
        return RedirectResponse(url=f"{settings.frontend_url}/login?auth_error=unverified", status_code=302)
    return await _oauth_signin(
        db, settings, "google", identity, calendar_token=result["encrypted_refresh_token"],
        allow_create=(intent != "login"), reject_existing=(intent == "signup"),
    )


# Columna de `users` que guarda el id del proveedor. Va a la lista blanca porque se interpola en el SQL.
PROVIDER_COLUMNS = {"google": "google_sub", "facebook": "facebook_sub"}


async def _oauth_signin(db: AsyncSession, settings, provider: str, identity: dict, calendar_token: str | None = None,
                        allow_create: bool = True, reject_existing: bool = False):
    """Crea la cuenta o abre sesión con una identidad ya validada (`sub`, `email`, `name`) de Google o Facebook.

    Una cuenta que ya existe con contraseña (o con otro proveedor) NO se enlaza sola: sin verificación
    de correo, alguien pudo registrar el correo de otra persona con una contraseña propia, y enlazarla
    dejaría a la víctima dentro de la cuenta del atacante. Con `calendar_token` (solo Google) la cuenta
    nueva queda con su calendario sincronizado; Facebook no da calendario y se conecta en el onboarding.

    `allow_create=False` (iniciar sesión): un correo sin cuenta responde `no_account` y no escribe nada.
    `reject_existing=True` (crear cuenta): un correo que ya tiene cuenta con este proveedor, o con
    correo y contraseña, responde `account_exists` en vez de entrar o vincular.
    """
    import secrets
    from fastapi.responses import RedirectResponse

    col = PROVIDER_COLUMNS[provider]
    frontend = settings.frontend_url
    token = calendar_token

    def fail(reason: str):
        return RedirectResponse(url=f"{frontend}/login?auth_error={reason}", status_code=302)

    try:
        row = (await db.execute(
            text(f"""
                SELECT u.id, u.role, u.is_active, u.{col} AS provider_sub,
                       (u.password_hash IS NOT NULL) AS has_password,
                       wm.id AS member_id, wm.workspace_id, w.is_active AS workspace_active
                FROM users u
                LEFT JOIN workspace_members wm ON wm.user_id = u.id AND wm.status = 'active'
                LEFT JOIN workspaces w ON w.id = wm.workspace_id
                WHERE lower(u.email) = :email
                LIMIT 1
            """),
            {"email": identity["email"]},
        )).mappings().fetchone()

        if row:
            if not row["is_active"]:
                return fail("blocked")
            has_password = row.get("has_password", True)
            if reject_existing and (row["provider_sub"] == identity["sub"] or (row["provider_sub"] is None and has_password)):
                return fail("account_exists")
            if row["provider_sub"] is None and has_password:
                # Cuenta de correo y contraseña sin este proveedor: se vincula, pero solo si la persona escribe su
                # contraseña (el correo de Google está verificado, el de la cuenta existente nunca lo estuvo).
                if row["workspace_active"] is False and row["role"] != "super_admin":
                    return fail("suspended")
                link = sign_state(settings.jwt_secret, {
                    "kind": "link", "uid": str(row["id"]), "provider": provider, "sub": identity["sub"],
                    "email": identity["email"], "cal": token or "",
                }, ttl=LINK_TTL_SECONDS)
                log.info("[auth] %s requiere vincular cuenta existente | user=%s", provider, row["id"])
                return RedirectResponse(url=f"{frontend}/login#link_ticket={link}", status_code=302)
            if row["provider_sub"] != identity["sub"]:
                # Sin contraseña: la cuenta se creó con otro proveedor. Con otro `sub` del mismo proveedor, no se toca.
                return fail("exists" if has_password else "exists_other")
            if row["workspace_active"] is False and row["role"] != "super_admin":
                return fail("suspended")
            user_id, workspace_id, role, is_new = str(row["id"]), str(row["workspace_id"] or ""), row["role"], False
            if row["member_id"] and token:
                # Entrar de nuevo renueva el token del calendario si sigue conectado; no lo recrea si lo eliminó.
                await db.execute(
                    text("""
                        UPDATE calendars
                        SET oauth_refresh_token_encrypted = :token, sync_enabled = TRUE, sync_status = 'active'
                        WHERE workspace_id = :w AND member_id = :m AND sync_status <> 'disconnected'
                    """),
                    {"token": token, "w": workspace_id, "m": str(row["member_id"])},
                )
        else:
            if not allow_create:
                return fail("no_account")
            name = identity["name"] or identity["email"].split("@")[0]
            first = name.split()[0]
            user_id = str((await db.execute(
                text(f"""
                    INSERT INTO users (email, password_hash, name, role, is_active, {col})
                    VALUES (:email, NULL, :name, 'workspace_owner', TRUE, :sub)
                    RETURNING id
                """),
                {"email": identity["email"], "name": name, "sub": identity["sub"]},
            )).scalar_one())
            workspace_id = str((await db.execute(
                text("""
                    INSERT INTO workspaces (name, slug, timezone, country, is_active)
                    VALUES (:name, :slug, 'America/Bogota', 'CO', TRUE)
                    RETURNING id
                """),
                {"name": f"Negocio de {first}", "slug": f"{_slugify(first)}-{secrets.token_hex(3)}"},
            )).scalar_one())
            member_id = str((await db.execute(
                text("""
                    INSERT INTO workspace_members (workspace_id, user_id, member_role, status)
                    VALUES (:w, :u, 'workspace_owner', 'active')
                    RETURNING id
                """),
                {"w": workspace_id, "u": user_id},
            )).scalar_one())
            if token:
                await _upsert_member_calendar(db, workspace_id, member_id, name, token)
            await subscription_service.create_trial(db, workspace_id)  # prueba de 7 días; nunca rompe el alta
            role, is_new = "workspace_owner", True
        await db.commit()
    except Exception as e:
        await db.rollback()
        log.error("[auth] %s signin falló | err=%s: %s", provider, type(e).__name__, e)
        return fail("server")

    ticket = sign_state(settings.jwt_secret, {
        "kind": "ticket", "uid": user_id, "ws": workspace_id, "role": role, "new": is_new,
    }, ttl=TICKET_TTL_SECONDS)
    log.info("[auth] %s signin | user=%s | nuevo=%s", provider, user_id, is_new)
    # En el fragmento (#): no viaja al servidor ni queda en logs ni en el Referer.
    return RedirectResponse(url=f"{frontend}/login#auth_ticket={ticket}", status_code=302)


# ── Facebook Login ────────────────────────────────────────────────────────────

@router.get(
    "/facebook/login/url",
    summary="URL para crear cuenta o iniciar sesión con Facebook",
)
async def facebook_login_url():
    from core.config import get_settings
    from integrations.facebook_login import authorize_url
    settings = get_settings()
    if not settings.meta_app_id or not settings.whatsapp_app_secret or not settings.facebook_redirect_uri:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Facebook no está configurado en este servidor.",
        )
    return {"url": authorize_url(settings, sign_state(settings.jwt_secret, {"kind": "signin_fb"}))}


@router.get(
    "/facebook/callback",
    summary="Callback OAuth de Facebook Login",
)
async def facebook_oauth_callback(
    code: str = "",
    state: str = "",
    error: str = "",
    db: AsyncSession = Depends(get_db),
):
    from fastapi.responses import RedirectResponse
    from core.config import get_settings
    from integrations.facebook_login import exchange_code_for_identity
    settings = get_settings()

    def fail(reason: str):
        return RedirectResponse(url=f"{settings.frontend_url}/login?auth_error={reason}", status_code=302)

    parsed = verify_state(settings.jwt_secret, state)
    if not parsed or parsed.get("kind") != "signin_fb":
        log.warning("[auth] callback de Facebook con state inválido o vencido")
        return fail("oauth")
    if error or not code:  # la persona canceló o rechazó los permisos
        return fail("denied")

    identity = await exchange_code_for_identity(code)
    if not identity:
        return fail("oauth")
    if not identity["email"]:
        return fail("no_email")  # cuentas de Facebook sin correo: no hay con qué crear la cuenta
    return await _oauth_signin(db, settings, "facebook", identity)
