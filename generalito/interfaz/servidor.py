"""Interfaz local en el navegador: jugar partidas y manejar simulaciones.

Uso:
    uv run generalito            (abre el navegador solo)

Solo escucha en 127.0.0.1: no se puede acceder desde otra compu.
"""

import argparse
import json
import os
import random
import re
import shutil
import subprocess
import sys
import threading
import time
import webbrowser
from collections import OrderedDict
from datetime import datetime
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import psutil

from generalito.historial import PartidaConHistorial, texto_jugada
from generalito.motor import FuenteAzar, JugadaIlegal
from generalito.motor.categorias import NOMBRES, Categoria
from generalito.motor.jugadas import anotar
from generalito.motor.planilla import LIBRE, NOMBRES_COLUMNAS, TACHADA, Columna
from generalito.recursos import ARCHIVO_PARAR, Limites, temperatura_gpu

PAGINA = Path(__file__).with_name("pagina.html")
MAX_PARTIDAS_EN_MEMORIA = 50
TAMANOS_RED = (256, 512, 1024)
MUESTRAS_DEFECTO = 32  # igual que en generalito/agente/pensar.py (no se importa: es pesado)
LAMBDA_GAE_DEFECTO = 0.95  # los mismos valores por defecto que generalito-entrenar
ENTROPIA_DEFECTO = 0.01
PLANILLA = "planilla"  # el entrenamiento principal (METODO en generalito/agente/red_planilla.py)


# --- Partidas interactivas ---


class Mesa:
    """Una partida que se juega desde la página."""

    def __init__(self, id_: str, semilla: int) -> None:
        self.id = id_
        self.semilla = semilla
        self.rng = random.Random(semilla)  # para las jugadas "al azar"
        self.juego = PartidaConHistorial(FuenteAzar(semilla))
        self.lock = threading.Lock()

    def jugar_al_azar(self, hasta: str) -> None:
        self.jugar_con(lambda p: self.rng.choice(p.jugadas_legales()), hasta)

    def jugar_con(self, elegir, hasta: str) -> None:
        """Juega con `elegir(partida) -> jugada` una jugada, el turno o hasta el final."""
        partida = self.juego.partida
        turno = partida.turno
        while not partida.terminada:
            self.juego.aplicar(elegir(partida))
            if hasta == "jugada" or (hasta == "turno" and partida.turno != turno):
                break

    def estado(self) -> dict:
        partida = self.juego.partida
        planilla = partida.planilla

        def celda(columna, categoria):
            v = planilla.valor(columna, categoria)
            return None if v == LIBRE else "X" if v == TACHADA else v

        opciones = []
        if not partida.terminada:
            puntajes = dict(partida.anotaciones_legales())
            for columna in Columna:
                for categoria in planilla.casillas_habilitadas(columna):
                    j_puntaje = anotar(columna, categoria)
                    opciones.append(
                        {
                            "columna": int(columna),
                            "categoria": int(categoria),
                            "puntaje": puntajes.get(j_puntaje),
                            "jugada_puntaje": j_puntaje if j_puntaje in puntajes else None,
                            "jugada_tachar": anotar(columna, categoria, tachar=True),
                        }
                    )
        return {
            "id": self.id,
            "semilla": self.semilla,
            "turno": partida.turno,
            "tiro": partida.tiro,
            "dados": list(partida.dados),
            "servido": partida.ultimo_tiro_servido,
            "terminada": partida.terminada,
            "puede_tirar": not partida.terminada and partida.tiro < 3,
            "total": partida.total(),
            "planilla": {
                "columnas": [NOMBRES_COLUMNAS[c] for c in Columna],
                "categorias": [NOMBRES[c] for c in Categoria],
                "valores": [[celda(col, cat) for col in Columna] for cat in Categoria],
                "bonus": [planilla.bonus(c) for c in Columna],
                "suma_numeros": [planilla.suma_numeros(c) for c in Columna],
                "subtotales": [planilla.subtotal(c) for c in Columna],
            },
            "opciones": opciones,
            "historial": self.juego.turnos,
            "tiros_turno_actual": self.juego.tiros_turno_actual,
        }


class Mesas:
    def __init__(self) -> None:
        self._mesas: OrderedDict[str, Mesa] = OrderedDict()
        self._lock = threading.Lock()
        self._siguiente = 1

    def nueva(self, semilla: int | None) -> Mesa:
        with self._lock:
            if semilla is None:
                semilla = random.randrange(1_000_000)
            mesa = Mesa(str(self._siguiente), semilla)
            self._siguiente += 1
            self._mesas[mesa.id] = mesa
            while len(self._mesas) > MAX_PARTIDAS_EN_MEMORIA:
                self._mesas.popitem(last=False)
            return mesa

    def get(self, id_: str) -> Mesa | None:
        return self._mesas.get(id_)


