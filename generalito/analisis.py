"""Qué aprendió un modelo y en qué se diferencia de otro. Solo estadísticas de partidas.

El modelo juega partidas de examen (dados reservados, sin azar) y se cuenta
cada decisión. Nada de esto se usa para entrenar.

Uso:
    uv run python -m generalito.analisis analizar --modelo modelos/modelo-v1.pt
    uv run python -m generalito.analisis comparar --modelo a.pt --modelo b.pt
    uv run python -m generalito.analisis comparar --modelo a.pt --modelo a.pt \
        --pensar no --pensar si --examen --partidas 500     # examen: sin pensar vs pensando

Con --pensar si, ese modelo "piensa el turno" (generalito/agente/pensar.py): mucho
más lento, así que juega en varios procesos (--hilos).
"""

import argparse
import itertools
import json
import statistics
from collections import Counter
from datetime import datetime
from pathlib import Path

from generalito.recursos import Guardian, Limites, aplicar_limites_proceso

SEMILLA_ANALISIS = 7_777  # distinta de la del examen del entrenamiento
ANCHO_HISTOGRAMA = 25
MAX_EJEMPLOS = 15


def _argumentos(argv):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    p.add_argument("tipo", choices=["analizar", "comparar"])
    p.add_argument("--modelo", type=Path, action="append", required=True)
    p.add_argument("--nombre", action="append", default=[], help="nombre para mostrar")
    p.add_argument("--partidas", type=int, default=2000)
    p.add_argument(
        "--pensar",
        action="append",
        choices=["si", "no"],
        default=[],
        help="por cada --modelo, si piensa el turno (por defecto no)",
    )
    p.add_argument("--muestras", type=int, default=32, help="tiradas para promediar al pensar")
    p.add_argument("--examen", action="store_true", help="usar las partidas fijas del examen")
    p.add_argument("--hilos", type=int, default=Limites().hilos_cpu, help="núcleos al pensar")
    p.add_argument(
        "--costumbres",
        type=int,
        default=None,
        help="partidas para medir cada costumbre (por defecto, 300 como mucho; 0 = no medir)",
    )
    p.add_argument("--carpeta", type=Path, default=None)
    p.add_argument("--max-minutos", type=float, default=30)
    p.add_argument("--max-cpu", type=float, default=Limites().max_cpu_sistema)
    return p.parse_args(argv)


