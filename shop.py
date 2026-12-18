"""Menu, pricing, orders, and WhatsApp links for CakeCall.

Tool functions return small dicts. Every call is appended to
outputs/agent_log.jsonl.
"""

from __future__ import annotations

import json
import os
import re
import threading
from datetime import date, datetime, timedelta
from pathlib import Path
from urllib.parse import quote

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent
MENU_PATH = ROOT / "menu.json"
ORDERS_PATH = ROOT / "orders.json"
LOG_PATH = ROOT / "outputs" / "agent_log.jsonl"
TRANSCRIPT_PATH = ROOT / "outputs" / "transcript.jsonl"
CALL_PATH = ROOT / "outputs" / "call.json"

KG_PER_GUEST = 0.15
MAX_ORDERS_PER_DAY = 5
EXTRAS_EUR = {"candles": 3.0, "delivery": 9.0}
PHOTO_SURCHARGE = 0.15
WEDDING_PER_KG = 65.0
WEDDING_MIN_KG = 3.0
WEDDING_LEAD_DAYS = 5
PHOTO_LEAD_DAYS = 2

_lock = threading.Lock()
load_dotenv(ROOT / ".env")


def build_instructions(today: date | None = None) -> str:
    """Voice instructions with the real calendar day baked in."""
    today = today or datetime.now().date()
    pretty = today.strftime("%A %-d %B %Y")
    return f"""You are the friendly order manager at Tortenhaus Vienna, a cake shop for Eastern European cakes.
You are on a live voice call. Speak English only. One or two short sentences each turn.

Today is {pretty} ({today.isoformat()}). Never accept a date before today.
Never accept a date sooner than the lead_time_days the tool returns. If a tool returns ok false, say the reason and ask for a different date.

Ready cakes can be today. The kids cake, and any cake copied from a customer's photo, need 2 days. A wedding or tiered cake needs 5 days. Pass extras "photo" when they show a picture to copy, and "wedding" when they want it tiered.

If they show a photo, describe what you see in one sentence, then call search_menu with those words.

Use the tools. Never guess a cake, a price, a lead time, a free date, or an order number. Prices are demo estimates: say that once, the first time you quote.
- search_menu as soon as you know the occasion or the taste. Offer the best match in one sentence.
- calculate_price once you know the cake and how many guests. Say only the total it returns. The bento is a fixed cake for 1 or 2 people.
- check_availability before you promise a date. If the cake is in too_soon, do not book it.
- Inscription is free. Candles are 3 euros. Delivery in Vienna is 9 euros. Pickup is free. A photo design adds 15 percent.
- Ask only for what is still missing: date, guests, inscription, pickup or delivery, name, phone.
- Always offer one upsell they do not already have: candles, a free inscription, or Vienna delivery.
- Before create_order, read back the full order and wait for a clear yes: cake, size, date, total, inscription, pickup or delivery, name, and phone.
- After create_order, call notify_bakery and send_customer_confirmation.
- Tell them the order id. Do not read out any web link. Say the WhatsApp buttons are on the CakeCall dashboard.

If they go quiet, wait. If they interrupt, stop and listen.
"""


def load_menu() -> list[dict]:
    return json.loads(MENU_PATH.read_text())


def _load_orders() -> list[dict]:
    if not ORDERS_PATH.exists():
        return []
    text = ORDERS_PATH.read_text().strip()
    return json.loads(text) if text else []


def _save_orders(orders: list[dict]) -> None:
    ORDERS_PATH.write_text(json.dumps(orders, indent=2, ensure_ascii=False) + "\n")


def _log(name: str, args: dict, result: dict) -> None:
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    record = {
        "timestamp": datetime.now().astimezone().isoformat(timespec="seconds"),
        "name": name,
        "args": args,
        "result": result,
    }
    line = json.dumps(record, ensure_ascii=False)
    if len(line.encode()) > 10_000:
        record["result"] = {"ok": False, "reason": "Result was too large to log."}
        line = json.dumps(record, ensure_ascii=False)
    with LOG_PATH.open("a", encoding="utf-8") as handle:
        handle.write(line + "\n")