# --- Simulaciones ---


class Corridas:
    def __init__(self, carpeta: Path) -> None:
        self.carpeta = carpeta
        self.procesos: dict[str, subprocess.Popen] = {}
        self.catalogo: Catalogo | None = None  # lo asigna crear_servidor

    def _corriendo(self, nombre: str, estado: dict | None, ruta: Path) -> bool:
        proceso = self.procesos.get(nombre)
        if proceso is not None:
            return proceso.poll() is None
        # Lanzada desde otra ventana o terminal: se considera viva si se actualizó hace poco
        archivo = ruta / "estado.json"
        recien = archivo.exists() and time.time() - archivo.stat().st_mtime < 30
        return bool(estado) and not estado.get("terminado") and recien

    def listar(self) -> list[dict]:
        if not self.carpeta.exists():
            return []
        resultado = []
        for ruta in sorted(self.carpeta.iterdir(), reverse=True):
            if not ruta.is_dir() or not (ruta / "config.json").exists():
                continue
            config = _leer_json(ruta / "config.json")
            estado = _leer_json(ruta / "estado.json")
            corriendo = self._corriendo(ruta.name, estado, ruta)
            if corriendo:
                situacion = "parando" if (ruta / ARCHIVO_PARAR).exists() else "corriendo"
            elif estado and estado.get("terminado"):
                situacion = "terminada"
            else:
                situacion = "interrumpida"
            resultado.append(
                {"nombre": ruta.name, "config": config, "estado": estado, "situacion": situacion}
            )
        return resultado

    def alguna_corriendo(self) -> bool:
        if any(p.poll() is None for p in self.procesos.values()):
            return True
        return any(c["situacion"] in ("corriendo", "parando") for c in self.listar())

    def _ejecutar(self, nombre: str, provisoria: dict, modulo: str, args: list[str]) -> str:
        if self.alguna_corriendo():
            raise ValueError("Ya hay algo corriendo. Esperá a que termine o paralo.")
        ruta = self.carpeta / nombre
        ruta.mkdir(parents=True, exist_ok=True)
        # Configuración provisoria para que aparezca en la lista enseguida;
        # el programa la reemplaza por la completa al arrancar.
        (ruta / "config.json").write_text(json.dumps(provisoria), encoding="utf-8")
        salida = open(ruta / "salida.log", "w", encoding="utf-8")  # noqa: SIM115
        self.procesos[nombre] = subprocess.Popen(
            [sys.executable, "-m", modulo, "--carpeta", str(ruta), *args],
            stdout=salida,
            stderr=subprocess.STDOUT,
            env=os.environ | {"PYTHONUTF8": "1"},
        )
        return nombre

    def lanzar(self, pedido: dict) -> str:
        partidas = int(pedido.get("partidas", 10_000))
        if not 1 <= partidas <= 100_000_000:
            raise ValueError("La cantidad de partidas tiene que estar entre 1 y 100.000.000")
        d = Limites()
        minutos = float(pedido.get("max_minutos", d.max_minutos))
        provisoria = {
            "programa": "simular",
            "jugador": "azar",
            "limites": {"max_partidas": partidas, "max_minutos": minutos},
        }
        args = [
            "--partidas", str(partidas),
            "--semilla", str(int(pedido.get("semilla", 0))),
            "--registrar-cada", str(int(pedido.get("registrar_cada", 1000))),
            "--max-minutos", str(minutos),
            "--hilos", str(int(pedido.get("hilos", d.hilos_cpu))),
            "--max-cpu", str(float(pedido.get("max_cpu", d.max_cpu_sistema))),
            "--max-ram-mb", str(float(pedido.get("max_ram_mb", d.max_ram_mb))),
            "--max-disco-mb", str(float(pedido.get("max_disco_mb", d.max_disco_mb))),
            "--min-disco-libre-gb",
            str(float(pedido.get("min_disco_libre_gb", d.min_disco_libre_gb))),
        ]  # fmt: skip
        nombre = datetime.now().strftime("%Y%m%d-%H%M%S-simular")
        return self._ejecutar(nombre, provisoria, "generalito.simular", args)

    def aprender_pensando(self, pedido: dict) -> str:
        """Modo "Aprender pensando" (fase 2): solo desde un modelo entrenado."""
        d = Limites()
        minutos = float(pedido.get("minutos", 60))
        if not 0 < minutos <= 7 * 24 * 60:
            raise ValueError("Los minutos tienen que estar entre 1 y una semana")
        clave = pedido.get("desde", "cero")
        if clave == "cero":
            raise ValueError("“Aprender pensando” solo se usa desde un modelo entrenado.")
        desde = str(self.catalogo.ruta(clave))
        partidas = int(pedido.get("partidas_ciclo") or 500)
        if not 10 <= partidas <= 10_000:
            raise ValueError("Las partidas por ciclo van de 10 a 10.000.")
        variedad = pedido.get("variedad")
        variedad = 0.15 if variedad in (None, "") else float(variedad)
        if not 0 <= variedad <= 1:
            raise ValueError("La variedad va de 0 a 1.")
        muestras = muestras_pedidas(pedido)
        alumna = int(pedido.get("alumna_oculta") or 0)
        if alumna not in (0, *TAMANOS_RED):
            raise ValueError("La red alumna tiene que ser de 256, 512 o 1024.")
        args = [
            "--desde", desde,
            "--alumna-oculta", str(alumna),
            "--minutos", str(minutos),
            "--hilos", str(int(pedido.get("hilos", d.hilos_cpu))),
            "--max-cpu", str(float(pedido.get("max_cpu", d.max_cpu_sistema))),
            "--partidas-ciclo", str(partidas),
            "--variedad", str(variedad),
            "--muestras", str(muestras),
        ]  # fmt: skip
        provisoria = {
            "programa": "aprender",
            "jugador": "agente",
            "modo": "aprender_pensando",
            "desde": desde,
            "profesor": desde if alumna else None,
            "alumna_oculta": alumna or None,
            "parametros": {
                "partidas_ciclo": partidas,
                "variedad": variedad,
                "muestras": muestras,
                "alumna_oculta": alumna,
            },
            "limites": {"max_partidas": None, "max_minutos": minutos},
        }
        nombre = datetime.now().strftime("%Y%m%d-%H%M%S-aprender")
        return self._ejecutar(nombre, provisoria, "generalito.agente.aprender", args)

    def entrenar_planilla(self, pedido: dict) -> str:
        """El entrenamiento principal: aprender cuánto vale una planilla."""
        d = Limites()
        minutos = float(pedido.get("minutos", 60))
        hilos = int(pedido.get("hilos", d.hilos_cpu))
        clave = pedido.get("desde", "cero")
        desde = None if clave == "cero" else str(self.catalogo.ruta(clave))
        args = [
            "--minutos", str(minutos),
            "--hilos", str(hilos),
            "--max-cpu", str(float(pedido.get("max_cpu", d.max_cpu_sistema))),
            "--evaluar-cada-min", str(max(1.0, min(10.0, minutos / 10))),
            "--partidas-examen", str(int(pedido.get("partidas_examen", 500))),
        ]  # fmt: skip
        if desde:
            args += ["--desde", desde]
        provisoria = {
            "programa": "entrenar",
            "jugador": "agente",
            "metodo": PLANILLA,
            "desde": desde,
            "parametros": {"hilos": hilos},
            "limites": {"max_partidas": None, "max_minutos": minutos},
        }
        nombre = datetime.now().strftime("%Y%m%d-%H%M%S-planilla")
        return self._ejecutar(nombre, provisoria, "generalito.agente.entrenar_planilla", args)

    def entrenar(self, pedido: dict) -> str:
        minutos = float(pedido.get("minutos", 60))
        if not 0 < minutos <= 7 * 24 * 60:
            raise ValueError("Los minutos tienen que estar entre 1 y una semana")
        modo = pedido.get("modo")
        desde_clave = pedido.get("desde", "cero")
        if desde_clave != "cero":
            es_nuevo = self.catalogo.metodo(desde_clave) == PLANILLA
            if es_nuevo and modo != PLANILLA:
                raise ValueError("Ese modelo solo puede seguir con el entrenamiento nuevo.")
            if modo == PLANILLA and not es_nuevo:
                raise ValueError(
                    "Los modelos anteriores no se pueden seguir con el entrenamiento nuevo:"
                    " empezá de cero."
                )
        if modo == PLANILLA:
            return self.entrenar_planilla(pedido)
        if modo == "aprender":
            return self.aprender_pensando(pedido)
        d = Limites()
        lambda_gae = pedido.get("lambda_gae")
        lambda_gae = LAMBDA_GAE_DEFECTO if lambda_gae in (None, "") else float(lambda_gae)
        if not 0.5 <= lambda_gae <= 1.0:
            raise ValueError("El horizonte (lambda-gae) tiene que estar entre 0.5 y 1")
        entropia = pedido.get("entropia")
        entropia = ENTROPIA_DEFECTO if entropia in (None, "") else float(entropia)
        if not 0.0 <= entropia <= 0.2:
            raise ValueError("La exploración (entropía) tiene que estar entre 0 y 0.2")
        pista = pedido.get("pista") or {}
        pista_bonus, pista_fin = 0.0, 50.0
        if pista.get("activa"):
            pista_bonus = float(pista.get("peso", 0.5))
            pista_fin = float(pista.get("fin_pct", 50))
            if not 0 < pista_bonus <= 2:
                raise ValueError("El peso inicial de la pista tiene que estar entre 0 y 2")
            if not 0 < pista_fin <= 100:
                raise ValueError("El porcentaje en que se apaga la pista va de 1 a 100")
        args = [
            "--minutos", str(minutos),
            "--hilos", str(int(pedido.get("hilos", d.hilos_cpu))),
            "--max-cpu", str(float(pedido.get("max_cpu", d.max_cpu_sistema))),
            # unos 6 exámenes por entrenamiento, entre cada 2 y cada 10 minutos
            "--evaluar-cada-min", str(max(2.0, min(10.0, minutos / 6))),
            "--lambda-gae", str(lambda_gae),
            "--entropia", str(entropia),
            "--pista-bonus", str(pista_bonus),
            "--pista-fin", str(pista_fin),
        ]  # fmt: skip
        desde = None
        clave = pedido.get("desde", "cero")
        oculta = None  # si sigue un modelo, usa el tamaño de ese modelo
        if clave != "cero":
            desde = str(self.catalogo.ruta(clave))
            args += ["--desde", desde]
        else:
            oculta = int(pedido.get("oculta") or TAMANOS_RED[0])
            if oculta not in TAMANOS_RED:
                raise ValueError("El tamaño de la red tiene que ser 256, 512 o 1024")
            args += ["--oculta", str(oculta)]
        objetivo = pedido.get("objetivo") or {}
        objetivo_tipo = objetivo.get("tipo", "puntaje")
        umbral = premio = None
        if objetivo_tipo == "mixto":
            umbral = int(float(objetivo.get("umbral") or 950))
            premio = float(objetivo.get("premio") or 100)
            if not 1 <= umbral <= 1704:
                raise ValueError("X tiene que estar entre 1 y 1704 puntos.")
            if not 0 < premio <= 1000:
                raise ValueError("El premio P tiene que estar entre 1 y 1000 puntos.")
            premio = int(premio) if premio.is_integer() else premio
            args += ["--objetivo", "mixto", "--umbral", str(umbral), "--premio", str(premio)]
        elif objetivo_tipo == "superar":
            if desde is None:
                raise ValueError(
                    "El objetivo 'Superar X puntos' solo se usa siguiendo un modelo entrenado."
                )
            if pista_bonus > 0:
                raise ValueError("La pista del Bonus no se combina con 'Superar X puntos'.")
            umbral = int(float(objetivo.get("umbral") or 950))
            if not 1 <= umbral <= 1704:
                raise ValueError("X tiene que estar entre 1 y 1704 puntos.")
            args += ["--objetivo", "superar", "--umbral", str(umbral)]
        elif objetivo_tipo != "puntaje":
            raise ValueError("Objetivo desconocido.")
        examen_pensando = int(pedido.get("examen_pensando") or 0)
        if not 0 <= examen_pensando <= 500:
            raise ValueError("El examen pensando va de 0 a 500 partidas.")
        if examen_pensando:
            args += ["--examen-pensando", str(examen_pensando)]
        calentamiento = pedido.get("calentamiento")
        calentamiento = 5.0 if calentamiento in (None, "") else float(calentamiento)
        if not 0 <= calentamiento <= 50:
            raise ValueError("El calentamiento tiene que estar entre 0% y 50%.")
        if desde is not None:  # solo se usa si el objetivo cambia respecto del modelo
            args += ["--calentamiento", str(calentamiento)]
        provisoria = {
            "programa": "entrenar",
            "jugador": "agente",
            "desde": desde,
            "objetivo": {
                "tipo": objetivo_tipo,
                **({"umbral": umbral} if umbral else {}),
                **({"premio": premio} if premio else {}),
            },
            "parametros": {
                "lambda_gae": lambda_gae,
                "entropia": entropia,
                "pista_bonus": pista_bonus,
                "pista_fin": pista_fin,
                "oculta": oculta,
                "calentamiento": calentamiento if desde is not None else None,
                "examen_pensando": examen_pensando,
            },
            "limites": {"max_partidas": None, "max_minutos": minutos},
        }
        nombre = datetime.now().strftime("%Y%m%d-%H%M%S-entrenar")
        return self._ejecutar(nombre, provisoria, "generalito.agente.entrenar", args)

    def analizar(self, pedido: dict) -> str:
        """Análisis de un modelo, o comparación de dos (pedido: tipo y claves de modelos)."""
        tipo = pedido.get("tipo")
        claves = list(pedido.get("modelos") or [])
        if tipo not in ("analizar", "comparar") or len(claves) != (1 if tipo == "analizar" else 2):
            raise ValueError("Elegí un modelo para analizar, o dos para comparar.")
        pensar = [bool(x) for x in (pedido.get("pensar") or [])]
        pensar += [False] * (len(claves) - len(pensar))
        if tipo == "comparar" and claves[0] == claves[1] and pensar[0] == pensar[1]:
            raise ValueError("Elegí dos modelos distintos (o el mismo, pensando y sin pensar).")
        modelos = [self.catalogo.buscar(c) for c in claves]
        # Los modelos nuevos ya calculan el turno exacto: "pensar" no les cambia nada
        nuevos = [self.catalogo.metodo(c) == PLANILLA for c in claves]
        if tipo == "comparar" and claves[0] == claves[1] and nuevos[0]:
            raise ValueError("Ese modelo siempre calcula el turno: elegí otro para comparar.")
        pensar = [p and not n for p, n in zip(pensar, nuevos, strict=True)]
        examen = bool(pedido.get("examen"))
        # Pensar es mucho más lento: por defecto, menos partidas
        defecto = 500 if examen or any(pensar) else 2000
        partidas = min(20_000, max(10, int(pedido.get("partidas") or defecto)))
        muestras = muestras_pedidas(pedido)
        d = Limites()
        args = [tipo, "--partidas", str(partidas), "--muestras", str(muestras)]
        args += ["--hilos", str(int(pedido.get("hilos", d.hilos_cpu)))]
        args += ["--max-cpu", str(float(pedido.get("max_cpu", d.max_cpu_sistema)))]
        if examen:
            args.append("--examen")
        nombres = []
        for m, piensa in zip(modelos, pensar, strict=True):
            nombre = m["nombre"] + (" pensando" if piensa else "")
            nombres.append(nombre)
            args += [
                "--modelo",
                m["ruta"],
                "--nombre",
                nombre,
                "--pensar",
                "si" if piensa else "no",
            ]
        provisoria = {
            "programa": tipo,
            "jugador": " vs ".join(nombres),
            "nombres": nombres,
            "pensar": pensar,
            "muestras": muestras,
            "examen": examen,
            "limites": {"max_partidas": None, "max_minutos": 30},
        }
        nombre = datetime.now().strftime(f"%Y%m%d-%H%M%S-{tipo}")
        return self._ejecutar(nombre, provisoria, "generalito.analisis", args)

    def ultimo_entrenado(self) -> dict | None:
        """El mejor examen del entrenamiento más nuevo que ya tenga un modelo."""
        if not self.carpeta.exists():
            return None
        for ruta in sorted(self.carpeta.iterdir(), reverse=True):
            modelo = ruta / "mejor.pt"
            if not modelo.exists():
                modelo = ruta / "modelo.pt"
            if not modelo.exists():
                continue
            estado = _leer_json(ruta / "estado.json") or {}
            evaluaciones = estado.get("evaluaciones") or [{}]
            # El examen del modelo guardado como mejor.pt (en entrenamientos viejos, el de
            # mejor promedio: entonces era el criterio)
            marcados = [e for e in evaluaciones if e.get("mejor")]
            if marcados:
                mejor = marcados[-1]
            else:
                mejor = max(evaluaciones, key=lambda e: e.get("promedio", -1))
            return {
                "clave": "ultimo",
                "nombre": "Último entrenado",
                "ruta": str(modelo),
                "promedio": mejor.get("promedio"),
                "partidas": mejor.get("partidas"),
                "supera_950_pct": mejor.get("supera_950_pct"),
                "corrida": ruta.name,
                "entrenamiento": estado.get("entrenamiento"),
            }
        return None

    def parar(self, nombre: str) -> None:
        ruta = self.carpeta / nombre
        if not (ruta / "config.json").exists():
            raise ValueError(f"No existe {nombre}")
        (ruta / ARCHIVO_PARAR).touch()


