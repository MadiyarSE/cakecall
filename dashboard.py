"""CakeCall counter screen for a live demo. Run with: python dashboard.py"""

from __future__ import annotations

import json
import math
import os
import re
import secrets
from pathlib import Path

import segno
from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from livekit.api import AccessToken, RoomAgentDispatch, RoomConfiguration, VideoGrants

import shop

app = FastAPI(title="CakeCall")
ROOT = Path(__file__).resolve().parent
(ROOT / "static" / "cakes").mkdir(parents=True, exist_ok=True)

WA_LINK = re.compile(r"^https://wa\.me/\d+\?text=.+")


def qr_svg(url: str, pixels: int = 360) -> str:
    code = segno.make(url, error="h")
    modules = code.symbol_size(scale=1, border=2)[0]
    scale = max(1, math.ceil(pixels / modules))
    return code.svg_inline(scale=scale, border=2, dark="#111111", light="#ffffff")


def _money(value) -> str:
    try:
        return f"€{float(value):.2f}"
    except (TypeError, ValueError):
        return "€0.00"


def _step_detail(name: str, result: dict) -> str:
    if name == "search_menu":
        matches = result.get("matches") or []
        return matches[0]["name"] if matches else "No close match"
    if name == "calculate_price":
        if not result.get("ok"):
            return result.get("reason") or "Could not price that cake"
        return f"{result.get('cake_name')} · {result.get('kg')} kg · {_money(result.get('total_eur'))}"
    if name == "check_availability":
        if result.get("ok"):
            return f"{result.get('date')} · {result.get('slots_left')} slots left"
        return result.get("reason") or "That date is not open"
    if name == "create_order":
        if result.get("ok"):
            return f"{result.get('order_id')} · {result.get('cake_name')} · {_money(result.get('total_eur'))}"
        return result.get("reason") or "Order was not saved"
    if name == "notify_bakery":
        if result.get("ok"):
            return f"WhatsApp card ready · {result.get('order_id')}"
        return result.get("reason") or "No bakery link yet"
    return ""


def _action_line(entry: dict) -> str:
    name = entry.get("name")
    args = entry.get("args") or {}
    result = entry.get("result") or {}
    if name == "search_menu":
        count = len(result.get("matches") or [])
        return f"Searched menu: “{args.get('description', '')}” → {count} matches"
    if name == "calculate_price":
        if result.get("ok"):
            return f"Priced {result.get('cake_name')}: {result.get('kg')} kg · {_money(result.get('total_eur'))}"
        return f"Price failed: {result.get('reason')}"
    if name == "check_availability":
        if result.get("ok"):
            return f"Date {result.get('date')} is open · {result.get('slots_left')} slots left"
        return f"Date blocked: {result.get('reason')}"
    if name == "create_order":
        if result.get("ok"):
            return f"Created {result.get('order_id')} · {result.get('cake_name')} · {_money(result.get('total_eur'))}"
        return f"Order not saved: {result.get('reason')}"
    if name == "notify_bakery":
        if result.get("ok"):
            return f"Bakery WhatsApp ready · {result.get('order_id') or args.get('order_id')}"
        return f"Bakery link failed: {result.get('reason')}"
    if name == "send_customer_confirmation":
        if result.get("ok"):
            return f"Customer WhatsApp ready · {result.get('order_id') or args.get('order_id')}"
        return f"Customer link failed: {result.get('reason')}"
    return name or "Tool"


def _steps(log: list[dict]) -> list[dict]:
    """log is newest first. Latest success wins for each step."""
    chrono = list(reversed(log))
    found: dict[str, dict] = {}
    for entry in chrono:
        result = entry.get("result") or {}
        if result.get("ok") is False and entry.get("name") != "check_availability":
            if entry.get("name") not in found:
                found[entry["name"]] = entry
            continue
        found[entry["name"]] = entry
    created = found.get("create_order")
    spec = [
        ("search_menu", "1", "🔍", "Found cake"),
        ("calculate_price", "2", "💶", "Price calculated"),
        ("check_availability", "3", "📅", "Date available"),
        ("confirmed", "4", "✅", "Customer confirmed"),
        ("create_order", "5", "🧾", "Order created"),
        ("notify_bakery", "6", "📲", "Sent to bakery"),
    ]
    steps = []
    created = found.get("create_order")
    created_result = (created or {}).get("result") or {}
    for key, number, icon, label in spec:
        if key == "confirmed":
            entry = created if created_result.get("ok") else None
            detail = "Yes — order accepted" if entry else ""
        elif key == "calculate_price":
            entry = found.get("calculate_price")
            result = (entry or {}).get("result") or {}
            if (
                entry
                and created_result.get("ok")
                and created_result.get("cake_name") == result.get("cake_name")
            ):
                detail = f"{result.get('cake_name')} · {result.get('kg')} kg · {_money(created_result.get('total_eur'))}"
            else:
                detail = _step_detail("calculate_price", result) if entry else ""
        elif key == "search_menu":
            entry = found.get("search_menu")
            priced = (found.get("calculate_price") or {}).get("result") or {}
            detail = priced.get("cake_name") or (_step_detail("search_menu", (entry or {}).get("result") or {}) if entry else "")
        else:
            entry = found.get(key)
            detail = _step_detail(key, (entry or {}).get("result") or {}) if entry else ""
        steps.append(
            {
                "id": key,
                "number": number,
                "icon": icon,
                "label": label,
                "detail": detail,
                "on": entry is not None,
            }
        )
    return steps


