"""Aprende cuánto vale una planilla jugando contra los dados (DECISIONES 2026-12-28).

    uv run generalito-entrenar-planilla --minutos 60
    uv run generalito-entrenar-planilla --minutos 30 --desde modelos/<nombre>.pt

En cada tanda juega partidas enteras con el turno resuelto exacto. Para cada planilla por
la que pasó compara lo que la red estimaba con lo que dio el cálculo exacto del turno
siguiente, y corrige la red. La suerte de los dados no entra en la cuenta.

En parte de las partidas, una sola anotación se sale del libreto (`--explorar`): la mitad
de las veces es cualquiera, y la otra mitad una que la red cree casi tan buena. Si siempre
jugara lo que cree mejor, nunca descubriría que una jugada que evita en realidad conviene.
"""

import argparse
import copy
import json
import os
import statistics
import time
from collections import deque
from datetime import datetime
from pathlib import Path

from generalito.recursos import Guardian, Limites, aplicar_limites_proceso


def _argumentos(argv):
    d = Limites()
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    p.add_argument("--minutos", type=float, default=60)
    p.add_argument("--desde", type=Path, default=None, help="seguir un modelo de este método")
    p.add_argument("--carpeta", type=Path, default=None)
    p.add_argument("--hilos", type=int, default=d.hilos_cpu)
    p.add_argument("--max-cpu", type=float, default=d.max_cpu_sistema)
    p.add_argument("--max-ram-mb", type=float, default=d.max_ram_mb)
    p.add_argument("--evaluar-cada-min", type=float, default=5)
    p.add_argument("--partidas-examen", type=int, default=500)
    p.add_argument("--partidas-tanda", type=int, default=256)
    p.add_argument("--tandas-memoria", type=int, default=10)
    p.add_argument("--pasadas", type=int, default=8)
    p.add_argument("--lote", type=int, default=1024)
    p.add_argument("--aprendizaje", type=float, default=None, help="1e-3; con --desde, 3e-4")
    p.add_argument("--lambda-td", type=float, default=0.9)
    p.add_argument("--explorar", type=float, default=0.5, help="partidas con una jugada distinta")
    p.add_argument("--dims", type=int, nargs=4, default=(192, 64, 192, 32))
    p.add_argument("--semilla", type=int, default=0)
    a = p.parse_args(argv)
    if not 0 <= a.explorar <= 0.9:
        p.error("--explorar va de 0 a 0.9")
    if a.aprendizaje is None:
        a.aprendizaje = 3e-4 if a.desde else 1e-3
    return a