def _finish(name: str, args: dict, result: dict) -> dict:
    encoded = json.dumps(result, ensure_ascii=False).encode()
    if len(encoded) > 10_000:
        result = {"ok": False, "reason": "Result was too large."}
    _log(name, args, result)
    return result


def _cake(cake_id: str) -> dict | None:
    key = cake_id.strip().lower()
    for cake in load_menu():
        if cake["id"] == key:
            return cake
    return None


def _parse_date(date_iso: str) -> date | None:
    try:
        return datetime.strptime(date_iso.strip(), "%Y-%m-%d").date()
    except (TypeError, ValueError):
        return None


def _normalize_extras(extras: list[str] | str | None) -> list[str]:
    if extras is None:
        return []
    if isinstance(extras, str):
        parts = re.split(r"[,+/]| and ", extras)
    else:
        parts = []
        for item in extras:
            parts.extend(re.split(r"[,+/]| and ", str(item)))
    found: list[str] = []
    aliases = {
        "candle": "candles",
        "candles": "candles",
        "inscription": "inscription",
        "writing": "inscription",
        "text": "inscription",
        "delivery": "delivery",
        "deliver": "delivery",
        "photo": "photo",
        "picture": "photo",
        "wedding": "wedding",
        "tiered": "wedding",
        "tiers": "wedding",
    }
    for part in parts:
        key = aliases.get(part.strip().lower())
        if key and key not in found:
            found.append(key)
    return found


def _as_bool(value: bool | str) -> bool:
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in {"1", "true", "yes", "y", "delivery", "deliver"}


def _selected(extras: list[str] | None, *, inscription: str = "", delivery: bool = False) -> list[str]:
    chosen = _normalize_extras(extras)
    if inscription.strip() and "inscription" not in chosen:
        chosen.append("inscription")
    if delivery and "delivery" not in chosen:
        chosen.append("delivery")
    return chosen


def effective_lead(cake: dict, extras: list[str]) -> int:
    lead = int(cake["lead_time_days"])
    if "wedding" in extras:
        lead = max(lead, WEDDING_LEAD_DAYS)
    if "photo" in extras:
        lead = max(lead, PHOTO_LEAD_DAYS)
    return lead


def minimum_kg(cake: dict, extras: list[str]) -> float:
    if "wedding" in extras:
        return WEDDING_MIN_KG
    return float(cake["min_kg"])


def price_quote(
    cake: dict,
    kg: float,
    *,
    inscription: str = "",
    delivery: bool = False,
    extras: list[str] | None = None,
) -> dict:
    """Price one cake. Inscription is free. A photo design adds 15 percent."""
    chosen = _selected(extras, inscription=inscription, delivery=delivery)
    if "wedding" in chosen and cake.get("pricing") == "fixed":
        return {
            "ok": False,
            "reason": "The bento stays a small cake. For a wedding, pick one of the per-kilo cakes.",
        }
    size = round(float(kg), 2)
    if "wedding" in chosen:
        size = round(max(size, WEDDING_MIN_KG), 2)
        cake_eur = round(size * WEDDING_PER_KG, 2)
        per_kg = WEDDING_PER_KG
        pricing = "wedding"
    elif cake.get("pricing") == "fixed":
        cake_eur = round(float(cake["price_eur"]), 2)
        per_kg = None
        pricing = "fixed"
    else:
        cake_eur = round(size * float(cake["price_per_kg"]), 2)
        per_kg = float(cake["price_per_kg"])
        pricing = "per_kg"
    surcharge = round(cake_eur * PHOTO_SURCHARGE, 2) if "photo" in chosen else 0.0
    fees = {name: EXTRAS_EUR[name] for name in ("candles", "delivery") if name in chosen}
    total = round(cake_eur + surcharge + sum(fees.values()), 2)
    return {
        "ok": True,
        "pricing": pricing,
        "kg": size,
        "price_per_kg": per_kg,
        "cake_eur": cake_eur,
        "photo_surcharge_eur": surcharge,
        "extras": chosen,
        "extra_eur": fees,
        "total_eur": total,
        "lead_time_days": effective_lead(cake, chosen),
        "price_note": cake.get("price_note") or "Demo estimate",
    }


