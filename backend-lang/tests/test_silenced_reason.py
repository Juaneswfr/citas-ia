"""El worker de «sin respuesta» no alerta cuando el agente calla a propósito."""
from datetime import time

import pytest

from services import agent_guard, billing_service


class _R:
    def __init__(self, row): self.row = row
    def mappings(self): return self
    def fetchone(self): return self.row


class DB:
    def __init__(self, cfg=None, cust=None, ws=None, hours=None):
        self.rows = {"agent_config": cfg, "FROM customers": cust, "FROM workspaces": ws, "agent_hours": hours}

    async def execute(self, stmt, params=None):
        q = str(stmt)
        return _R(next((v for k, v in self.rows.items() if k in q), None))


OPEN_WS = {"timezone": "America/Bogota", "is_active": True}


@pytest.fixture(autouse=True)
def serving(monkeypatch):
    async def ents(db, w):
        class E: serving = True
        return E()
    monkeypatch.setattr(billing_service, "safe_entitlements", ents)


@pytest.mark.asyncio
async def test_global_pause():
    assert await agent_guard.silenced_reason(DB(cfg={"agent_enabled": False}), "w", "c") == "pausa_global"


@pytest.mark.asyncio
async def test_customer_pause_and_suspended_business():
    assert await agent_guard.silenced_reason(DB(cfg={"agent_enabled": True}, cust={"agent_enabled": False}), "w", "c") == "pausa_cliente"
    db = DB(cfg={"agent_enabled": True}, cust={"agent_enabled": True}, ws={"timezone": "America/Bogota", "is_active": False})
    assert await agent_guard.silenced_reason(db, "w", "c") == "negocio_suspendido"


@pytest.mark.asyncio
async def test_plan_not_serving(monkeypatch):
    async def ents(db, w):
        class E: serving = False
        return E()
    monkeypatch.setattr(billing_service, "safe_entitlements", ents)
    db = DB(cfg={"agent_enabled": True}, cust={"agent_enabled": True}, ws=OPEN_WS)
    assert await agent_guard.silenced_reason(db, "w", "c") == "plan"


@pytest.mark.asyncio
async def test_outside_agent_hours_and_normal_case():
    closed = {"is_active": False, "open_time": time(9), "close_time": time(18)}
    db = DB(cfg={"agent_enabled": True}, cust={"agent_enabled": True}, ws=OPEN_WS, hours=closed)
    assert await agent_guard.silenced_reason(db, "w", "c") == "fuera_de_horario"
    always = {"is_active": True, "open_time": time(0, 0), "close_time": time(23, 59, 59)}
    db = DB(cfg={"agent_enabled": True}, cust={"agent_enabled": True}, ws=OPEN_WS, hours=always)
    assert await agent_guard.silenced_reason(db, "w", "c") is None
    assert await agent_guard.silenced_reason(DB(ws=OPEN_WS), "w", None) is None  # sin configuración: responde