def main(argv: list[str] | None = None) -> int:
    a = _argumentos(argv)
    limites = Limites(
        max_minutos=a.minutos,
        hilos_cpu=max(1, a.hilos),
        max_ram_mb=a.max_ram_mb,
        # Si se piden todos los núcleos, el que satura es este programa: no se pausa solo
        max_cpu_sistema=None if a.hilos >= 0.8 * (os.cpu_count() or 1) else a.max_cpu,
    )
    aplicar_limites_proceso(limites)

    import torch

    from generalito.agente.red_planilla import (
        METODO,
        JugadorPlanilla,
        RedPlanilla,
        cargar,
        guardar,
        valorar,
    )
    from generalito.agente.turno import Juego
    from generalito.evaluar import (
        SEMILLA_EVALUACION,
        UMBRAL_REFERENCIA,
        evaluar_jugador,
        porcentaje_que_supera,
    )
    from generalito.motor import FuenteReservada, Partida

    torch.set_num_threads(limites.hilos_cpu)
    torch.manual_seed(a.semilla)
    juego = Juego()
    previas = 0
    if a.desde:
        red, metricas_previas = cargar(a.desde, juego)
        red.train()
        previas = metricas_previas.get("partidas_entrenadas", 0)
    else:
        red = RedPlanilla(juego, a.dims)
    juega = copy.deepcopy(red)  # promedio suave de la red: es la que juega y la que se guarda
    optimizador = torch.optim.Adam(red.parameters(), lr=a.aprendizaje, eps=1e-6)

    carpeta = a.carpeta or Path("corridas") / datetime.now().strftime("%Y%m%d-%H%M%S-planilla")
    carpeta.mkdir(parents=True, exist_ok=True)
    config = {
        "programa": "entrenar",
        "jugador": "agente",
        "metodo": METODO,
        "desde": str(a.desde) if a.desde else None,
        "parametros": {
            "hilos": limites.hilos_cpu,
            "partidas_tanda": a.partidas_tanda,
            "tandas_memoria": a.tandas_memoria,
            "pasadas": a.pasadas,
            "lote": a.lote,
            "aprendizaje": a.aprendizaje,
            "lambda_td": a.lambda_td,
            "explorar": a.explorar,
            "dims": list(red.dims),
        },
        "limites": limites.como_dict(),
    }
    (carpeta / "config.json").write_text(json.dumps(config, indent=2), encoding="utf-8")
    guardian = Guardian(limites, carpeta)

    memoria: deque = deque(maxlen=a.tandas_memoria)
    recientes: deque[float] = deque(maxlen=2048)
    curva: list[dict] = []
    evaluaciones: list[dict] = []
    mejor = None
    partidas = tandas = 0
    segundos_examen = 0.0
    ultimo_reporte = ultimo_examen = time.monotonic()
    motivo = None
    referencias = {
        nombre: round(statistics.fmean(evaluar_jugador(nombre, a.partidas_examen)), 1)
        for nombre in ("azar", "codicioso")
    }
    entrenamiento = {
        "metodo": METODO,
        "objetivo": {"tipo": "puntaje"},
        "minutos": a.minutos,
        "explorar": a.explorar,
        "dims": list(red.dims),
        "desde": str(a.desde) if a.desde else None,
    }

    def metricas() -> dict:
        return {
            "partidas_entrenadas": previas + partidas,
            "minutos": round(guardian.minutos(), 2),
            "evaluaciones": evaluaciones,
            "referencias": referencias,
            "entrenamiento": entrenamiento,
        }

    def escribir_estado(final: bool = False) -> None:
        segundos = max(guardian.minutos() * 60 - segundos_examen, 1e-9)
        totales = list(recientes)
        estado = {
            "partidas": partidas,
            "partidas_totales": previas + partidas,
            "promedio": round(statistics.fmean(totales), 1) if totales else None,
            "maximo": max(totales, default=None),
            "minimo": min(totales, default=None),
            "partidas_por_segundo": round(partidas / segundos, 1),
            "curva": curva,
            "evaluaciones": evaluaciones,
            "mejor_evaluacion": mejor,
            "referencias": referencias,
            "entrenamiento": entrenamiento,
            "terminado": final,
            "motivo": motivo,
            "pausa": None if final else guardian.pausa,
            "recursos": guardian.ultima_medicion or guardian.medir(),
        }
        temporal = carpeta / "estado.parcial"
        temporal.write_text(json.dumps(estado), encoding="utf-8")
        temporal.replace(carpeta / "estado.json")

    def examinar() -> None:
        """Las partidas fijas del examen, con el motor real. Manda el puntaje sin suerte."""
        nonlocal mejor, segundos_examen, ultimo_examen
        inicio = time.monotonic()
        juegos = [Partida(FuenteReservada(SEMILLA_EVALUACION, i)) for i in range(a.partidas_examen)]
        sin_suerte = statistics.fmean(JugadorPlanilla(juega, juego).jugar(juegos))
        totales = [p.total() for p in juegos]
        # El examen inicial no compite: una red sin entrenar todavía se equivoca mucho al
        # estimar, y ese número solo es confiable si la red ya sabe algo
        es_mejor = partidas > 0 and (mejor is None or sin_suerte > mejor)
        evaluaciones.append(
            {
                "partidas": previas + partidas,
                "minutos": round(guardian.minutos(), 2),
                "promedio": round(statistics.fmean(totales), 1),
                "sin_suerte": round(sin_suerte, 1),
                "supera_950_pct": porcentaje_que_supera(totales, UMBRAL_REFERENCIA),
                "mejor": es_mejor,
            }
        )
        if es_mejor:
            mejor = round(sin_suerte, 1)
            guardar(juega, carpeta / "mejor.pt", metricas())
        guardar(juega, carpeta / "modelo.pt", metricas())
        ultimo_examen = time.monotonic()
        segundos_examen += ultimo_examen - inicio
        e = evaluaciones[-1]
        print(
            f"Examen a los {e['minutos']} min: {e['promedio']} de promedio, "
            f"{e['sin_suerte']} sin suerte, {e['supera_950_pct']}% llega a {UMBRAL_REFERENCIA}",
            flush=True,
        )

    guardian.al_pausar = escribir_estado
    try:
        examinar()
        escribir_estado()
        while motivo is None:
            # --- Jugar una tanda ---
            planillas = juego.vacias(a.partidas_tanda)
            vistas, estimado, exacto, siguio = [], [], [], []
            total = torch.zeros(a.partidas_tanda)
            # En qué turno prueba otra cosa cada partida (52 = en ninguno)
            desvio = torch.randint(52, (a.partidas_tanda,))
            desvio[torch.rand(a.partidas_tanda) >= a.explorar] = 52
            cualquiera = torch.rand(a.partidas_tanda) < 0.5
            for turno in range(52):
                q, v, puntos = valorar(juega, juego, planillas)
                valor, tablas = juego.turno(q)
                vistas.append(planillas.clone())
                estimado.append(v)
                exacto.append(valor)
                explora = desvio == turno
                ranura = juego.jugar(tablas, explora & ~cualquiera)
                azar = explora & cualquiera
                if azar.any():
                    ranura[azar] = juego.al_azar(q[azar])
                siguio.append(~explora)
                total += puntos.gather(1, ranura[:, None]).squeeze(1)
                juego.anotar(planillas, ranura)
            # Objetivo: el cálculo exacto del turno + los errores que aparecieron más adelante.
            # Lo que pasó después de un desvío no dice nada de jugar bien ese turno
            objetivo, error = [], 0.0
            for v, valor, sirve in zip(
                reversed(estimado), reversed(exacto), reversed(siguio), strict=True
            ):
                objetivo.append(valor + a.lambda_td * error * sirve)
                error = objetivo[-1] - v
            memoria.append((torch.cat(vistas), torch.cat(objetivo[::-1])))
            partidas += a.partidas_tanda
            tandas += 1
            recientes.extend(total[desvio == 52].tolist())

            # --- Corregir la red, con pasos cada vez más chicos ---
            resta = max(0.0, 1 - guardian.minutos() / a.minutos)
            for grupo in optimizador.param_groups:
                grupo["lr"] = a.aprendizaje * (0.02 + 0.98 * resta)
            x = torch.cat([m[0] for m in memoria])
            y = torch.cat([m[1] for m in memoria])
            for _ in range(a.pasadas * len(memoria[-1][0]) // a.lote):
                i = torch.randint(len(x), (a.lote,))
                diferencia = (red(x[i], juego.inicio_columna) - y[i]) / 10
                perdida = torch.nn.functional.huber_loss(
                    diferencia, torch.zeros_like(diferencia), delta=5.0
                )
                optimizador.zero_grad()
                perdida.backward()
                torch.nn.utils.clip_grad_norm_(red.parameters(), 5.0)
                optimizador.step()
            conserva = 0.8 if resta > 0.3 else 0.95
            if tandas < 5 and not a.desde:
                conserva = 0.0
            with torch.no_grad():
                for lento, nuevo in zip(juega.parameters(), red.parameters(), strict=True):
                    lento.lerp_(nuevo, 1 - conserva)

            motivo = guardian.revisar(partidas)
            if motivo or time.monotonic() - ultimo_reporte > 10:
                ultimo_reporte = time.monotonic()
                punto = {"partidas": previas + partidas, "minutos": round(guardian.minutos(), 1)}
                curva.append({**punto, "promedio": round(statistics.fmean(recientes), 1)})
                if motivo is None:
                    escribir_estado()
            if motivo is None and time.monotonic() - ultimo_examen > 60 * a.evaluar_cada_min:
                examinar()
                escribir_estado()
        examinar()
    except KeyboardInterrupt:
        motivo = motivo or "Ctrl+C dos veces"
    finally:
        guardian.cerrar()
        escribir_estado(final=True)
    print(f"Fin: {motivo}. Modelo en {carpeta / 'mejor.pt'}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