def _current_call_log(log: list[dict], orders: list[dict]) -> tuple[list[dict], list[dict]]:
    """While a call is live, hide progress and orders from before it started."""
    path = shop.CALL_PATH
    if not path.exists():
        return log, orders
    try:
        marker = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return log, orders
    if not marker.get("active"):
        return log, orders
    started = str(marker.get("updated") or "")
    if not started:
        return [], []
    return (
        [entry for entry in log if str(entry.get("timestamp") or "") >= started],
        [order for order in orders if str(order.get("created_at") or "") >= started],
    )


def state() -> dict:
    log, orders = _current_call_log(shop.read_log(limit=80), shop.read_orders())
    actions = []
    for entry in log[:8]:
        actions.append(
            {
                "icon": {
                    "search_menu": "🔍",
                    "calculate_price": "💶",
                    "check_availability": "📅",
                    "create_order": "🧾",
                    "notify_bakery": "📲",
                    "send_customer_confirmation": "💬",
                }.get(entry.get("name"), "•"),
                "line": _action_line(entry),
                "ok": (entry.get("result") or {}).get("ok") is not False,
                "raw": {"args": entry.get("args"), "result": entry.get("result")},
            }
        )
    return {
        "call_active": shop.call_in_progress(),
        "stats": shop.today_stats(),
        "transcript": shop.read_transcript(limit=12),
        "steps": _steps(log),
        "order": orders[0] if orders else None,
        "actions": actions,
    }


@app.get("/token")
def livekit_token() -> JSONResponse:
    url = os.getenv("LIVEKIT_URL", "")
    api_key = os.getenv("LIVEKIT_API_KEY", "")
    api_secret = os.getenv("LIVEKIT_API_SECRET", "")
    if not (url and api_key and api_secret):
        raise HTTPException(status_code=500, detail="LiveKit is not configured")
    room = "cakecall-" + secrets.token_hex(4)
    token = (
        AccessToken(api_key, api_secret)
        .with_identity("customer")
        .with_grants(VideoGrants(
            room_join=True,
            room=room,
            can_publish=True,
            can_subscribe=True,
        ))
        .with_room_config(RoomConfiguration(
            agents=[RoomAgentDispatch(agent_name="cakecall")],
        ))
        .to_jwt()
    )
    return JSONResponse({"url": url, "token": token})


@app.get("/api/state")
def api_state() -> JSONResponse:
    return JSONResponse(state())


@app.post("/api/reset")
def api_reset() -> JSONResponse:
    shop.reset_demo()
    return JSONResponse({"ok": True})


@app.get("/api/qr")
def api_qr(order_id: str, kind: str = "bakery") -> JSONResponse:
    if kind not in {"bakery", "customer"}:
        raise HTTPException(status_code=400, detail="kind must be bakery or customer")
    payload = shop.message_for(order_id, kind)
    if payload is None:
        raise HTTPException(status_code=404, detail="No such order")
    url = payload.get("url") or ""
    if not WA_LINK.match(url):
        raise HTTPException(status_code=400, detail="WhatsApp link is not a wa.me URL")
    svg = qr_svg(url, pixels=360)
    return JSONResponse({**payload, "qr": svg})


@app.get("/", response_class=HTMLResponse)
def index() -> str:
    return (ROOT / "dashboard.html").read_text(encoding="utf-8")


app.mount("/static", StaticFiles(directory=str(ROOT / "static")), name="static")


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="127.0.0.1", port=8000, log_level="info")
