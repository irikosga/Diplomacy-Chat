# Diplomacy Chat

Servidor de chat local para partidas de [Diplomacy](https://en.wikipedia.org/wiki/Diplomacy_(game)) en persona. Cada jugador se conecta desde su móvil u ordenador a la misma red y puede enviar mensajes públicos (prensa) o privados/de grupo a las demás potencias, tal como se negocia en el juego.

## Características

- 7 potencias clásicas: Inglaterra, Francia, Alemania, Austria, Italia, Rusia y Turquía.
- **Interfaz en 4 idiomas** (inglés, español, euskera y alemán): lo primero que ve cada jugador al abrir la app es una pantalla para elegir su idioma; a partir de ahí toda la interfaz (incluidos los avisos y mensajes del servidor) se muestra en ese idioma. Cada dispositivo recuerda su elección para la próxima vez.
- Canal público ("Prensa Pública") visible para todos los conectados.
- Conversaciones privadas y de grupo entre potencias.
- Historial de mensajes por conversación, filtrado según lo que cada país puede ver.
- Reconexión automática si se pierde la conexión.
- Interfaz web responsive pensada para móvil (sin necesidad de instalar nada).
- Endpoint para reiniciar la partida por completo (historial, votos y asientos) para jugar otra vez, eligiendo país de nuevo.
- Flujo completo de una partida:
  - **Sala de espera** (pantalla bloqueada hasta que empieza la partida): no se puede escribir ningún mensaje ni ver conversaciones hasta que *todos* los jugadores conectados en ese momento se marcan como listos con el botón grande "Pulsa cuando estés listo".
  - **Cuestionario previo a la partida** (en la misma sala de espera), con dos preguntas que necesitan unanimidad de los 7 países para activarse (si no, se queda en la opción por defecto, más conservadora):
    - **¿Revelar el historial al terminar?** — por defecto NO; si los 7 países votan que sí, al acabar la partida se revelan todos los mensajes privados de todo el mundo. Si no hay unanimidad, se borra todo.
    - **¿Tablas por bandas o botón único?** — por defecto un solo botón genérico de "tablas"; si los 7 votan que sí, el voto de final de partida ofrece botones separados para tablas de 2 hasta N-1 bandas concretas (N = número de jugadores que hay en la partida al empezar) en lugar de uno solo.
  - **Final de partida**: cada país puede votar victoria en solitario (por defecto), tablas o rendirse. La partida termina en cuanto solo quede un país sin rendirse (gana en solitario) o todos los países que sigan en juego coinciden en el mismo voto de tablas (empate a X bandas). Un país que se desconecta y no vuelve dentro del margen de reconexión cuenta automáticamente como rendido, para que el resto no se quede bloqueado (salvo que la partida esté en pausa, ver más abajo).
  - **Confirmación antes de terminar**: en cuanto se cumplen las condiciones para acabar (victoria en solitario o tablas), no se termina la partida directamente — se avisa a los países implicados y hace falta que confirmen. Si alguno dice que prefiere seguir jugando, no se cancela sin más: se le invita a cambiar su voto de final de partida, y el aviso se le vuelve a mostrar a todo el mundo una y otra vez mientras las condiciones para terminar se sigan cumpliendo y nadie cambie su voto.
  - **Pausa de la partida**: si pasa algo (se corta la conexión, hay que parar un rato…), los países que sigan en juego pueden votar pausarla; hace falta que *todos* los supervivientes estén de acuerdo para que se active. Mientras está en pausa no se puede enviar ningún mensaje ni votar el final de la partida, y nadie cuenta como rendido aunque se le agote el margen de reconexión. Para reanudarla, todos los que acordaron la pausa deben volver a conectarse y confirmar que quieren seguir — si alguno se desconecta de nuevo tras confirmar, su confirmación deja de contar hasta que vuelva.
  - **Pantalla de fin de partida**: en cuanto termina, todo el mundo ve una pantalla dedicada con el resultado (quién ganó, o quiénes empataron a cuántas bandas) y si se reveló o se borró el historial, con botones para pasar a ver las conversaciones o empezar una partida nueva.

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
| GET    | `/status` | Devuelve qué países están conectados y el estado de la partida (listos, votos, revelar historial). |
| POST   | `/reset`  | Borra el historial, libera todos los asientos y reinicia la partida (nueva partida, elige país de nuevo). |
| WS     | `/ws`     | Canal WebSocket para unirse y enviar mensajes. |

## Notas

- El estado (conexiones e historial) es en memoria y se pierde al reiniciar el servidor — perfecto para partidas de una sesión.
- Pensado para redes de confianza (LAN/hotspot local); no incluye autenticación.
- Si el móvil de un jugador bloquea la pantalla, el WebSocket puede cortarse: el cliente reconecta automáticamente (al instante si detecta que la pestaña vuelve a primer plano, o en unos segundos si no), y el servidor reserva su país durante 1600s antes de darlo por libre, así no se pierde el sitio ni el historial. Mientras la partida está abierta en la pestaña, también se pide un "wake lock" para evitar que la pantalla se bloquee sola.