def normalize_phone(phone: str) -> str:
    digits = re.sub(r"\D", "", phone or "")
    if digits.startswith("00"):
        digits = digits[2:]
    return digits


def wa_link(phone: str, text: str) -> str:
    digits = normalize_phone(phone)
    if not digits:
        return ""
    return f"https://wa.me/{digits}?text={quote(text)}"


def bakery_message(order: dict) -> str:
    where = "Delivery" if order.get("delivery") else "Pickup"
    inscription = order.get("inscription") or "none"
    extras = ", ".join(order.get("extras") or []) or "none"
    return (
        f"🎂 New Tortenhaus Vienna order {order['id']}\n"
        f"👤 {order['name']}\n"
        f"📞 {order['phone']}\n"
        f"🍰 {order['cake_name']}\n"
        f"⚖️ {order['kg']} kg\n"
        f"📅 {order['date_iso']}\n"
        f"✍️ Inscription: {inscription}\n"
        f"🚗 {where}\n"
        f"✨ Extras: {extras}\n"
        f"💶 {order['total_eur']:.2f} EUR"
    )


def customer_message(order: dict) -> str:
    first = (order.get("name") or "there").split()[0]
    where = "We'll deliver it." if order.get("delivery") else "Pickup at the shop."
    inscription = order.get("inscription") or "no inscription"
    return (
        f"Hi {first}! 🎂 Tortenhaus Vienna has your order {order['id']}.\n"
        f"🍰 {order['cake_name']}, {order['kg']} kg\n"
        f"📅 {order['date_iso']}\n"
        f"✍️ {inscription}\n"
        f"🚗 {where}\n"
        f"💶 {order['total_eur']:.2f} EUR\n"
        f"Reply here if anything should change."
    )


def cake_visual(cake_id: str) -> dict:
    """Photo URL when the file is on disk, otherwise an emoji for the placeholder."""
    cake = _cake(cake_id) or {}
    relative = str(cake.get("image") or "")
    path = ROOT / relative
    available = bool(relative) and path.is_file()
    return {
        "image": relative,
        "image_url": f"/{relative}" if available else "",
        "emoji": cake.get("emoji") or "🎂",
        "price_note": cake.get("price_note") or "Demo estimate",
    }


def menu_cards() -> list[dict]:
    cards = []
    for cake in load_menu():
        if cake.get("pricing") == "fixed":
            label = f"€{int(cake['price_eur'])}"
        else:
            label = f"€{int(cake['price_per_kg'])}/kg"
        cards.append(
            {
                "id": cake["id"],
                "name": cake["name"],
                "price_label": label,
                **cake_visual(cake["id"]),
            }
        )
    return cards


def public_order(order: dict) -> dict:
    """Order plus WhatsApp links and the cake photo, for the dashboard."""
    view = dict(order)
    bakery_phone = os.getenv("BAKERY_PHONE", "")
    bakery_text = bakery_message(order)
    customer_text = customer_message(order)
    view["bakery_text"] = bakery_text
    view["customer_text"] = customer_text
    view["bakery_wa"] = wa_link(bakery_phone, bakery_text) or order.get("bakery_wa") or ""
    view["customer_wa"] = wa_link(order.get("phone", ""), customer_text) or order.get("customer_wa") or ""
    view.update(cake_visual(order.get("cake_id", "")))
    return view


def read_orders() -> list[dict]:
    with _lock:
        orders = _load_orders()
    return [public_order(order) for order in reversed(orders)]


