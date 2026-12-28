"""Toma examen a un modelo de planilla.

    uv run python experimentos/valor_planilla/examen.py <modelo.pt>              examen oficial
    uv run python experimentos/valor_planilla/examen.py <modelo.pt> --azar 4000  dados nuevos

El oficial usa el motor real y las mismas partidas fijas que el resto del proyecto.
"Sin suerte" es el mismo promedio, pero descontando lo que puso el azar en cada turno: da
lo mismo en el largo plazo con mucho menos ruido (±0,5 en vez de ±7 con 500 partidas).
"""

import argparse

import numpy as np
import torch
from juego import GUARDADOS, ILEGAL, INDICE_DADOS, SUBGUARDADOS, Juego
from red import cargar, turno_con_cautela, valorar

from generalito.evaluar import SEMILLA_EVALUACION
from generalito.motor import FuenteReservada, Partida
from generalito.motor.jugadas import anotar, volver_a_tirar


def _posiciones(dados: tuple[int, ...], guardado: tuple[int, ...]) -> list[int]:
    faltan, posiciones = list(guardado), []
    for i, valor in enumerate(dados):
        if valor in faltan:
            faltan.remove(valor)
            posiciones.append(i)
    return posiciones


def _jugar_turno(juego, partida, i, tablas, puntos, verificar) -> int:
    """Juega el turno de una partida del motor real. Devuelve la ranura que anotó."""
    q, servida, normal, guardar2, guardar3 = tablas
    while partida.tiro < 3:
        d = INDICE_DADOS[tuple(sorted(partida.dados))]
        anotando = (servida if partida.ultimo_tiro_servido else normal)[i, d]
        guardar = guardar2 if partida.tiro == 1 else guardar3
        valor, cual = guardar[i, juego.subguardados[d]].max(0)
        if valor <= anotando:
            break
        guardado = GUARDADOS[SUBGUARDADOS[d, int(cual)]]
        partida.aplicar(volver_a_tirar(_posiciones(partida.dados, guardado)))
    d = torch.tensor([INDICE_DADOS[tuple(sorted(partida.dados))]])
    valores, ranuras = juego.opciones(q[i : i + 1], d, torch.tensor([partida.ultimo_tiro_servido]))
    if verificar:
        propias = {
            (int(juego.casilla[r]), int(juego.puntos4[r]))
            for r, v in zip(ranuras[0], valores[0], strict=True)
            if v > ILEGAL / 10
        }
        assert propias == {((j - 31) // 2, v) for j, v in partida.anotaciones_legales()}
    ranura = int(ranuras[0, valores[0].argmax()])
    columna, categoria = divmod(int(juego.casilla[ranura]), 13)
    antes = partida.total()
    partida.aplicar(anotar(columna, categoria, tachar=int(juego.puntos4[ranura]) == 0))
    assert partida.total() - antes == int(puntos[i, ranura])
    return ranura


def examinar(red, juego: Juego, n: int, oficial: bool, cautela=0.0, verificar=False):
    """Totales de n partidas y la misma cuenta sin suerte."""
    partidas = [Partida(FuenteReservada(SEMILLA_EVALUACION, i)) for i in range(n if oficial else 0)]
    planillas = juego.vacias(n)
    total, sin_suerte = torch.zeros(n), torch.zeros(n)
    for turno in range(52):
        q, v, puntos = valorar(red, juego, planillas)
        valor, tablas = turno_con_cautela(juego, q, v, cautela)
        sin_suerte += valor - (v if turno else 0)
        if oficial:
            ranuras = torch.tensor(
                [
                    _jugar_turno(juego, p, i, tablas, puntos, verificar)
                    for i, p in enumerate(partidas)
                ]
            )
        else:
            ranuras = juego.jugar(tablas)
        total += puntos.gather(1, ranuras[:, None]).squeeze(1)
        juego.anotar(planillas, ranuras)
    if oficial:
        assert [p.total() for p in partidas] == total.int().tolist()
    return total.numpy(), sin_suerte.numpy()


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    p.add_argument("modelo")
    p.add_argument("--partidas", type=int, default=500)
    p.add_argument("--azar", type=int, default=0, help="partidas con dados nuevos")
    p.add_argument("--verificar", action="store_true", help="comparar cada jugada con el motor")
    p.add_argument("--hilos", type=int, default=2)
    a = p.parse_args()
    torch.set_num_threads(a.hilos)
    torch.manual_seed(99)
    juego = Juego()
    red, datos = cargar(a.modelo, juego)
    cautela = datos.get("cautela", 0.0)
    tandas = [500] * (a.azar // 500) if a.azar else [a.partidas]
    partes = [examinar(red, juego, n, not a.azar, cautela, a.verificar) for n in tandas]
    t = np.concatenate([x[0] for x in partes])
    s = np.concatenate([x[1] for x in partes])
    print(f"{len(t)} partidas · promedio {t.mean():.1f} ±{1.96 * t.std() / len(t) ** 0.5:.1f}")
    if cautela == 0:
        print(f"sin suerte {s.mean():.1f} ±{1.96 * s.std() / len(s) ** 0.5:.1f}")
    print(f"llega a 950: {100 * (t >= 950).mean():.1f}% · dispersión {t.std():.0f}")
    print(f"8 de cada 10 partidas entre {np.percentile(t, 10):.0f} y {np.percentile(t, 90):.0f}")
    print(f"mínimo {t.min():.0f} · máximo {t.max():.0f}")


if __name__ == "__main__":
    main()
