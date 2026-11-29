"""Tanques: artillería por turnos para dos jugadores (y público que mira).
El servidor es el que manda: calcula el disparo, el cráter, el daño y el turno.
Los navegadores solo piden «disparar con este ángulo y esta potencia» y dibujan lo que el servidor resuelve.

Local:      python server.py            (abre http://localhost:5000)
En Render:  gunicorn -w 1 --threads 100 server:app
"""
import math
import os
import random
import threading
import time

from flask import Flask, render_template, request
from flask_socketio import SocketIO, emit

app = Flask(__name__)
socketio = SocketIO(app, cors_allowed_origins="*", async_mode="threading")
cerrojo = threading.Lock()  # varios hilos atienden a los jugadores: el estado se toca de a uno

# ---------- Ajustes (tocá acá para cambiar la sensación del juego) ----------
W, H = 800, 450          # tamaño del mundo (px)
V_MAX = 460.0            # velocidad de salida con potencia 100 (px/s)
G = 300.0                # gravedad (px/s²)
VIENTO_MAX = 10          # el viento va de -10 a 10 y cambia en cada turno
K_VIENTO = 6.0           # cuánto empuja cada punto de viento (px/s²)
R_CRATER = 30            # radio del agujero que deja una explosión
PROF_CRATER = 24         # profundidad del cráter en el centro (con forma de cuenco, de bordes suaves)
R_DANO = 60              # distancia máxima a la que una explosión lastima
DANO_MAX = 45            # daño de un impacto directo
VIDA = 100
R_TANQUE = 15            # radio para contar impacto directo contra un tanque
CENTRO_TANQUE = 9        # altura del centro del tanque sobre el suelo
DT = 1 / 120             # paso de la simulación del disparo (s)
CADA = 4                 # se manda un punto de la trayectoria cada 4 pasos
COMB_MAX = 60            # cuánto puede moverse cada tanque por turno (px)
MOV_PASO = 4             # avance por cada orden de movimiento (px)
SUBIDA_MAX = 8           # desnivel máximo que sube en un paso (cuestas más empinadas lo frenan)
DIST_TANQUES = 36        # los tanques no pueden acercarse más que esto
MARGEN = 15              # distancia mínima a los bordes del mapa

asientos = {1: {"token": None, "sid": None, "conectado": False},
            2: {"token": None, "sid": None, "conectado": False}}
juego = {"ultimo": {1: {"ang": 45, "pot": 60}, 2: {"ang": 45, "pot": 60}}}


def altura(x):
    return juego["terreno"][min(W - 1, max(0, int(x)))]


def generar_terreno():
    p1, p2, p3 = (random.uniform(0, 6.28) for _ in range(3))
    return [int(max(70, min(330, 170 + 55 * math.sin(x / 120 + p1) + 30 * math.sin(x / 53 + p2) + 14 * math.sin(x / 21 + p3))))
            for x in range(W)]


def ambos_conectados():
    return asientos[1]["conectado"] and asientos[2]["conectado"]


def nueva_partida():
    juego.update(terreno=generar_terreno(), turno=random.choice([1, 2]),
                 viento=random.randint(-VIENTO_MAX, VIENTO_MAX), ganador=None, bloqueo=0.0, comb=COMB_MAX)
    juego["tanques"] = {1: {"x": random.randint(60, 170), "hp": VIDA},
                        2: {"x": random.randint(W - 170, W - 60), "hp": VIDA}}
    juego["fase"] = "jugando" if ambos_conectados() else "espera"


def publico():
    return {"terreno": juego["terreno"], "turno": juego["turno"], "viento": juego["viento"],
            "fase": juego["fase"], "ganador": juego["ganador"], "ultimo": juego["ultimo"],
            "comb": juego["comb"], "comb_max": COMB_MAX,
            "tanques": {k: {"x": t["x"], "y": altura(t["x"]), "hp": t["hp"]} for k, t in juego["tanques"].items()},
            "conectados": {k: a["conectado"] for k, a in asientos.items()}}