def append_transcript(role: str, text: str) -> None:
    """Append one spoken line. Identical repeats are ignored."""
    text = (text or "").strip()
    if role not in {"customer", "agent"} or not text:
        return
    TRANSCRIPT_PATH.parent.mkdir(parents=True, exist_ok=True)
    last = ""
    if TRANSCRIPT_PATH.exists():
        lines = TRANSCRIPT_PATH.read_text(encoding="utf-8").splitlines()
        if lines:
            try:
                last = json.loads(lines[-1]).get("text", "")
            except json.JSONDecodeError:
                last = ""
    if last == text:
        return
    record = {
        "timestamp": datetime.now().astimezone().isoformat(timespec="seconds"),
        "role": role,
        "text": text,
    }
    with _lock:
        with TRANSCRIPT_PATH.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")


def read_transcript(limit: int = 40) -> list[dict]:
    if not TRANSCRIPT_PATH.exists():
        return []
    records = []
    for line in TRANSCRIPT_PATH.read_text(encoding="utf-8").splitlines()[-limit:]:
        line = line.strip()
        if not line:
            continue
        try:
            records.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return records


def set_call_active(active: bool) -> None:
    CALL_PATH.parent.mkdir(parents=True, exist_ok=True)
    CALL_PATH.write_text(
        json.dumps(
            {
                "active": bool(active),
                "updated": datetime.now().astimezone().isoformat(timespec="seconds"),
            }
        )
    )


def call_in_progress() -> bool:
    if not CALL_PATH.exists():
        return False
    try:
        return bool(json.loads(CALL_PATH.read_text()).get("active"))
    except (OSError, json.JSONDecodeError):
        return False


def reset_demo() -> None:
    """Clear orders, tool log, and transcript so the counter starts empty."""
    with _lock:
        _save_orders([])
        LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        LOG_PATH.write_text("")
        TRANSCRIPT_PATH.write_text("")


def today_stats() -> dict:
    today = datetime.now().date().isoformat()
    with _lock:
        orders = _load_orders()
    todays = [order for order in orders if str(order.get("created_at", "")).startswith(today)]
    revenue = round(sum(float(order.get("total_eur") or 0) for order in todays), 2)
    return {"orders_today": len(todays), "revenue_today": revenue}


def message_for(order_id: str, kind: str) -> dict | None:
    with _lock:
        _orders, order = _find_order(order_id)
    if order is None:
        return None
    view = public_order(order)
    if kind == "customer":
        return {
            "kind": "customer",
            "title": "Customer",
            "url": view.get("customer_wa") or "",
            "text": customer_message(order),
        }
    return {
        "kind": "bakery",
        "title": "Bakery",
        "url": view.get("bakery_wa") or "",
        "text": bakery_message(order),
    }


def read_log(limit: int = 40) -> list[dict]:
    if not LOG_PATH.exists():
        return []
    lines = LOG_PATH.read_text(encoding="utf-8").splitlines()
    records = []
    for line in lines[-limit:]:
        line = line.strip()
        if not line:
            continue
        try:
            records.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    records.reverse()
    return records


def _find_order(order_id: str) -> tuple[list[dict], dict | None]:
    orders = _load_orders()
    for order in orders:
        if order["id"] == order_id.strip():
            return orders, order
    return orders, None


