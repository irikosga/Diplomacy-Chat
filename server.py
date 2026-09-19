#!/usr/bin/env python3
"""
Diplomacy Chat — Servidor local para partidas en persona.
Ejecutar con: python server.py
"""

import asyncio
import json
import os
from datetime import datetime
from typing import Dict, List, Optional

import uvicorn
from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse, JSONResponse

app = FastAPI()

COUNTRIES = ["England", "France", "Germany", "Austria", "Italy", "Russia", "Turkey"]
RECONNECT_GRACE_SECONDS = 3600  # tiempo que se reserva el país tras una caída de conexión en segundos

# Estado global (se resetea al reiniciar el servidor)
connections: Dict[str, WebSocket] = {}          # país → websocket activo
history: List[dict] = []                        # historial completo de mensajes
pending_disconnect: Dict[str, asyncio.Task] = {}  # país → tarea que liberará su asiento
next_msg_id = 0                                 # id incremental para poder deduplicar mensajes

# Votación de final de partida: cada país vota cómo quiere que termine.
# Por defecto todos quieren ganar en solitario; hace falta que TODOS los
# países que sigan en juego voten "draw" para que se acuerden las tablas.
votes: Dict[str, str] = {c: "solo" for c in COUNTRIES}  # país → 'solo' | 'draw' | 'surrender'
game_over: Optional[dict] = None                        # None mientras la partida sigue abierta

# Votación (previa a la partida) sobre si revelar todo el historial al
# terminar. Por defecto NO se revela nada; hace falta unanimidad de los
# 7 países para revelarlo, y la decisión se bloquea en cuanto la partida
# empieza de verdad (todos listos, ver más abajo).
reveal_votes: Dict[str, bool] = {c: False for c in COUNTRIES}  # país → ¿quiere revelar?

# Votación (previa a la partida) sobre el modo de tablas: o un solo botón
# genérico de "tablas" (por defecto), o botones separados para tablas de
# 2 a N-1 bandas concretas, donde N es el número de jugadores que hay en
# la partida al empezar (así nunca se ofrece un "N-way" con todo el mundo
# dentro, que ya cubre el botón "solo" cuando no hay rendidos) — salvo con
# solo 2 jugadores, donde igualmente se permite el 2-way por si hay un
# estancamiento y ninguno quiere rendirse. También hace falta unanimidad
# para activar el modo "por bandas", y se bloquea igual que la de revelar.
granular_draw_votes: Dict[str, bool] = {c: False for c in COUNTRIES}  # país → ¿quiere tablas por bandas?
granular_draw = False  # modo resuelto al empezar la partida
player_count = 0        # nº de jugadores en la partida, fijado al empezar

# La partida no empieza (no se pueden mandar mensajes) hasta que TODOS los
# países actualmente conectados se marquen como listos.
ready: Dict[str, bool] = {c: False for c in COUNTRIES}  # país → ¿listo para empezar?
game_started = False  # se pone a True cuando todos los conectados están listos

# Cuando las condiciones para terminar se cumplen (por votos), la partida
# NO acaba directamente: se avisa a los países implicados y hace falta que
# todos ellos confirmen que quieren terminar aquí. Si alguno prefiere
# seguir jugando, se cancela y la partida continúa tal cual.
pending_end: Optional[dict] = None       # resultado tentativo, aún sin confirmar
end_confirmations: Dict[str, bool] = {}  # país implicado → ¿ha confirmado terminar?

# Pausa de partida: si pasa algo (se corta la luz, hay que parar un rato...),
# los países que sigan en juego pueden acordar pausarla. Mientras está en
# pausa no se pueden mandar mensajes, ni se cuenta a nadie como rendido
# aunque se le agote el margen de reconexión. Para reanudarla hace falta
# que TODOS los países que acordaron la pausa vuelvan a conectarse y
# confirmen que quieren reanudar — no basta con que lo hayan pedido en su
# momento si luego se han vuelto a desconectar.
pause_votes: Dict[str, bool] = {c: False for c in COUNTRIES}  # país → ¿quiere pausar?
paused = False                        # True mientras la partida está en pausa
pausers: List[str] = []               # países que acordaron la pausa (deben confirmar para reanudar)
unpause_votes: Dict[str, bool] = {}   # país de `pausers` → ¿ha confirmado reanudar?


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


