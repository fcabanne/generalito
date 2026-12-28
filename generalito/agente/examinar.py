"""Examen de un modelo del entrenamiento nuevo, con el motor real y los dados reservados.

uv run python -m generalito.agente.examinar modelos/<nombre>.pt --partidas 10000
uv run python -m generalito.agente.examinar <modelo> --partidas 10000 --codicioso
"""

import argparse
import statistics
import time
from pathlib import Path

from generalito.recursos import Limites, aplicar_limites_proceso


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    p.add_argument("modelo", type=Path)
    p.add_argument("--partidas", type=int, default=500)
    p.add_argument("--codicioso", action="store_true", help="comparar con el jugador codicioso")
    p.add_argument("--hilos", type=int, default=Limites().hilos_cpu)
    a = p.parse_args(argv)
    aplicar_limites_proceso(Limites(hilos_cpu=a.hilos))

    from generalito.agente.red_planilla import JugadorPlanilla
    from generalito.evaluar import SEMILLA_EVALUACION, evaluar_jugador, porcentaje_que_supera
    from generalito.motor import FuenteReservada, Partida

    jugador = JugadorPlanilla.desde(a.modelo)
    totales, sin_suerte = [], []
    inicio = time.perf_counter()
    for desde in range(0, a.partidas, 500):
        indices = range(desde, min(a.partidas, desde + 500))
        juegos = [Partida(FuenteReservada(SEMILLA_EVALUACION, i)) for i in indices]
        sin_suerte += jugador.jugar(juegos)
        totales += [j.total() for j in juegos]
    n = len(totales)

    def error(x) -> float:
        return 1.96 * statistics.pstdev(x) / n**0.5

    deciles = statistics.quantiles(totales, n=10)
    print(f"{n} partidas en {time.perf_counter() - inicio:.0f} s")
    print(f"promedio {statistics.fmean(totales):.1f} ±{error(totales):.1f}")
    print(f"sin suerte {statistics.fmean(sin_suerte):.1f} ±{error(sin_suerte):.1f}")
    print(f"llega a 950: {porcentaje_que_supera(totales, 950)}%")
    print(f"8 de cada 10 partidas entre {deciles[0]:.0f} y {deciles[-1]:.0f}")
    print(f"mínimo {min(totales)} · máximo {max(totales)}")
    if a.codicioso:
        otro = evaluar_jugador("codicioso", n)
        diferencias = [x - y for x, y in zip(totales, otro, strict=True)]
        gana = 100 * sum(d > 0 for d in diferencias) / n
        print(
            f"codicioso {statistics.fmean(otro):.1f} · diferencia "
            f"{statistics.fmean(diferencias):.1f} ±{error(diferencias):.1f} · le gana {gana:.1f}%"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
