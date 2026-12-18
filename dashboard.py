"""CakeCall counter screen. Run with: python dashboard.py"""

from pathlib import Path

import segno
from fastapi import FastAPI
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

import shop

app = FastAPI(title="CakeCall")
ROOT = Path(__file__).resolve().parent
(ROOT / "static" / "cakes").mkdir(parents=True, exist_ok=True)


def qr_svg(url: str) -> str:
    if not url:
        return ""
    code = segno.make(url, error="m")
    return code.svg_inline(scale=3, dark="#1a1210", light="#f6efe4", svgclass=None)


def state() -> dict:
    orders = []
    for order in shop.read_orders():
        orders.append(
            {
                **order,
                "bakery_qr": qr_svg(order.get("bakery_wa") or ""),
                "customer_qr": qr_svg(order.get("customer_wa") or ""),
            }
        )
    return {"orders": orders, "menu": shop.menu_cards(), "log": shop.read_log()}


@app.get("/api/state")
def api_state() -> JSONResponse:
    return JSONResponse(state())


@app.get("/", response_class=HTMLResponse)
def index() -> str:
    return (ROOT / "dashboard.html").read_text(encoding="utf-8")


app.mount("/static", StaticFiles(directory=str(ROOT / "static")), name="static")


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="127.0.0.1", port=8000, log_level="info")