def asiento_de(sid):
    return next((k for k, a in asientos.items() if a["sid"] == sid), 0)


def simular(quien, ang, pot):
    """Vuela el proyectil paso a paso. Devuelve (puntos para animar, tipo de impacto, punto de impacto)."""
    d = 1 if quien == 1 else -1
    th = math.radians(ang)
    t = juego["tanques"][quien]
    x = t["x"] + d * math.cos(th) * 20
    y = altura(t["x"]) + CENTRO_TANQUE + math.sin(th) * 20
    v = pot / 100 * V_MAX
    vx, vy = d * v * math.cos(th), v * math.sin(th)
    ax = juego["viento"] * K_VIENTO
    puntos = [[round(x, 1), round(y, 1)]]
    for i in range(1800):  # hasta 15 s de vuelo
        vx += ax * DT
        vy -= G * DT
        x += vx * DT
        y += vy * DT
        if i % CADA == 0:
            puntos.append([round(x, 1), round(y, 1)])
        for k, tk in juego["tanques"].items():
            if k == quien and i < 30:  # no choca con su propio cañón al salir
                continue
            if math.hypot(x - tk["x"], y - (altura(tk["x"]) + CENTRO_TANQUE)) < R_TANQUE:
                puntos.append([round(x, 1), round(y, 1)])
                return puntos, "tanque", (x, y)
        if 0 <= x < W and y <= altura(x):
            puntos.append([round(x, 1), round(max(y, altura(x)), 1)])
            return puntos, "suelo", (x, altura(x))
        if x < -80 or x > W + 80 or y < -60:
            break
    puntos.append([round(x, 1), round(y, 1)])
    return puntos, "fuera", None


def cavar(cx, cy):
    """Hunde el terreno donde cae la explosión: un cráter en forma de cuenco, con paredes que un tanque puede subir."""
    ter = juego["terreno"]
    for x in range(max(0, int(cx - R_CRATER)), min(W, int(cx + R_CRATER) + 1)):
        dx = x - cx
        if abs(dx) <= R_CRATER:
            fondo = cy - PROF_CRATER * (1 - (dx / R_CRATER) ** 2)
            ter[x] = int(max(20, min(ter[x], fondo)))


@app.route("/")
def inicio():
    return render_template("index.html")


@socketio.on("connect")
def conectar():
    token = (request.args.get("token") or "")[:40]
    with cerrojo:
        k = next((k for k, a in asientos.items() if token and a["token"] == token), 0)  # vuelve a su asiento
        if not k and token:
            k = next((k for k, a in asientos.items() if a["token"] is None), 0)         # o toma uno libre
            if k:
                asientos[k]["token"] = token
        if k:
            asientos[k].update(sid=request.sid, conectado=True)
        if juego["fase"] == "espera" and ambos_conectados():
            juego["fase"] = "jugando"
        emit("rol", {"asiento": k})
        socketio.emit("estado", publico())


@socketio.on("disconnect")
def desconectar():
    with cerrojo:
        for a in asientos.values():
            if a["sid"] == request.sid:  # el asiento se guarda: puede volver con su token
                a["conectado"] = False
        socketio.emit("estado", publico())


