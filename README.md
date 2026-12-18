# CakeCall

Voice-first order manager for **Tortenhaus Vienna**, a small cake shop. The customer describes the cake by voice. Percept-1 hears them in a LiveKit room, matches the menu, prices the order, and the counter dashboard opens WhatsApp with one tap.

Small bakeries in Kazakhstan and Vienna lose orders in WhatsApp threads and phone calls. CakeCall keeps the conversation on a call and leaves a card the baker can send.

Photos: Unsplash

## Demo flow

1. Run `python agent.py dev` and open a LiveKit console session for the agent `cakecall`.
2. Describe the occasion, taste, guests, and date. A camera photo is optional.
3. Sophie searches the menu, quotes a price, checks the date, and reads the order back.
4. After a yes, the order lands on the dashboard with WhatsApp buttons and QR codes.

Prices in the menu are demo estimates.

## Setup

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
```

Fill in `MAZED_API_KEY`, `LIVEKIT_URL`, `LIVEKIT_API_KEY`, `LIVEKIT_API_SECRET`, and `BAKERY_PHONE`.

```bash
python agent.py dev
python dashboard.py
```

The dashboard is at http://127.0.0.1:8000. Cake photos live in `static/cakes/<id>.jpg`. Esterhazy and the sugar-free berry cake still use the emoji placeholder until those files are added.

## Architecture

```mermaid
flowchart LR
  customer[Customer mic and camera]
  room[LiveKit room]
  agent[CakeCall agent]
  percept[Percept-1]
  menu[menu.json]
  orders[orders.json]
  dash[Dashboard]
  wa[WhatsApp via wa.me]

  customer --> room
  room --> percept
  percept --> agent
  agent --> menu
  agent --> orders
  orders --> dash
  agent --> dash
  dash --> wa
```

## How we built it with Grok Build

Grok Build scaffolded the LiveKit agent against the Mazed Percept-1 quickstart, then added the menu tools, order file, and the counter dashboard one step at a time. Voice was checked in the LiveKit console before the tools were wired in. WhatsApp is a click-to-chat link and a QR code, not a Twilio send.
