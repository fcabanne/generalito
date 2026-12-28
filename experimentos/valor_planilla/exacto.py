"""El mejor promedio posible, exacto y sin red, jugando solo las columnas Baja y Sube.

    uv run python experimentos/valor_planilla/exacto.py

Con esas dos columnas el juego es lo bastante chico para resolverlo entero, de atrás para
adelante. Da la vara para saber si el entrenamiento encuentra el techo cuando existe.
"""

import torch

from generalito.agente.turno import (
    ILEGAL,
    PRIMERA,
    RANURA_CATEGORIA,
    RANURA_PUNTOS,
    RANURAS,
    Juego,
)

NINGUNO = 0  # valor de Menor/Mayor que no restringe (libre, tachado o ya sin uso)


def _columna(orden: list[int]):
    """Estados de una columna de orden fijo: (casillas hechas, suma hasta 60, Menor o Mayor)."""
    indice = {(0, 0, NINGUNO): 0}
    pendientes, pasos = [(0, 0, NINGUNO)], []
    for estado in pendientes:
        hechas, suma, previo = estado
        if hechas == 13:
            continue
        k = orden[hechas]
        fin = PRIMERA[k + 1] if k < 12 else RANURAS
        for ranura in range(PRIMERA[k], fin):
            v = int(RANURA_PUNTOS[ranura])
            assert RANURA_CATEGORIA[ranura] == k
            nueva_suma, nuevo_previo, gana = suma, previo, v
            if k < 6:
                nueva_suma = min(60, suma + v)
                gana += 30 if suma < 60 <= suma + v else 0
                if all(c >= 6 for c in orden[hechas + 1 :]):
                    nueva_suma = 0  # no quedan números: la suma ya no importa
            elif k in (10, 11):
                if previo and v and (v <= previo if k == 11 else v >= previo):
                    continue
                otra = 21 - k
                nuevo_previo = v if otra in orden[hechas + 1 :] else NINGUNO
            nuevo = (hechas + 1, nueva_suma, nuevo_previo)
            if nuevo not in indice:
                indice[nuevo] = len(indice)
                pendientes.append(nuevo)
            pasos.append((indice[estado], ranura, indice[nuevo], gana))
    siguiente = torch.full((len(indice), RANURAS), -1)
    puntos = torch.zeros(len(indice), RANURAS)
    for a, ranura, b, gana in pasos:
        siguiente[a, ranura] = b
        puntos[a, ranura] = gana
    return siguiente, puntos, torch.tensor([e[0] for e in indice])


def optimo_baja_y_sube(juego: Juego) -> float:
    sig_b, pts_b, hechas_b = _columna(list(range(13)))
    sig_s, pts_s, hechas_s = _columna(list(range(12, -1, -1)))
    valor = torch.zeros(len(hechas_b), len(hechas_s))
    hechas = hechas_b[:, None] + hechas_s[None]
    for n in range(25, -1, -1):
        filas, columnas = (hechas == n).nonzero(as_tuple=True)
        for i in range(0, len(filas), 4096):
            b, s = filas[i : i + 4096], columnas[i : i + 4096]
            q = torch.full((len(b), 4 * RANURAS), ILEGAL)
            va = pts_b[b] + valor[sig_b[b].clamp(min=0), s[:, None]]
            q[:, :RANURAS] = torch.where(sig_b[b] >= 0, va, ILEGAL)
            va = pts_s[s] + valor[b[:, None], sig_s[s].clamp(min=0)]
            q[:, RANURAS : 2 * RANURAS] = torch.where(sig_s[s] >= 0, va, ILEGAL)
            valor[b, s] = juego.turno(q)[0]
    return valor[0, 0].item()


if __name__ == "__main__":
    print(f"Mejor promedio posible con Baja y Sube: {optimo_baja_y_sube(Juego()):.2f}")