@socketio.on("disparar")
def disparar(data):
    with cerrojo:
        k = asiento_de(request.sid)
        if not k or juego["fase"] != "jugando" or juego["turno"] != k:
            return emit("aviso", {"msg": "No es tu turno"})
        if not ambos_conectados() or time.time() < juego["bloqueo"]:
            return emit("aviso", {"msg": "Esperá un momento"})
        try:
            ang = max(5.0, min(85.0, float(data["ang"])))
            pot = max(10.0, min(100.0, float(data["pot"])))
        except (KeyError, TypeError, ValueError):
            return
        juego["ultimo"][k] = {"ang": round(ang), "pot": round(pot)}
        puntos, tipo, imp = simular(k, ang, pot)
        dano = {1: 0, 2: 0}
        if imp:
            for kk, tk in juego["tanques"].items():  # el daño se mide antes de cavar el cráter
                dist = math.hypot(imp[0] - tk["x"], imp[1] - (altura(tk["x"]) + CENTRO_TANQUE))
                if dist < R_DANO:
                    dano[kk] = max(1, round(DANO_MAX * (1 - dist / R_DANO)))
                    tk["hp"] = max(0, tk["hp"] - dano[kk])
            cavar(*imp)
        h1, h2 = juego["tanques"][1]["hp"], juego["tanques"][2]["hp"]
        if h1 <= 0 or h2 <= 0:
            juego.update(fase="fin", ganador=0 if (h1 <= 0 and h2 <= 0) else (2 if h1 <= 0 else 1))
        else:
            juego["turno"] = 3 - k
            juego["viento"] = random.randint(-VIENTO_MAX, VIENTO_MAX)
            juego["comb"] = COMB_MAX  # el que sigue tiene todo su recorrido
        juego["bloqueo"] = time.time() + (len(puntos) * CADA * DT) + 1.5  # lo que dura la animación
        socketio.emit("disparo", {"quien": k, "ang": round(ang), "pot": round(pot), "puntos": puntos, "tipo": tipo,
                                  "impacto": [round(imp[0], 1), round(imp[1], 1)] if imp else None,
                                  "dano": dano, "estado": publico()})


@socketio.on("mover")
def mover(data):
    """Un paso del tanque al que le toca (hasta agotar su recorrido del turno)."""
    with cerrojo:
        k = asiento_de(request.sid)
        if (not k or juego["fase"] != "jugando" or juego["turno"] != k or not ambos_conectados()
                or time.time() < juego["bloqueo"] or juego["comb"] <= 0):
            return
        try:
            d = 1 if float(data["dir"]) > 0 else -1
        except (KeyError, TypeError, ValueError):
            return
        t, otro = juego["tanques"][k], juego["tanques"][3 - k]
        nx = t["x"] + d * MOV_PASO
        if nx < MARGEN or nx > W - MARGEN or abs(nx - otro["x"]) < DIST_TANQUES:
            return
        if altura(nx) - altura(t["x"]) > SUBIDA_MAX:
            atras = t["x"] - d * MOV_PASO  # una cuesta muy empinada frena, salvo que el tanque esté atrapado en un pozo
            if MARGEN <= atras <= W - MARGEN and altura(atras) - altura(t["x"]) <= SUBIDA_MAX:
                return
        t["x"] = nx
        juego["comb"] = max(0, juego["comb"] - MOV_PASO)
        socketio.emit("pos", {"comb": juego["comb"],  # mensaje liviano: solo posiciones, sin reenviar el terreno
                              "tanques": {kk: {"x": tk["x"], "y": altura(tk["x"])} for kk, tk in juego["tanques"].items()}})


@socketio.on("nueva")
def nueva():
    with cerrojo:
        if asiento_de(request.sid) and juego["fase"] == "fin":
            nueva_partida()
            socketio.emit("estado", publico())


@socketio.on("salir")
def salir():
    with cerrojo:
        k = asiento_de(request.sid)
        if k:
            asientos[k].update(token=None, sid=None, conectado=False)
            nueva_partida()
            socketio.emit("estado", publico())


@socketio.on("reiniciar")
def reiniciar():
    """Si el rival se fue y no vuelve, libera su asiento y deja la sala lista para otro jugador."""
    with cerrojo:
        k = asiento_de(request.sid)
        if k and not asientos[3 - k]["conectado"]:
            asientos[3 - k].update(token=None, sid=None, conectado=False)
            nueva_partida()
            socketio.emit("estado", publico())


nueva_partida()

if __name__ == "__main__":
    puerto = int(os.environ.get("PORT", 5000))
    print(f"\n  Abrí http://localhost:{puerto} en dos pestañas o en dos dispositivos de la red\n")
    try:
        socketio.run(app, host="0.0.0.0", port=puerto, allow_unsafe_werkzeug=True)
    except TypeError:  # versiones viejas de Flask-SocketIO no conocen ese parámetro
        socketio.run(app, host="0.0.0.0", port=puerto)