def _leer_json(ruta: Path) -> dict | None:
    try:
        return json.loads(ruta.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None  # todavía no existe o se está escribiendo


def estado_sistema(carpeta: Path) -> dict:
    memoria = psutil.virtual_memory()
    carpeta.mkdir(parents=True, exist_ok=True)
    return {
        "cpu_pct": psutil.cpu_percent(),
        "nucleos": os.cpu_count(),
        "ram_usada_gb": round(memoria.used / 2**30, 1),
        "ram_total_gb": round(memoria.total / 2**30, 1),
        "disco_libre_gb": round(shutil.disk_usage(carpeta).free / 2**30, 1),
        "temperatura_gpu": temperatura_gpu(),
        "defectos": Limites().como_dict(),
    }


# --- Modelos ---

NOMBRE_VALIDO = re.compile(r"^[\w .\-]{1,40}$")


class Catalogo:
    """Modelos con nombre (carpeta modelos/) más el último entrenado."""

    def __init__(self, carpeta: Path, corridas: Corridas) -> None:
        self.carpeta = carpeta
        self.corridas = corridas
        self.activo = "ultimo"  # el que juega y sugiere en la pestaña Jugar
        self._cache: dict = {}

    def guardados(self) -> list[dict]:
        if not self.carpeta.exists():
            return []
        lista = []
        for meta in sorted(self.carpeta.glob("*.json")):
            datos = _leer_json(meta)
            if datos and (self.carpeta / f"{meta.stem}.pt").exists():
                lista.append({**datos, "clave": meta.stem, "ruta": str(meta.with_suffix(".pt"))})
        return sorted(lista, key=lambda m: m.get("fecha", ""), reverse=True)

    def lista(self) -> list[dict]:
        ultimo = self.corridas.ultimo_entrenado()
        return ([ultimo] if ultimo else []) + self.guardados()

    def buscar(self, clave: str) -> dict:
        for modelo in self.lista():
            if modelo["clave"] == clave:
                return modelo
        raise ValueError("Ese modelo no existe (o todavía no hay ninguno entrenado).")

    def ruta(self, clave: str) -> Path:
        return Path(self.buscar(clave)["ruta"])

    def metodo(self, clave: str) -> str | None:
        """ "planilla" si es del entrenamiento nuevo; None si es de los anteriores."""
        return (self.buscar(clave).get("entrenamiento") or {}).get("metodo")

    def guardar(self, nombre: str) -> dict:
        nombre = nombre.strip()
        if not NOMBRE_VALIDO.match(nombre) or nombre == "ultimo":
            raise ValueError("Usá un nombre corto, con letras, números, espacios, - o _.")
        if (self.carpeta / f"{nombre}.pt").exists():
            raise ValueError(f"Ya existe un modelo llamado {nombre}.")
        ultimo = self.corridas.ultimo_entrenado()
        if ultimo is None:
            raise ValueError("Todavía no hay ningún modelo entrenado para guardar.")
        self.carpeta.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ultimo["ruta"], self.carpeta / f"{nombre}.pt")
        corrida = self.corridas.carpeta / ultimo["corrida"]
        estado = _leer_json(corrida / "estado.json") or {}
        meta = {
            "nombre": nombre,
            "promedio": ultimo["promedio"],
            "partidas": ultimo["partidas"],
            "supera_950_pct": ultimo.get("supera_950_pct"),
            "fecha": datetime.now().isoformat(timespec="seconds"),
            "origen": ultimo["corrida"],
            # cómo se entrenó (el último entrenamiento) y las pistas de todo su linaje
            "entrenamiento": {
                **estado.get("entrenamiento", {}),
                "pista": {
                    k: v for k, v in (estado.get("pista") or {}).items() if k != "peso_actual"
                }
                or None,
            },
            "pistas": estado.get("pistas", []),
        }
        (self.carpeta / f"{nombre}.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
        return meta

    def elegir_activo(self, clave: str) -> None:
        self.buscar(clave)
        self.activo = clave

    def clave_activa(self) -> str | None:
        """El modelo elegido; si ya no está (o no hay entrenamientos propios), el primero."""
        claves = [m["clave"] for m in self.lista()]
        return self.activo if self.activo in claves else (claves or [None])[0]

    def calcula_siempre(self) -> bool:
        """Los modelos nuevos resuelven el turno exacto en cada jugada: no tienen "sin pensar"."""
        clave = self.clave_activa()
        return clave is not None and self.metodo(clave) == PLANILLA

    def red_activa(self):
        """La red del modelo activo (PyTorch se importa recién acá: la página abre rápido).
        Si es de los nuevos, devuelve directamente el jugador."""
        modelo = self.buscar(self.clave_activa() or "ultimo")
        ruta = Path(modelo["ruta"])
        clave = (str(ruta), ruta.stat().st_mtime)
        if self._cache.get("clave") != clave:
            if (modelo.get("entrenamiento") or {}).get("metodo") == PLANILLA:
                from generalito.agente.red_planilla import JugadorPlanilla

                red, metricas = JugadorPlanilla.desde(ruta), {}
            else:
                from generalito.agente.red import cargar_snapshot

                red, metricas = cargar_snapshot(ruta)
            self._cache.clear()
            self._cache.update(clave=clave, red=red, metricas=metricas, nombre=modelo["nombre"])
        return self._cache["red"]

    def pensador_activo(self, muestras: int = MUESTRAS_DEFECTO):
        """El modelo activo, pero pensando el turno (ver generalito/agente/pensar.py)."""
        red = self.red_activa()
        if self.calcula_siempre():
            return red
        clave = ("pensador", muestras)
        if clave not in self._cache:
            from generalito.agente.pensar import Pensador

            objetivo = (self._cache.get("metricas") or {}).get("entrenamiento", {}).get("objetivo")
            self._cache[clave] = Pensador(red, objetivo, muestras=muestras)
        return self._cache[clave]

    def resumen(self) -> dict:
        return {"modelos": self.lista(), "activo": self.clave_activa() or "ultimo"}


def _elegir(red, partida) -> int:
    from generalito.agente.red import elegir

    return elegir(red, partida)


def muestras_pedidas(pedido: dict) -> int:
    """Tiradas que imagina al pensar: 32 al azar, o 0 = las 252 con su probabilidad exacta."""
    muestras = pedido.get("muestras")
    muestras = MUESTRAS_DEFECTO if muestras in (None, "") else int(muestras)
    if muestras not in (0, MUESTRAS_DEFECTO):
        raise ValueError("Las tiradas al pensar son 32 al azar o todas las 252.")
    return muestras


def sugerencia(
    mesa: Mesa, catalogo: Catalogo, pensar: bool = False, muestras: int = MUESTRAS_DEFECTO
) -> dict:
    partida = mesa.juego.partida
    if not catalogo.lista():
        return {"opciones": []}
    if partida.terminada:
        return {"modelo": catalogo.clave_activa(), "opciones": []}
    exacto = catalogo.calcula_siempre()
    if pensar or exacto:
        pensador = catalogo.pensador_activo(muestras)
        inicio = time.perf_counter()
        opciones = pensador.opciones(partida)[:3]
        unidad = "%" if pensador.objetivo.get("tipo") == "superar" else "pts"
        return {
            "modelo": catalogo.clave_activa(),
            "pensando": True,
            "exacto": exacto,
            "segundos": round(time.perf_counter() - inicio, 2),
            "unidad": unidad,
            "opciones": [
                {
                    "jugada": j,
                    "texto": texto_jugada(partida, j),
                    "valor": round(pensador.en_puntos(partida, v), 1),
                }
                for j, v in opciones
            ],
        }
    from generalito.agente.red import probabilidades

    probs = probabilidades(catalogo.red_activa(), partida)
    mejores = sorted(range(len(probs)), key=lambda j: -probs[j])[:3]
    return {
        "modelo": catalogo.clave_activa(),
        "opciones": [
            {"jugada": j, "texto": texto_jugada(partida, j), "prob": round(float(probs[j]), 3)}
            for j in mejores
            if probs[j] > 0.001
        ],
    }


# --- HTTP ---


def crear_servidor(
    puerto: int, carpeta_corridas: Path, carpeta_modelos: Path | None = None
) -> ThreadingHTTPServer:
    mesas = Mesas()
    corridas = Corridas(carpeta_corridas)
    catalogo = Catalogo(carpeta_modelos or carpeta_corridas.parent / "modelos", corridas)
    corridas.catalogo = catalogo

    class Manejador(BaseHTTPRequestHandler):
        def log_message(self, *args) -> None:  # silencio en la terminal
            pass

        def _responder(self, datos, codigo=HTTPStatus.OK) -> None:
            cuerpo = json.dumps(datos).encode("utf-8")
            self.send_response(codigo)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(cuerpo)))
            self.end_headers()
            self.wfile.write(cuerpo)

        def _error(self, mensaje: str, codigo=HTTPStatus.BAD_REQUEST) -> None:
            self._responder({"error": mensaje}, codigo)

        def _cuerpo(self) -> dict:
            largo = int(self.headers.get("Content-Length") or 0)
            if not largo:
                return {}
            return json.loads(self.rfile.read(largo).decode("utf-8"))

        def _mesa(self, id_: str) -> Mesa | None:
            mesa = mesas.get(id_)
            if mesa is None:
                self._error("Esa partida ya no existe. Empezá una nueva.", HTTPStatus.NOT_FOUND)
            return mesa

        def do_GET(self) -> None:
            partes = self.path.split("?")[0].strip("/").split("/")
            if partes == [""]:
                cuerpo = PAGINA.read_bytes()
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(cuerpo)))
                self.end_headers()
                self.wfile.write(cuerpo)
            elif partes == ["api", "sistema"]:
                self._responder(estado_sistema(carpeta_corridas))
            elif partes == ["api", "corridas"]:
                self._responder(corridas.listar())
            elif partes == ["api", "modelos"]:
                self._responder(catalogo.resumen())
            elif (
                len(partes) == 4 and partes[:2] == ["api", "partidas"] and partes[3] == "sugerencia"
            ):
                if mesa := self._mesa(partes[2]):
                    with mesa.lock:
                        consulta = parse_qs(urlsplit(self.path).query)
                        pensar = consulta.get("pensar") == ["1"]
                        muestras = muestras_pedidas({"muestras": consulta.get("muestras", [""])[0]})
                        self._responder(sugerencia(mesa, catalogo, pensar, muestras))
            elif len(partes) == 3 and partes[:2] == ["api", "partidas"]:
                if mesa := self._mesa(partes[2]):
                    self._responder(mesa.estado())
            else:
                self._error("No encontrado", HTTPStatus.NOT_FOUND)

        def do_POST(self) -> None:
            partes = self.path.split("?")[0].strip("/").split("/")
            try:
                pedido = self._cuerpo()
                if partes == ["api", "partidas"]:
                    semilla = pedido.get("semilla")
                    mesa = mesas.nueva(None if semilla in (None, "") else int(semilla))
                    self._responder(mesa.estado())
                elif len(partes) == 4 and partes[:2] == ["api", "partidas"]:
                    if not (mesa := self._mesa(partes[2])):
                        return
                    with mesa.lock:
                        if partes[3] == "jugada":
                            mesa.juego.aplicar(int(pedido["jugada"]))
                        elif partes[3] == "azar":
                            mesa.jugar_al_azar(pedido.get("hasta", "jugada"))
                        elif partes[3] == "modelo":
                            if pedido.get("pensar") or catalogo.calcula_siempre():
                                pensador = catalogo.pensador_activo(muestras_pedidas(pedido))
                                elegir = pensador.elegir
                            else:
                                red = catalogo.red_activa()

                                def elegir(p, red=red):
                                    return _elegir(red, p)

                            mesa.jugar_con(elegir, pedido.get("hasta", "jugada"))
                        else:
                            return self._error("Acción desconocida", HTTPStatus.NOT_FOUND)
                        self._responder(mesa.estado())
                elif partes == ["api", "corridas"]:
                    self._responder({"nombre": corridas.lanzar(pedido)})
                elif partes == ["api", "modelos"]:
                    self._responder(catalogo.guardar(str(pedido.get("nombre", ""))))
                elif partes == ["api", "modelos", "activo"]:
                    catalogo.elegir_activo(str(pedido.get("clave", "ultimo")))
                    self._responder(catalogo.resumen())
                elif partes == ["api", "analisis"]:
                    self._responder({"nombre": corridas.analizar(pedido)})
                elif partes == ["api", "entrenamientos"]:
                    self._responder({"nombre": corridas.entrenar(pedido)})
                elif (
                    len(partes) == 4 and partes[:2] == ["api", "corridas"] and partes[3] == "parar"
                ):
                    corridas.parar(partes[2])
                    self._responder({"ok": True})
                else:
                    self._error("No encontrado", HTTPStatus.NOT_FOUND)
            except JugadaIlegal as error:
                self._error(f"Jugada no permitida: {error}")
            except (ValueError, KeyError, json.JSONDecodeError) as error:
                self._error(str(error))

    servidor = ThreadingHTTPServer(("127.0.0.1", puerto), Manejador)
    servidor.corridas = corridas  # para los tests
    return servidor


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--puerto", type=int, default=8765)
    p.add_argument("--carpeta", type=Path, default=Path("corridas"))
    p.add_argument("--modelos", type=Path, default=Path("modelos"), help="modelos con nombre")
    p.add_argument("--no-abrir", action="store_true", help="no abrir el navegador")
    args = p.parse_args(argv)

    servidor = crear_servidor(args.puerto, args.carpeta, args.modelos)
    url = f"http://127.0.0.1:{args.puerto}/"
    print(f"generalito está abierto en {url}")
    print("Dejá esta ventana abierta mientras lo usás. Para cerrarlo: Ctrl+C o cerrar la ventana.")
    if not args.no_abrir:
        threading.Timer(0.5, webbrowser.open, args=(url,)).start()
    try:
        servidor.serve_forever()
    except KeyboardInterrupt:
        print("\nCerrado.")
    finally:
        servidor.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