async def free_country_after_grace(country: str, delay: int = RECONNECT_GRACE_SECONDS) -> None:
    """Espera `delay` segundos antes de anunciar que un país se ha desconectado.

    Esto le da tiempo a un jugador a reconectar (p. ej. si su móvil bloqueó la
    pantalla y cerró el WebSocket) sin que su asiento se muestre como libre ni
    se lo pueda quitar otro jugador mientras tanto. Si reconecta a tiempo, esta
    tarea se cancela desde el handler de 'join' y no llega a hacer nada.
    """
    try:
        await asyncio.sleep(delay)
    except asyncio.CancelledError:
        return  # reconectó a tiempo

    pending_disconnect.pop(country, None)
    print(f"[-] {country} liberado tras {delay}s sin reconectar")
    await broadcast({
        "type": "country_left",
        "country": country,
        "active": list(connections.keys()),
    })

    if not game_started or game_over is not None or paused:
        return  # no hay partida en curso, ya terminó, o está en pausa (no cuenta el margen)

    # Un país que se ha ido de verdad (no ha reconectado a tiempo) cuenta
    # como rendido a efectos de la votación de victoria/tablas: así el
    # resto de jugadores no se queda bloqueado esperando el voto de
    # alguien que ya no va a volver.
    if votes[country] != "surrender":
        votes[country] = "surrender"
        print(f"[!] {country} contabilizado como rendido (desconexión definitiva)")
        await broadcast({"type": "votes_update", "votes": votes})
        await cancel_pending_end("disconnect_surrender")

    result = check_game_end()
    if result:
        await propose_game_end(result)


def check_game_end() -> Optional[dict]:
    """Comprueba si la partida ha terminado tras un cambio de voto.

    - Si solo queda un país sin rendirse, gana en solitario (o si todos se
      han rendido, no hay ganador).
    - Si todos los países que siguen en juego coinciden en el mismo voto de
      tablas —el genérico "draw", o el mismo "drawN" en el modo por
      bandas— termina en un empate a X bandas (X = cuántos quedan).
    """
    active = [c for c in COUNTRIES if votes[c] != "surrender"]

    if len(active) <= 1:
        return {"result": "solo", "winner": active[0] if active else None}

    active_votes = {votes[c] for c in active}
    if len(active_votes) == 1:
        only = next(iter(active_votes))
        if only == "draw" or (only.startswith("draw") and only[4:].isdigit()):
            return {"result": "draw", "countries": active}

    return None


def confirmers_for(result: dict) -> List[str]:
    """A quién hay que pedirle confirmación para un resultado tentativo.

    En unas tablas, a todos los países implicados. En una victoria en
    solitario, solo al propio ganador (si no queda ninguno —todos se han
    rendido—, no hay a quién preguntar y se termina directamente).
    """
    if result["result"] == "solo":
        return [result["winner"]] if result.get("winner") else []
    return list(result.get("countries", []))


async def propose_game_end(
    result: dict,
    note_code: Optional[str] = None,
    note_country: Optional[str] = None,
) -> None:
    """Avisa a los países implicados de que se han cumplido las condiciones
    para terminar la partida (victoria en solitario o tablas) y les pide
    que confirmen antes de acabar de verdad. Se puede volver a llamar con
    el mismo resultado para "reabrir" la pregunta (p. ej. tras un "no").

    `note_code`/`note_country` son un código neutro (no un texto en
    castellano) para que cada cliente pueda mostrarlo en su propio idioma.
    """
    global pending_end, end_confirmations

    confirmers = confirmers_for(result)
    if not confirmers:
        # No queda nadie a quien preguntar (todos se han rendido): se
        # termina directamente, no hay nadie que pueda decir que no.
        await finalize_game_end(result)
        return

    pending_end = result
    end_confirmations = {c: False for c in confirmers}
    print(f"[!] Condiciones de fin de partida cumplidas ({result['result']}); "
          f"pidiendo confirmación a: {', '.join(confirmers)}"
          + (f" — {note_code} ({note_country})" if note_code else ""))
    await broadcast({
        "type": "end_conditions_met",
        **result,
        "confirmers": confirmers,
        "confirmations": end_confirmations,
        "note_code": note_code,
        "note_country": note_country,
    })


async def cancel_pending_end(reason_code: str) -> None:
    """Cancela una propuesta de fin de partida pendiente porque algo ha
    cambiado de verdad (un voto, una rendición por desconexión...) y ya no
    tiene sentido seguir preguntando por el resultado anterior.

    `reason_code` es un código neutro (no texto en castellano) para que
    cada cliente lo traduzca a su propio idioma."""
    global pending_end, end_confirmations
    if pending_end is None:
        return
    print(f"[!] Se cancela la propuesta de fin de partida pendiente ({reason_code})")
    pending_end = None
    end_confirmations = {}
    await broadcast({"type": "end_proposal_cancelled", "reason_code": reason_code})