def _histograma(totales: list[int]) -> dict:
    conteos = Counter(t // ANCHO_HISTOGRAMA * ANCHO_HISTOGRAMA for t in totales)
    return {"ancho": ANCHO_HISTOGRAMA, "conteos": dict(sorted(conteos.items()))}


def main(argv: list[str] | None = None) -> int:
    args = _argumentos(argv)
    if args.tipo == "comparar" and len(args.modelo) != 2:
        raise SystemExit("Para comparar hacen falta dos --modelo")
    pensar = [p == "si" for p in args.pensar] + [False] * (len(args.modelo) - len(args.pensar))
    limites = Limites(
        max_minutos=args.max_minutos,
        hilos_cpu=max(1, args.hilos) if any(pensar) else 1,
        max_cpu_sistema=args.max_cpu,
    )
    aplicar_limites_proceso(limites)

    import numpy as np
    import torch

    from generalito.agente.codificacion import TAMANO_ESTADO, codificar
    from generalito.agente.red import cargar_snapshot
    from generalito.agente.red_planilla import JugadorPlanilla, es_de_planilla
    from generalito.motor import CANTIDAD_JUGADAS, FuenteReservada, Partida
    from generalito.motor.categorias import NOMBRES, Categoria
    from generalito.motor.jugadas import Anotar, decodificar
    from generalito.motor.planilla import NOMBRES_COLUMNAS, Columna, Planilla

    # Los modelos nuevos resuelven el turno siempre: "pensar" es solo de los anteriores
    nuevos = [es_de_planilla(m) for m in args.modelo]
    pensar = [p and not nuevo for p, nuevo in zip(pensar, nuevos, strict=True)]
    torch.set_num_threads(max(1, args.hilos) if any(nuevos) else 1)
    nombres = args.nombre + [m.stem for m in args.modelo[len(args.nombre) :]]
    carpeta = args.carpeta or Path("corridas") / datetime.now().strftime(
        f"%Y%m%d-%H%M%S-{args.tipo}"
    )
    carpeta.mkdir(parents=True, exist_ok=True)
    config = {
        "programa": args.tipo,
        "jugador": " vs ".join(nombres),
        "modelos": [str(m) for m in args.modelo],
        "nombres": nombres,
        "pensar": pensar,
        "muestras": args.muestras,
        "examen": args.examen,
        "partidas": args.partidas,
        "limites": limites.como_dict(),
    }
    (carpeta / "config.json").write_text(json.dumps(config, indent=2), encoding="utf-8")
    cargados = [
        (JugadorPlanilla.desde(m), None) if nuevo else cargar_snapshot(m)
        for m, nuevo in zip(args.modelo, nuevos, strict=True)
    ]
    # Umbrales a informar: 950 siempre, más el X de cada modelo entrenado para superarlo
    from generalito.evaluar import SEMILLA_EVALUACION, UMBRAL_REFERENCIA, porcentaje_que_supera

    semilla = SEMILLA_EVALUACION if args.examen else SEMILLA_ANALISIS

    umbrales = [UMBRAL_REFERENCIA]
    for _, metricas in cargados:
        objetivo = (metricas or {}).get("entrenamiento", {}).get("objetivo") or {}
        tiene_umbral = objetivo.get("tipo") in ("superar", "mixto")
        if tiene_umbral and objetivo.get("umbral") not in umbrales:
            umbrales.append(objetivo["umbral"])
    guardian = Guardian(limites, carpeta)

    def escribir(estado: dict) -> None:
        estado["recursos"] = guardian.ultima_medicion or guardian.medir()
        (carpeta / "estado.json").write_text(json.dumps(estado), encoding="utf-8")

    @torch.no_grad()
    def elegir(k: int, juegos: list) -> list[int]:
        """Qué juega el modelo k (sin pensar, si es de los anteriores) en cada partida."""
        modelo = cargados[k][0]
        if nuevos[k]:
            return modelo.elegir_lote(juegos)
        estados = np.zeros((len(juegos), TAMANO_ESTADO), dtype=np.float32)
        mascaras = np.zeros((len(juegos), CANTIDAD_JUGADAS), dtype=bool)
        for j, p in enumerate(juegos):
            codificar(p, estados[j])
            mascaras[j] = p.mascara_legal()
        return modelo(torch.from_numpy(estados), torch.from_numpy(mascaras))[0].argmax(-1).tolist()

    def jugar(k: int, otra: int | None, al_avanzar):
        """Juega todas las partidas a la vez. Devuelve los juegos, las decisiones y, si hay
        `otra`, las veces que ese otro modelo habría elegido distinto."""
        juegos = [Partida(FuenteReservada(semilla, i)) for i in range(args.partidas)]
        decisiones = []  # (partida, turno, tiro, dados, jugada, valor anotado o None)
        distintas = []
        activos = list(range(args.partidas))
        paso = 0
        while activos:
            en_juego = [juegos[i] for i in activos]
            elegidas = elegir(k, en_juego)
            de_la_otra = elegir(otra, en_juego) if otra is not None else elegidas
            for i, p, jugada, alternativa in zip(
                activos, en_juego, elegidas, de_la_otra, strict=True
            ):
                contexto = (i, p.turno, p.tiro, p.dados)
                if not misma_jugada(p.dados, jugada, alternativa):
                    distintas.append((*contexto, jugada, alternativa))
                p.aplicar(jugada)
                accion = decodificar(jugada)
                valor = None
                if isinstance(accion, Anotar):
                    valor = p.planilla.valor(accion.columna, accion.categoria)
                decisiones.append((*contexto, jugada, valor))
            activos = [i for i in activos if not juegos[i].terminada]
            paso += 1
            if motivo := al_avanzar(paso):
                raise InterruptedError(motivo)
        return juegos, decisiones, distintas

    def misma_jugada(dados, a: int, b: int) -> bool:
        """Guardar "el primer 5" o "el segundo 5" es la misma jugada."""
        if a == b:
            return True
        x, y = decodificar(a), decodificar(b)
        if isinstance(x, Anotar) or isinstance(y, Anotar):
            return False
        return sorted(dados[i] for i in x.guardar) == sorted(dados[i] for i in y.guardar)

    def preguntar(k: int, decisiones: list) -> list:
        """Repite partidas ya jugadas y anota dónde el modelo k habría elegido distinto."""
        jugadas: dict[int, list] = {}
        for i, *_, jugada, _ in decisiones:
            jugadas.setdefault(i, []).append(jugada)
        juegos = {i: Partida(FuenteReservada(semilla, i)) for i in jugadas}
        distintas, paso = [], 0
        while activos := [i for i in juegos if not juegos[i].terminada]:
            for i, otra in zip(activos, elegir(k, [juegos[i] for i in activos]), strict=True):
                p, jugada = juegos[i], jugadas[i][paso]
                if not misma_jugada(p.dados, jugada, otra):
                    distintas.append((i, p.turno, p.tiro, p.dados, jugada, otra))
                p.aplicar(jugada)
            paso += 1
        return distintas

    avance: dict = {"terminado": False}  # lo último que se informó

    def informar(**cambios) -> None:
        avance.update(cambios, pausa=guardian.pausa)
        escribir(dict(avance))

    guardian.al_pausar = informar  # si no, en pausa la barra parece trabada

    def progreso(etapa: str, total_pasos: int = 160):
        def al_avanzar(paso: int) -> str | None:
            parte = round(min(paso / total_pasos, 0.99), 2)
            avance.update(etapa=etapa, avance=parte)
            motivo = guardian.revisar(0)
            if paso % 10 == 0:
                informar()
            return motivo

        return al_avanzar

    def jugar_lado(k: int, otra: int | None, etapa: str):
        """Juega con el modelo k (y, si hay `otra`, anota qué haría el modelo `otra`).
        Devuelve (partidas, decisiones, distintas, segundos por partida)."""
        import time

        if not pensar[k] and (otra is None or not pensar[otra]):
            inicio = time.perf_counter()
            juegos, decisiones, distintas = jugar(k, otra, progreso(etapa))
            segundos = (time.perf_counter() - inicio) / max(1, len(juegos))
            partidas = [{"total": p.total(), "casillas": p.planilla.casillas} for p in juegos]
            return partidas, decisiones, distintas, segundos
        from generalito.agente.pensar import jugar_en_paralelo

        aparte = otra if otra is not None and nuevos[otra] else None  # se le pregunta después
        otra = None if aparte is not None else otra

        def spec(i: int) -> dict:
            return {"ruta": str(args.modelo[i]), "pensar": pensar[i], "muestras": args.muestras}

        def al_avanzar(hechas: int) -> str | None:
            avance.update(etapa=etapa, avance=round(min(hechas / args.partidas, 0.99), 2))
            motivo = guardian.revisar(0)
            informar()
            return motivo

        resultados = jugar_en_paralelo(
            spec(k),
            spec(otra) if otra is not None else None,
            args.partidas,
            semilla,
            limites.hilos_cpu,
            al_avanzar,
        )
        decisiones = [(r["indice"], *d) for r in resultados for d in r["decisiones"]]
        distintas = [
            (r["indice"], *d)
            for r in resultados
            for d in r["distintas"]
            if not misma_jugada(d[2], d[3], d[4])
        ]
        if aparte is not None:
            distintas = preguntar(aparte, decisiones)
        segundos = statistics.fmean(r["segundos"] for r in resultados)
        return resultados, decisiones, distintas, segundos

    def etapa(k: int) -> str:
        return f"Juega {nombres[k]}" + (" (pensando)" if pensar[k] else "")

    def texto(jugada: int, dados) -> str:
        accion = decodificar(jugada)
        if isinstance(accion, Anotar):
            verbo = "Tacha" if accion.tachar else "Anota"
            return f"{verbo} {NOMBRES[accion.categoria]} en {NOMBRES_COLUMNAS[accion.columna]}"
        if not accion.guardar:
            return "Tira los 5"
        return "Guarda " + "-".join(str(dados[i]) for i in accion.guardar)

    motivo = None
    resultado: dict = {}
    try:
        if args.tipo == "analizar":
            juegos, decisiones, _, segundos = jugar_lado(0, None, etapa(0))
            n = len(juegos)
            tablero = Planilla()
            suma = np.zeros(52)
            tachadas = np.zeros(52)
            tachadas_por_tiro = np.zeros((52, 3), dtype=int)
            turno_suma = np.zeros(52)
            tiro_al_anotar = Counter()
            guardados = Counter()
            servida_con_puntaje = 0
            for _, turno, tiro, _, jugada, valor in decisiones:
                accion = decodificar(jugada)
                if isinstance(accion, Anotar):
                    c = accion.columna * 13 + accion.categoria
                    suma[c] += valor
                    tachadas[c] += valor == 0
                    if valor == 0:
                        tachadas_por_tiro[c, tiro - 1] += 1
                    turno_suma[c] += turno
                    tiro_al_anotar[tiro] += 1
                    servida_con_puntaje += accion.columna == Columna.SERVIDA and valor > 0
                else:
                    guardados[len(accion.guardar)] += 1
            totales = [p["total"] for p in juegos]
            columnas = []
            for col in Columna:
                subtotales, con_bonus = [], 0
                for p in juegos:
                    tablero.casillas = list(p["casillas"])
                    subtotales.append(tablero.subtotal(col))
                    con_bonus += tablero.suma_numeros(col) >= 60
                columnas.append(
                    {
                        "nombre": NOMBRES_COLUMNAS[col],
                        "promedio": round(statistics.fmean(subtotales), 1),
                        "bonus_pct": round(100 * con_bonus / n, 1),
                    }
                )
            resultado = {
                "partidas": n,
                "pensar": pensar[0],
                "segundos_por_partida": round(segundos, 3),
                "promedio": round(statistics.fmean(totales), 1),
                "desvio": round(statistics.pstdev(totales), 1),
                "maximo": max(totales),
                "minimo": min(totales),
                "histograma": _histograma(totales),
                "columnas_nombres": [NOMBRES_COLUMNAS[c] for c in Columna],
                "categorias": [NOMBRES[c] for c in Categoria],
                # matrices de 13 categorías × 4 columnas
                "puntos": [[round(suma[c * 13 + k] / n, 1) for c in range(4)] for k in range(13)],
                "tachada_pct": [
                    [round(100 * tachadas[c * 13 + k] / n, 1) for c in range(4)] for k in range(13)
                ],
                "turno_medio": [
                    [round(turno_suma[c * 13 + k] / n, 1) for c in range(4)] for k in range(13)
                ],
                # cuántas veces se tachó cada casilla en el tiro 1, 2 y 3
                "tachada_por_tiro": [
                    [tachadas_por_tiro[c * 13 + k].tolist() for c in range(4)] for k in range(13)
                ],
                "columnas": columnas,
                "tiro_al_anotar": [tiro_al_anotar[t] for t in (1, 2, 3)],
                "dados_guardados": [guardados[g] for g in range(5)],
                "servida_con_puntaje_pct": round(100 * servida_con_puntaje / (n * 13), 1),
                "supera": [
                    {"umbral": u, "pct": porcentaje_que_supera(totales, u)} for u in umbrales
                ],
            }
            from generalito.preguntas import COSTUMBRES, buenas_y_malas, costumbres, lo_que_hace
            from generalito.probabilidades import resumen

            resultado["probabilidades"] = resumen(decisiones)
            resultado["preguntas"] = {**buenas_y_malas(juegos), **lo_que_hace(decisiones)}
            if nuevos[0]:
                from generalito.situaciones import resolver

                resultado["situaciones"] = resolver(cargados[0][0])
                cuantas = args.costumbres
                if cuantas is None:
                    cuantas = min(300, args.partidas // 5)
                if cuantas > 0:
                    pasos = 52 * (1 + len(COSTUMBRES))
                    avisar, paso = progreso("Prueba costumbres", pasos), itertools.count(1)
                    resultado["preguntas"]["costumbres"] = costumbres(
                        cargados[0][0], cuantas, semilla, lambda: avisar(next(paso))
                    )
        else:
            if pensar[1] and not pensar[0]:
                # Pensar es lo lento: juega una sola vez el que piensa y en sus mismas
                # situaciones se le pregunta al otro (rápido). Se cuentan desde las de B.
                juegos_b, _, distintas, seg_b = jugar_lado(1, 0, etapa(1))
                juegos_a, _, _, seg_a = jugar_lado(0, None, etapa(0))
                distintas = [(i, t, r, d, ja, jb) for i, t, r, d, jb, ja in distintas]
            else:
                juegos_a, _, distintas, seg_a = jugar_lado(0, 1, etapa(0))
                juegos_b, _, _, seg_b = jugar_lado(1, None, etapa(1))
            ta = [p["total"] for p in juegos_a]
            tb = [p["total"] for p in juegos_b]
            gana_a = sum(a > b for a, b in zip(ta, tb, strict=True))
            gana_b = sum(b > a for a, b in zip(ta, tb, strict=True))
            por_tiro = Counter(d[2] for d in distintas)
            por_tipo = Counter(
                "anotar" if isinstance(decodificar(d[4]), Anotar) else "tirar" for d in distintas
            )
            # Ejemplos repartidos a lo largo de la partida
            ejemplos = []
            if distintas:
                paso = max(1, len(distintas) // MAX_EJEMPLOS)
                for i, turno, tiro, dados, ja, jb in distintas[::paso][:MAX_EJEMPLOS]:
                    ejemplos.append(
                        {
                            "partida": i,
                            "turno": turno,
                            "tiro": tiro,
                            "dados": "-".join(map(str, dados)),
                            "a": texto(ja, dados),
                            "b": texto(jb, dados),
                        }
                    )
            resultado = {
                "partidas": len(ta),
                "nombres": nombres,
                "pensar": pensar,
                "segundos_por_partida": [round(seg_a, 3), round(seg_b, 3)],
                "promedios": [round(statistics.fmean(ta), 1), round(statistics.fmean(tb), 1)],
                "victorias": [gana_a, len(ta) - gana_a - gana_b, gana_b],
                "diferencia_media": round(statistics.fmean(ta) - statistics.fmean(tb), 1),
                "supera": [
                    {
                        "umbral": u,
                        "pct": [porcentaje_que_supera(ta, u), porcentaje_que_supera(tb, u)],
                    }
                    for u in umbrales
                ],
                "histogramas": [_histograma(ta), _histograma(tb)],
                "decisiones_distintas": len(distintas),
                "distintas_por_partida": round(len(distintas) / len(ta), 1),
                "distintas_por_tiro": [por_tiro[t] for t in (1, 2, 3)],
                "distintas_por_tipo": dict(por_tipo),
                "ejemplos": ejemplos,
            }
    except InterruptedError as error:
        motivo = str(error)
    finally:
        guardian.cerrar()

    escribir(
        {
            "terminado": True,
            "motivo": motivo or "terminó el análisis",
            "resultado": resultado if not motivo else None,
            "pausa": None,
        }
    )
    print(f"Fin: {motivo or 'listo'}. Resultado en {carpeta / 'estado.json'}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