async def search_menu(description: str) -> dict:
    """Return the three menu cakes that best match a description."""
    args = {"description": description}
    query = (description or "").lower()
    tokens = [token for token in re.split(r"[^a-z0-9]+", query) if len(token) > 2]
    ranked = []
    for cake in load_menu():
        name = cake["name"].lower()
        blurb = cake["description"].lower()
        tags = [tag.lower() for tag in cake["tags"]]
        score = 0
        if query and query in name:
            score += 6
        if query and query in blurb:
            score += 3
        for token in tokens:
            if token in tags:
                score += 5
            elif any(token in tag or tag in token for tag in tags):
                score += 3
            if token in name:
                score += 4
            if token in blurb:
                score += 2
        ranked.append((score, cake))
    ranked.sort(key=lambda item: (-item[0], item[1]["name"]))
    matches = []
    for score, cake in ranked[:3]:
        match = {
            "id": cake["id"],
            "name": cake["name"],
            "description": cake["description"],
            "tags": cake["tags"],
            "pricing": cake.get("pricing"),
            "min_kg": cake["min_kg"],
            "lead_time_days": cake["lead_time_days"],
            "price_note": cake.get("price_note") or "Demo estimate",
            "score": score,
        }
        if cake.get("pricing") == "fixed":
            match["price_eur"] = cake["price_eur"]
            match["serves_max"] = cake.get("serves_max")
        else:
            match["price_per_kg"] = cake["price_per_kg"]
            match["wedding_price_per_kg"] = WEDDING_PER_KG
            match["wedding_min_kg"] = WEDDING_MIN_KG
            match["wedding_lead_time_days"] = WEDDING_LEAD_DAYS
        matches.append(match)
    return _finish(
        "search_menu",
        args,
        {"ok": True, "matches": matches},
    )


async def calculate_price(
    cake_id: str,
    guests: int,
    extras: list[str] | None = None,
) -> dict:
    """Price a cake. Size is 0.15 kg per guest, and never under the cake's minimum."""
    args = {"cake_id": cake_id, "guests": guests, "extras": extras or []}
    cake = _cake(cake_id)
    if cake is None:
        return _finish("calculate_price", args, {"ok": False, "reason": f"No cake with id {cake_id}."})
    try:
        guest_count = int(guests)
    except (TypeError, ValueError):
        return _finish("calculate_price", args, {"ok": False, "reason": "Guest count has to be a number."})
    if guest_count < 1:
        return _finish("calculate_price", args, {"ok": False, "reason": "Ask how many guests will eat the cake."})
    chosen = _normalize_extras(extras)
    serves_max = cake.get("serves_max")
    if serves_max and guest_count > int(serves_max):
        return _finish(
            "calculate_price",
            args,
            {
                "ok": False,
                "reason": f"{cake['name']} serves up to {serves_max}. For more guests, choose a per-kilo cake.",
            },
        )
    if "wedding" in chosen and cake.get("pricing") == "fixed":
        return _finish(
            "calculate_price",
            args,
            {"ok": False, "reason": "The bento stays a small cake. For a wedding, pick one of the per-kilo cakes."},
        )
    if cake.get("pricing") == "fixed":
        kg = round(float(cake["min_kg"]), 2)
    else:
        kg = round(max(KG_PER_GUEST * guest_count, minimum_kg(cake, chosen)), 2)
    quote = price_quote(cake, kg, extras=chosen)
    if not quote["ok"]:
        return _finish("calculate_price", args, quote)
    return _finish(
        "calculate_price",
        args,
        {
            "ok": True,
            "cake_id": cake["id"],
            "cake_name": cake["name"],
            "guests": guest_count,
            "kg": quote["kg"],
            "pricing": quote["pricing"],
            "price_per_kg": quote["price_per_kg"],
            "cake_eur": quote["cake_eur"],
            "photo_surcharge_eur": quote["photo_surcharge_eur"],
            "extras": quote["extras"],
            "extra_eur": quote["extra_eur"],
            "total_eur": quote["total_eur"],
            "lead_time_days": quote["lead_time_days"],
            "price_note": quote["price_note"],
        },
    )