async def finalize_game_end(result: dict) -> None:
    """Marca la partida como terminada y decide si se revela el historial.

    Solo se revela si los 7 países votaron a favor antes de que empezara la
    partida; si no, se borra todo el historial para que no quede rastro de
    las conversaciones privadas.
    """
    global game_over, pending_end, end_confirmations
    game_over = result
    pending_end = None
    end_confirmations = {}
    revealed = all(reveal_votes[c] for c in COUNTRIES)
    game_over["logs_revealed"] = revealed

    if revealed:
        game_over["full_history"] = history
    else:
        history.clear()

    print(f"[!] Partida terminada: {result['result']} "
          f"(historial {'revelado' if revealed else 'borrado'})")
    await broadcast({"type": "game_over", **game_over})


# ── Endpoints HTTP ────────────────────────────────────────────────────────────

@app.get("/status")
async def status():
    """Devuelve qué países están conectados actualmente y el estado de la partida."""
    return JSONResponse({
        "active": list(connections.keys()),
        "all": COUNTRIES,
        "votes": votes,
        "reveal_votes": reveal_votes,
        "granular_draw_votes": granular_draw_votes,
        "granular_draw": granular_draw,
        "player_count": player_count,
        "ready": ready,
        "game_started": game_started,
        "game_over": game_over,
        "pending_end": pending_end,
        "end_confirmations": end_confirmations,
        "pause_votes": pause_votes,
        "paused": paused,
        "pausers": pausers,
        "unpause_votes": unpause_votes,
    })


@app.post("/reset")
async def reset_game():
    """Borra el historial y reinicia la partida por completo: listos, votos,
    rendiciones, resultado, y libera todos los asientos para que cada
    jugador vuelva a elegir país (puede que quieran cambiar de potencia)."""
    global game_over, game_started, granular_draw, player_count, pending_end, end_confirmations
    global paused, pausers, unpause_votes
    history.clear()
    votes.update({c: "solo" for c in COUNTRIES})
    reveal_votes.update({c: False for c in COUNTRIES})
    granular_draw_votes.update({c: False for c in COUNTRIES})
    granular_draw = False
    player_count = 0
    pending_end = None
    end_confirmations = {}
    pause_votes.update({c: False for c in COUNTRIES})
    paused = False
    pausers = []
    unpause_votes = {}
    ready.update({c: False for c in COUNTRIES})
    game_over = None
    game_started = False

    # Avisamos antes de tocar las conexiones, para que todo el mundo
    # reciba el aviso de reinicio mientras aún constan como conectados.
    await broadcast({
        "type": "reset",
        "votes": votes,
        "reveal_votes": reveal_votes,
        "granular_draw_votes": granular_draw_votes,
        "ready": ready,
    })

    # Liberamos todos los asientos. Los WebSockets siguen abiertos: cada
    # cliente vuelve a la pantalla de elegir país y manda un 'join' nuevo
    # sobre la misma conexión en cuanto elige.
    for task in pending_disconnect.values():
        task.cancel()
    pending_disconnect.clear()
    connections.clear()

    return JSONResponse({"ok": True, "msg": "Historial y partida reiniciados."})


@app.get("/")
async def index():
    """Sirve el frontend (index.html)."""
    with open("index.html", encoding="utf-8") as f:
        return HTMLResponse(f.read())


# ── WebSocket ─────────────────────────────────────────────────────────────────

