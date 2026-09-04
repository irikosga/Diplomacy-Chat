# Diplomacy Chat

Servidor de chat local para partidas de [Diplomacy](https://en.wikipedia.org/wiki/Diplomacy_(game)) en persona. Cada jugador se conecta desde su móvil u ordenador a la misma red y puede enviar mensajes públicos (prensa) o privados/de grupo a las demás potencias, tal como se negocia en el juego.

## Características

- 7 potencias clásicas: Inglaterra, Francia, Alemania, Austria, Italia, Rusia y Turquía.
- Canal público ("Prensa Pública") visible para todos los conectados.
- Conversaciones privadas y de grupo entre potencias.
- Historial de mensajes por conversación, filtrado según lo que cada país puede ver.
- Reconexión automática si se pierde la conexión.
- Interfaz web responsive pensada para móvil (sin necesidad de instalar nada).
- Endpoint para reiniciar el historial al empezar una partida nueva.

## Requisitos

- Python 3.9+
- Dependencias listadas en `requirements.txt`

## Instalación

```bash
pip install -r requirements.txt
```

## Uso

```bash
python server.py
```

El servidor imprime dos direcciones al arrancar:

- **Local**: `http://localhost:8000` (para probar en la misma máquina)
- **Red local**: `http://<tu-ip>:8000` (compártela con el resto de jugadores conectados al mismo WiFi/hotspot)

Cada jugador abre esa dirección en su navegador, elige su país y empieza a chatear.

Puedes cambiar el puerto con la variable de entorno `PORT`:

```bash
PORT=9000 python server.py
```

## Endpoints

| Método | Ruta      | Descripción                                  |
|--------|-----------|-----------------------------------------------|
| GET    | `/`       | Sirve la interfaz web.                        |
| GET    | `/status` | Devuelve qué países están conectados.         |
| POST   | `/reset`  | Borra el historial de mensajes (nueva partida).|
| WS     | `/ws`     | Canal WebSocket para unirse y enviar mensajes. |

## Notas

- El estado (conexiones e historial) es en memoria y se pierde al reiniciar el servidor — perfecto para partidas de una sesión.
- Pensado para redes de confianza (LAN/hotspot local); no incluye autenticación.