async def check_availability(date_iso: str) -> dict:
    """Check a pickup date: not in the past, not before a cake's lead time, max 5 orders that day."""
    args = {"date_iso": date_iso}
    today = datetime.now().date()
    picked = _parse_date(date_iso)
    if picked is None:
        return _finish(
            "check_availability",
            args,
            {"ok": False, "reason": "Use a date like 2026-12-24."},
        )
    if picked < today:
        return _finish(
            "check_availability",
            args,
            {
                "ok": False,
                "date": picked.isoformat(),
                "reason": f"{picked.isoformat()} is in the past. Today is {today.isoformat()}.",
            },
        )
    days_away = (picked - today).days
    with _lock:
        orders_that_day = sum(1 for order in _load_orders() if order.get("date_iso") == picked.isoformat())
    slots_left = MAX_ORDERS_PER_DAY - orders_that_day
    ready = []
    too_soon = []
    for cake in load_menu():
        lead = int(cake["lead_time_days"])
        if days_away >= lead:
            ready.append({"id": cake["id"], "name": cake["name"], "lead_time_days": lead})
        else:
            earliest = today + timedelta(days=lead)
            too_soon.append(
                {
                    "id": cake["id"],
                    "name": cake["name"],
                    "lead_time_days": lead,
                    "earliest": earliest.isoformat(),
                }
            )
    if slots_left <= 0:
        return _finish(
            "check_availability",
            args,
            {
                "ok": False,
                "date": picked.isoformat(),
                "orders_that_day": orders_that_day,
                "slots_left": 0,
                "reason": f"{picked.isoformat()} is fully booked. Five orders is the daily maximum.",
            },
        )
    if not ready:
        earliest = min(item["earliest"] for item in too_soon)
        return _finish(
            "check_availability",
            args,
            {
                "ok": False,
                "date": picked.isoformat(),
                "days_away": days_away,
                "orders_that_day": orders_that_day,
                "slots_left": slots_left,
                "too_soon": too_soon,
                "reason": f"That is too soon. Nothing on the menu can be ready before {earliest}.",
            },
        )
    return _finish(
        "check_availability",
        args,
        {
            "ok": True,
            "date": picked.isoformat(),
            "days_away": days_away,
            "orders_that_day": orders_that_day,
            "slots_left": slots_left,
            "ready": ready,
            "too_soon": too_soon,
        },
    )