@app.websocket("/ws")
async def ws_handler(websocket: WebSocket):
    global game_started, next_msg_id, granular_draw, player_count, paused, pausers, unpause_votes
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
                        {"type": "error", "code": "invalid_country"}))
                    continue

                if req in connections:
                    await websocket.send_text(json.dumps(
                        {"type": "error", "code": "country_taken", "country": req}))
                    continue

                country = req
                connections[country] = websocket

                # Si el país tenía una desconexión pendiente (p. ej. se le
                # bloqueó el móvil), ha vuelto a tiempo: cancelamos el aviso
                # de desconexión y no liberamos su asiento.
                reconnected_in_time = False
                task = pending_disconnect.pop(country, None)
                if task:
                    task.cancel()
                    reconnected_in_time = True
                    print(f"[+] {country} reconectado a tiempo, asiento conservado")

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
                    "votes": votes,
                    "reveal_votes": reveal_votes,
                    "granular_draw_votes": granular_draw_votes,
                    "granular_draw": granular_draw,
                    "player_count": player_count,
                    "ready": ready,
                    "game_started": game_started,
                    "game_over": game_over,
                    "pending_end": pending_end,
                    "end_confirmations": end_confirmations,
                    "pause_votes": pause_votes,
                    "paused": paused,
                    "pausers": pausers,
                    "unpause_votes": unpause_votes,
                }, ensure_ascii=False))

                if not reconnected_in_time:
                    # Solo avisamos a los demás de una nueva entrada si de
                    # verdad es nueva; si fue una reconexión a tiempo, los
                    # demás nunca llegaron a ver que se había ido.
                    await broadcast({
                        "type": "country_joined",
                        "country": country,
                        "active": list(connections.keys()),
                    }, exclude=country)

                print(f"[+] {country} conectado  ({len(connections)}/{len(COUNTRIES)} países activos)")

            # ── LISTO PARA EMPEZAR ───────────────────────────────────────────
            elif mtype == "ready" and country:
                if game_started:
                    continue  # ya ha empezado, no hace falta seguir marcando

                value = msg.get("value")
                if not isinstance(value, bool):
                    continue

                ready[country] = value
                await broadcast({
                    "type": "ready_update",
                    "ready": ready,
                    "active": list(connections.keys()),
                })

                connected = list(connections.keys())
                if connected and all(ready.get(c, False) for c in connected):
                    game_started = True
                    player_count = len(connected)
                    granular_draw = all(granular_draw_votes[c] for c in COUNTRIES)
                    print(f"[!] Todos los jugadores conectados están listos ({player_count} "
                          f"jugadores): la partida comienza (tablas "
                          f"{'por bandas' if granular_draw else 'genéricas'}, "
                          f"voto de revelar historial bloqueado)")
                    await broadcast({
                        "type": "game_started",
                        "granular_draw": granular_draw,
                        "player_count": player_count,
                    })

            # ── MESSAGE ───────────────────────────────────────────────────────
            elif mtype == "message" and country:
                if not game_started:
                    await websocket.send_text(json.dumps({
                        "type": "error",
                        "code": "not_started",
                    }))
                    continue

                if paused:
                    await websocket.send_text(json.dumps({
                        "type": "error",
                        "code": "paused",
                    }))
                    continue

                to: List[str] = msg.get("to", [])      # lista de destinatarios
                text: str = msg.get("text", "").strip()

                if not text:
                    continue

                next_msg_id += 1
                participants = sorted(set(to + [country]))
                key = conv_key(participants) if to else "public"

                out = {
                    "id": next_msg_id,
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

            # ── VOTO DE FINAL DE PARTIDA ─────────────────────────────────────
            elif mtype == "vote" and country:
                if paused:
                    continue  # en pausa no se puede votar el final de la partida

                choice = msg.get("choice")
                if granular_draw:
                    # Tablas de 2 a N-1 bandas, N = jugadores en la partida.
                    # Con solo 2 jugadores, N-1 sería 1, pero siempre se
                    # permite al menos la opción de tablas a 2 (un empate
                    # sin más salida, p. ej. un bloqueo/estancamiento).
                    max_draw = max(player_count - 1, 2)
                    valid_choices = {"solo", "surrender"} | {
                        f"draw{k}" for k in range(2, max_draw + 1)
                    }
                else:
                    valid_choices = {"solo", "draw", "surrender"}
                if choice not in valid_choices:
                    continue
                if not game_started or game_over is not None:
                    continue  # la partida aún no ha empezado, o ya ha terminado

                votes[country] = choice
                await broadcast({"type": "votes_update", "votes": votes})
                # Un voto de verdad invalida cualquier propuesta de fin
                # pendiente: hay que recalcular desde cero.
                await cancel_pending_end("vote_changed")

                result = check_game_end()
                if result:
                    await propose_game_end(result)

            # ── CONFIRMAR FIN DE PARTIDA ──────────────────────────────────────
            elif mtype == "confirm_end" and country:
                if paused:
                    continue  # en pausa no se confirma el fin de partida
                if pending_end is None or country not in end_confirmations:
                    continue  # no hay nada pendiente, o este país no es de los implicados

                value = msg.get("value")
                if not isinstance(value, bool):
                    continue

                if not value:
                    # Prefiere seguir jugando: no cancelamos la propuesta, la
                    # volvemos a lanzar (a todos) y le sugerimos que si de
                    # verdad quiere seguir, cambie su voto de final de
                    # partida — si nadie lo hace, esto se le seguirá
                    # preguntando una y otra vez, porque las condiciones
                    # para terminar se siguen cumpliendo.
                    await send_to(country, {
                        "type": "end_declined",
                        "code": "switch_prompt",
                    })
                    await propose_game_end(
                        pending_end,
                        note_code="player_prefers_continue",
                        note_country=country,
                    )
                    continue

                end_confirmations[country] = True
                await broadcast({"type": "end_confirm_update", "confirmations": end_confirmations})

                if all(end_confirmations.values()):
                    result = pending_end
                    await finalize_game_end(result)

            # ── VOTO DE REVELAR HISTORIAL (previo a la partida) ──────────────
            elif mtype == "reveal_vote" and country:
                if game_started or game_over is not None:
                    continue  # la decisión se toma antes de que empiece la partida

                value = msg.get("value")
                if not isinstance(value, bool):
                    continue

                reveal_votes[country] = value
                await broadcast({"type": "reveal_votes_update", "reveal_votes": reveal_votes})

            # ── VOTO DE MODO DE TABLAS (previo a la partida) ─────────────────
            elif mtype == "granular_draw_vote" and country:
                if game_started or game_over is not None:
                    continue  # la decisión se toma antes de que empiece la partida

                value = msg.get("value")
                if not isinstance(value, bool):
                    continue

                granular_draw_votes[country] = value
                await broadcast({
                    "type": "granular_draw_votes_update",
                    "granular_draw_votes": granular_draw_votes,
                })

            # ── VOTO DE PAUSA ─────────────────────────────────────────────────
            elif mtype == "pause_vote" and country:
                if not game_started or game_over is not None:
                    continue  # solo tiene sentido durante una partida en curso
                if paused:
                    continue  # ya está en pausa; para reanudar se usa 'unpause_vote'
                if votes[country] == "surrender":
                    continue  # un país ya rendido no cuenta para pausar

                value = msg.get("value")
                if not isinstance(value, bool):
                    continue

                pause_votes[country] = value
                await broadcast({
                    "type": "pause_votes_update",
                    "pause_votes": pause_votes,
                    "paused": paused,
                })

                active = [c for c in COUNTRIES if votes[c] != "surrender"]
                if active and all(pause_votes[c] for c in active):
                    paused = True
                    pausers = list(active)
                    unpause_votes = {c: False for c in pausers}
                    print(f"[⏸] Partida pausada de mutuo acuerdo entre: {', '.join(pausers)}")
                    await broadcast({
                        "type": "game_paused",
                        "paused": True,
                        "pausers": pausers,
                        "unpause_votes": unpause_votes,
                    })

            # ── VOTO DE REANUDAR (solo para quienes acordaron la pausa) ──────
            elif mtype == "unpause_vote" and country:
                if not paused or country not in unpause_votes:
                    continue  # no hay pausa activa, o este país no la acordó

                value = msg.get("value")
                if not isinstance(value, bool):
                    continue

                unpause_votes[country] = value
                await broadcast({
                    "type": "unpause_votes_update",
                    "unpause_votes": unpause_votes,
                    "pausers": pausers,
                })

                # Para reanudar hace falta que TODOS los países que acordaron
                # la pausa estén de nuevo conectados Y hayan confirmado que
                # quieren reanudar ahora mismo — si alguno se ha vuelto a ir
                # tras confirmar, su confirmación se invalida (ver más abajo)
                # y hay que esperar a que vuelva y confirme otra vez.
                if value and all(c in connections for c in pausers) and all(unpause_votes.values()):
                    print("[▶] Partida reanudada: todos los países de la pausa han vuelto y confirmado")
                    paused = False
                    pause_votes.update({c: False for c in COUNTRIES})
                    pausers = []
                    unpause_votes = {}
                    await broadcast({"type": "game_resumed"})

    except WebSocketDisconnect:
        # Solo actuamos si esta desconexión corresponde a la conexión activa
        # de ese país (evita una condición de carrera si ya reconectó con un
        # WebSocket nuevo antes de que este handler termine de cerrarse).
        if country and connections.get(country) is websocket:
            del connections[country]
            print(f"[~] {country} desconectado, reservando su asiento "
                  f"{RECONNECT_GRACE_SECONDS}s por si reconecta…")
            pending_disconnect[country] = asyncio.create_task(
                free_country_after_grace(country)
            )

            # Si estábamos en pausa y este país ya había confirmado que
            # quería reanudar, esa confirmación deja de valer: tendrá que
            # reconectar y volver a confirmar, tal como se pidió.
            if paused and country in unpause_votes and unpause_votes[country]:
                unpause_votes[country] = False
                print(f"[⏸] {country} se ha desconectado durante la pausa: "
                      f"su confirmación de reanudar ya no cuenta")
                await broadcast({
                    "type": "unpause_votes_update",
                    "unpause_votes": unpause_votes,
                    "pausers": pausers,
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