"""CakeCall — Tortenhaus Vienna voice order manager.

Percept-1 hears the microphone and, when it is on, the camera, directly
from the LiveKit room. Tools run here and stay small.
"""

from datetime import datetime

from dotenv import load_dotenv
from livekit.agents import Agent, AgentServer, AgentSession, JobContext, cli, function_tool
from livekit.plugins import mazed

import shop

load_dotenv()

server = AgentServer()


@function_tool()
async def search_menu(description: str) -> dict:
    """Find the three Tortenhaus Vienna cakes that best match what the customer wants.

    Args:
        description: Occasion, flavors, and anything visible in a photo, in a few words.
    """
    return await shop.search_menu(description)


@function_tool()
async def calculate_price(cake_id: str, guests: int, extras: list[str] | None = None) -> dict:
    """Price a cake. Per-kilo cakes are 0.15 kg per guest, never below the minimum. The bento is a fixed price.

    Args:
        cake_id: Menu id from search_menu, such as "medovik".
        guests: How many people will share the cake.
        extras: Any of "candles", "delivery", "photo", "wedding". Inscription is free and is not an extra.
    """
    return await shop.calculate_price(cake_id, guests, extras)


@function_tool()
async def check_availability(date_iso: str) -> dict:
    """Check a date. Rejects the past, dates before a cake's lead time, and days that already have 5 orders.

    Args:
        date_iso: The day they want the cake, formatted YYYY-MM-DD.
    """
    return await shop.check_availability(date_iso)


@function_tool()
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
    """Save the order. Call this only after the customer agrees to the full summary.

    Args:
        name: Customer name.
        phone: Customer phone with country code.
        cake_id: Menu id from search_menu.
        kg: Kilograms returned by calculate_price.
        date_iso: Pickup or delivery date, YYYY-MM-DD.
        inscription: Words for the cake. Empty string if they do not want any.
        delivery: True for delivery, false for pickup.
        extras: Accepted upsells, any of "candles", "delivery", "photo", "wedding".
    """
    return await shop.create_order(name, phone, cake_id, kg, date_iso, inscription, delivery, extras)


@function_tool()
async def notify_bakery(order_id: str) -> dict:
    """Build the bakery WhatsApp link for an order and show it on the dashboard.

    Args:
        order_id: Id returned by create_order, such as "TV-0001".
    """
    return await shop.notify_bakery(order_id)


@function_tool()
async def send_customer_confirmation(order_id: str, customer_phone: str) -> dict:
    """Build the customer's WhatsApp confirmation link and show it on the dashboard.

    Args:
        order_id: Id returned by create_order.
        customer_phone: Customer phone with country code.
    """
    return await shop.send_customer_confirmation(order_id, customer_phone)


def _attach_transcript(session: AgentSession) -> None:
    """Write the live call to outputs/transcript.jsonl. Never break the call if logging fails."""
    recent_customer = {"text": ""}

    def on_user_input(ev) -> None:
        try:
            if not getattr(ev, "is_final", False):
                return
            text = (getattr(ev, "transcript", "") or "").strip()
            if not text:
                return
            recent_customer["text"] = text
            shop.append_transcript("customer", text)
        except Exception:
            return

    def on_item(ev) -> None:
        try:
            item = getattr(ev, "item", None)
            role = getattr(item, "role", None)
            text = (getattr(item, "text_content", None) or "").strip()
            if role not in {"user", "assistant"} or not text:
                return
            if role == "user":
                if text == recent_customer["text"]:
                    return
                recent_customer["text"] = text
                shop.append_transcript("customer", text)
                return
            shop.append_transcript("agent", text)
        except Exception:
            return

    try:
        session.on("user_input_transcribed", on_user_input)
        session.on("conversation_item_added", on_item)
    except Exception:
        return


TOOLS = [
    search_menu,
    calculate_price,
    check_availability,
    create_order,
    notify_bakery,
    send_customer_confirmation,
]


@server.rtc_session(agent_name="cakecall")
async def entrypoint(ctx: JobContext):
    await ctx.connect()
    today = datetime.now()
    menu_names = [cake["name"] for cake in shop.load_menu()]
    shop.set_call_active(True)

    async def _call_ended() -> None:
        shop.set_call_active(False)

    ctx.add_shutdown_callback(_call_ended)

    session = AgentSession(
        llm=mazed.realtime.RealtimeModel(
            voice="sophie",
            keyterms=["Tortenhaus Vienna", "CakeCall", "Molochnaya Devochka", *menu_names],
        )
    )
    _attach_transcript(session)
    await session.start(
        agent=Agent(instructions=shop.build_instructions(today.date()), tools=TOOLS),
        room=ctx.room,
    )
    await session.generate_reply(
        instructions=(
            "Greet the customer briefly as the order manager at Tortenhaus Vienna "
            "and ask what kind of cake they are dreaming of."
        )
    )


if __name__ == "__main__":
    cli.run_app(server)
