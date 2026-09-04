#!/usr/bin/env python3
"""
Diplomacy Chat — Servidor local para partidas en persona.
Ejecutar con: python server.py
"""

import json
import os
from datetime import datetime
from typing import Dict, List, Optional

import uvicorn
from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse, JSONResponse

app = FastAPI()

COUNTRIES = ["England", "France", "Germany", "Austria", "Italy", "Russia", "Turkey"]

# Estado global (se resetea al reiniciar el servidor)
connections: Dict[str, WebSocket] = {}  # país → websocket activo
history: List[dict] = []               # historial completo de mensajes


# ── Helpers ──────────────────────────────────────────────────────────────────

def conv_key(participants: List[str]) -> str:
    """Genera una clave única y ordenada para una conversación."""
    return "|".join(sorted(set(participants)))


async def send_to(country: str, msg: dict) -> None:
    """Envía un mensaje a un país concreto si está conectado."""
    ws = connections.get(country)
    if ws:
        try:
            await ws.send_text(json.dumps(msg, ensure_ascii=False))
        except Exception:
            pass


async def broadcast(msg: dict, exclude: Optional[str] = None) -> None:
    """Envía un mensaje a todos los países conectados."""
    for c, ws in list(connections.items()):
        if c != exclude:
            try:
                await ws.send_text(json.dumps(msg, ensure_ascii=False))
            except Exception:
                pass


# ── Endpoints HTTP ────────────────────────────────────────────────────────────

@app.get("/status")
async def status():
    """Devuelve qué países están conectados actualmente."""
    return JSONResponse({"active": list(connections.keys()), "all": COUNTRIES})


@app.post("/reset")
async def reset_game():
    """Borra el historial de mensajes. Útil para empezar una nueva partida."""
    history.clear()
    await broadcast({"type": "reset"})
    return JSONResponse({"ok": True, "msg": "Historial borrado."})


@app.get("/")
async def index():
    """Sirve el frontend (index.html)."""
    with open("index.html", encoding="utf-8") as f:
        return HTMLResponse(f.read())


# ── WebSocket ─────────────────────────────────────────────────────────────────

@app.websocket("/ws")
async def ws_handler(websocket: WebSocket):
    await websocket.accept()
    country: Optional[str] = None

    try:
        while True:
            raw = await websocket.receive_text()
            msg = json.loads(raw)
            mtype = msg.get("type")

            # ── JOIN ──────────────────────────────────────────────────────────
            if mtype == "join":
                req = msg.get("country", "")

                if req not in COUNTRIES:
                    await websocket.send_text(json.dumps(
                        {"type": "error", "text": "País no válido."}))
                    continue

                if req in connections:
                    await websocket.send_text(json.dumps(
                        {"type": "error", "text": f"{req} ya está ocupado por otro jugador."}))
                    continue

                country = req
                connections[country] = websocket

                # Solo enviamos el historial relevante para este jugador:
                # mensajes públicos + mensajes en los que participa
                relevant = [
                    m for m in history
                    if not m.get("to")                       # mensaje público
                    or country in m.get("to", [])            # recibido por este país
                    or m["from"] == country                  # enviado por este país
                ]

                await websocket.send_text(json.dumps({
                    "type": "joined",
                    "country": country,
                    "active": list(connections.keys()),
                    "all": COUNTRIES,
                    "history": relevant,
                }, ensure_ascii=False))

                await broadcast({
                    "type": "country_joined",
                    "country": country,
                    "active": list(connections.keys()),
                }, exclude=country)

                print(f"[+] {country} conectado  ({len(connections)}/{len(COUNTRIES)} países activos)")

            # ── MESSAGE ───────────────────────────────────────────────────────
            elif mtype == "message" and country:
                to: List[str] = msg.get("to", [])      # lista de destinatarios
                text: str = msg.get("text", "").strip()

                if not text:
                    continue

                participants = sorted(set(to + [country]))
                key = conv_key(participants) if to else "public"

                out = {
                    "type": "message",
                    "from": country,
                    "to": to,
                    "text": text,
                    "ts": datetime.now().strftime("%H:%M"),
                    "key": key,
                }
                history.append(out)

                if not to:
                    # Mensaje público → todos lo reciben
                    await broadcast(out)
                else:
                    # Mensaje privado/grupo → solo los participantes
                    for c in participants:
                        await send_to(c, out)

    except WebSocketDisconnect:
        if country and country in connections:
            del connections[country]
            print(f"[-] {country} desconectado  ({len(connections)}/{len(COUNTRIES)} países activos)")
            await broadcast({
                "type": "country_left",
                "country": country,
                "active": list(connections.keys()),
            })


# ── Arranque ──────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    import socket
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        local_ip = s.getsockname()[0]
        s.close()
    except Exception:
        local_ip = "IP no detectada"

    port = int(os.environ.get("PORT", 8000))

    print("\n" + "═" * 52)
    print("   🗺  DIPLOMACY CHAT — Servidor local")
    print("═" * 52)
    print(f"\n  Local:       http://localhost:{port}")
    print(f"  Red local:   http://{local_ip}:{port}")
    print("\n  Comparte la dirección 'Red local' con")
    print("  los demás jugadores (mismo WiFi).")
    print("\n  Ctrl+C para detener.\n")
    print("═" * 52 + "\n")
    uvicorn.run(app, host="0.0.0.0", port=port, log_level="warning")