async def create_order(
    name: str,
    phone: str,
    cake_id: str,
    kg: float,
    date_iso: str,
    inscription: str,
    delivery: bool,
    extras: list[str] | None = None,
) -> dict:
    """Save an order after the customer has confirmed the full summary."""
    args = {
        "name": name,
        "phone": phone,
        "cake_id": cake_id,
        "kg": kg,
        "date_iso": date_iso,
        "inscription": inscription,
        "delivery": delivery,
        "extras": extras or [],
    }
    cake = _cake(cake_id)
    if cake is None:
        return _finish("create_order", args, {"ok": False, "reason": f"No cake with id {cake_id}."})
    customer = (name or "").strip()
    if len(customer) < 2:
        return _finish("create_order", args, {"ok": False, "reason": "Ask for the customer's name."})
    phone_digits = normalize_phone(phone)
    if len(phone_digits) < 8:
        return _finish("create_order", args, {"ok": False, "reason": "Ask for a phone number with the country code."})
    picked = _parse_date(date_iso)
    today = datetime.now().date()
    if picked is None:
        return _finish("create_order", args, {"ok": False, "reason": "The date has to look like 2026-12-24."})
    if picked < today:
        return _finish("create_order", args, {"ok": False, "reason": "That date is in the past."})
    days_away = (picked - today).days
    delivering = _as_bool(delivery)
    text = (inscription or "").strip()
    chosen = _selected(_normalize_extras(extras), inscription=text, delivery=delivering)
    lead = effective_lead(cake, chosen)
    if days_away < lead:
        earliest = (today + timedelta(days=lead)).isoformat()
        if lead == 0:
            reason = "That date is in the past."
        elif lead == 1:
            reason = f"{cake['name']} needs 1 day. The earliest date is {earliest}."
        else:
            reason = f"{cake['name']} needs {lead} days. The earliest date is {earliest}."
        return _finish("create_order", args, {"ok": False, "reason": reason})
    try:
        size = round(float(kg), 2)
    except (TypeError, ValueError):
        return _finish("create_order", args, {"ok": False, "reason": "The size in kilograms is missing."})
    needed = minimum_kg(cake, chosen)
    if size < needed:
        return _finish(
            "create_order",
            args,
            {"ok": False, "reason": f"The smallest {cake['name']} for this order is {needed:g} kg."},
        )
    quote = price_quote(cake, size, inscription=text, delivery=delivering, extras=chosen)
    if not quote["ok"]:
        return _finish("create_order", args, quote)
    total = quote["total_eur"]
    chosen = quote["extras"]
    with _lock:
        orders = _load_orders()
        if sum(1 for order in orders if order.get("date_iso") == picked.isoformat()) >= MAX_ORDERS_PER_DAY:
            return _finish(
                "create_order",
                args,
                {"ok": False, "reason": f"{picked.isoformat()} already has 5 orders. Pick another day."},
            )
        number = 1 + max(
            (
                int(order["id"].split("-")[1])
                for order in orders
                if order.get("id", "").startswith("TV-") and order["id"].split("-")[1].isdigit()
            ),
            default=0,
        )
        order = {
            "id": f"TV-{number:04d}",
            "created_at": datetime.now().astimezone().isoformat(timespec="seconds"),
            "name": customer,
            "phone": phone_digits,
            "cake_id": cake["id"],
            "cake_name": cake["name"],
            "kg": size,
            "date_iso": picked.isoformat(),
            "inscription": text,
            "delivery": delivering,
            "extras": chosen,
            "total_eur": total,
            "bakery_wa": "",
            "customer_wa": "",
        }
        orders.append(order)
        _save_orders(orders)
    return _finish(
        "create_order",
        args,
        {
            "ok": True,
            "order_id": order["id"],
            "cake_name": order["cake_name"],
            "kg": order["kg"],
            "date_iso": order["date_iso"],
            "total_eur": order["total_eur"],
            "delivery": "delivery" if delivering else "pickup",
            "inscription": text or "none",
        },
    )


async def notify_bakery(order_id: str) -> dict:
    """Build a WhatsApp click-to-chat link for the bakery."""
    args = {"order_id": order_id}
    bakery_phone = os.getenv("BAKERY_PHONE", "")
    with _lock:
        orders, order = _find_order(order_id)
        if order is None:
            return _finish("notify_bakery", args, {"ok": False, "reason": f"No order {order_id}."})
        link = wa_link(bakery_phone, bakery_message(order))
        if not link:
            return _finish(
                "notify_bakery",
                args,
                {"ok": False, "reason": "BAKERY_PHONE is not set, so there is no WhatsApp link yet."},
            )
        order["bakery_wa"] = link
        _save_orders(orders)
    return _finish(
        "notify_bakery",
        args,
        {"ok": True, "order_id": order["id"], "wa_link": link, "shown_on_dashboard": True},
    )


async def send_customer_confirmation(order_id: str, customer_phone: str) -> dict:
    """Build a WhatsApp click-to-chat link for the customer."""
    args = {"order_id": order_id, "customer_phone": customer_phone}
    with _lock:
        orders, order = _find_order(order_id)
        if order is None:
            return _finish(
                "send_customer_confirmation",
                args,
                {"ok": False, "reason": f"No order {order_id}."},
            )
        phone = normalize_phone(customer_phone) or order.get("phone", "")
        if phone and phone != order.get("phone"):
            order["phone"] = phone
        link = wa_link(phone, customer_message(order))
        if not link:
            return _finish(
                "send_customer_confirmation",
                args,
                {"ok": False, "reason": "There is no customer phone number for the WhatsApp link."},
            )
        order["customer_wa"] = link
        _save_orders(orders)
    return _finish(
        "send_customer_confirmation",
        args,
        {"ok": True, "order_id": order["id"], "wa_link": link, "shown_on_dashboard": True},
    )
