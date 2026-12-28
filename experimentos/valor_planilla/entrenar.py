"""Aprende cuánto vale una planilla jugando contra los dados. Desde cero, sin profesor.

    uv run python experimentos/valor_planilla/entrenar.py --minutos 50

En cada tanda juega partidas enteras con el turno resuelto exacto. Para cada planilla por
la que pasó compara lo que la red estimaba con lo que dio el cálculo exacto del turno
siguiente, y corrige la red. La suerte de los dados no entra en la cuenta.
"""

import argparse
import copy
import json
import time
from collections import deque
from datetime import datetime
from pathlib import Path

from generalito.recursos import Guardian, Limites, aplicar_limites_proceso


def main() -> None:
    d = Limites()
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    p.add_argument("--minutos", type=float, default=50)
    p.add_argument("--desde", type=Path, default=None)
    p.add_argument("--carpeta", type=Path, default=None)
    p.add_argument("--dims", type=int, nargs=4, default=(192, 64, 192, 32))
    p.add_argument("--partidas-tanda", type=int, default=256)
    p.add_argument("--tandas-memoria", type=int, default=10)
    p.add_argument("--pasadas", type=int, default=8)
    p.add_argument("--lote", type=int, default=1024)
    p.add_argument("--aprendizaje", type=float, default=1e-3)
    p.add_argument("--lambda-td", type=float, default=0.9)
    p.add_argument("--cautela", type=float, default=0.0)
    p.add_argument("--semilla", type=int, default=0)
    p.add_argument("--hilos", type=int, default=d.hilos_cpu)
    p.add_argument("--max-ram-mb", type=float, default=d.max_ram_mb)
    p.add_argument("--gpu", action="store_true", help="usar la placa de video (sin probar)")
    a = p.parse_args()

    # Sin pausa por CPU: con todos los núcleos pedidos, el que satura es este programa
    limites = Limites(
        max_minutos=a.minutos,
        hilos_cpu=a.hilos,
        max_ram_mb=a.max_ram_mb,
        max_cpu_sistema=None,
        usar_gpu=a.gpu,
    )
    aplicar_limites_proceso(limites)

    import torch
    from juego import Juego
    from red import RedPlanilla, cargar, guardar, turno_con_cautela, valorar

    torch.manual_seed(a.semilla)
    juego = Juego("cuda" if a.gpu else "cpu")
    red = cargar(a.desde, juego)[0] if a.desde else RedPlanilla(juego, a.dims).to(juego.equipo)
    juega = copy.deepcopy(red)  # promedio suave de la red: es la que juega y la que se guarda
    optimizador = torch.optim.Adam(red.parameters(), lr=a.aprendizaje, eps=1e-6)

    carpeta = a.carpeta or Path("corridas") / datetime.now().strftime("%Y%m%d-%H%M%S-valor")
    carpeta.mkdir(parents=True, exist_ok=True)
    guardian = Guardian(limites, carpeta)
    memoria: deque = deque(maxlen=a.tandas_memoria)
    recientes: deque = deque(maxlen=40)
    curva: list[dict] = []
    partidas = tandas = 0
    ultimo = 0.0
    motivo = None

    while motivo is None:
        # --- Jugar una tanda ---
        planillas = juego.vacias(a.partidas_tanda)
        vistas, estimado, exacto = [], [], []
        total = torch.zeros(a.partidas_tanda, device=juego.equipo)
        for _ in range(52):
            q, v, puntos = valorar(juega, juego, planillas)
            valor, tablas = turno_con_cautela(juego, q, v, a.cautela)
            vistas.append(planillas.clone())
            estimado.append(v)
            exacto.append(valor)
            ranura = juego.jugar(tablas)
            total += puntos.gather(1, ranura[:, None]).squeeze(1)
            juego.anotar(planillas, ranura)
        # Objetivo: el cálculo exacto del turno + los errores que aparecieron más adelante
        objetivo, error = [], 0.0
        for v, valor in zip(reversed(estimado), reversed(exacto), strict=True):
            objetivo.append(valor + a.lambda_td * error)
            error = objetivo[-1] - v
        memoria.append((torch.cat(vistas), torch.cat(objetivo[::-1])))
        partidas += a.partidas_tanda
        tandas += 1

        # --- Corregir la red ---
        resta = max(0.0, 1 - guardian.minutos() / a.minutos)
        for grupo in optimizador.param_groups:
            grupo["lr"] = a.aprendizaje * (0.02 + 0.98 * resta)
        x = torch.cat([m[0] for m in memoria])
        y = torch.cat([m[1] for m in memoria])
        for _ in range(a.pasadas * len(memoria[-1][0]) // a.lote):
            i = torch.randint(len(x), (a.lote,), device=juego.equipo)
            diferencia = (red(x[i], juego.inicio_columna) - y[i]) / 10
            cero = torch.zeros_like(diferencia)
            perdida = torch.nn.functional.huber_loss(diferencia, cero, delta=5.0)
            optimizador.zero_grad()
            perdida.backward()
            torch.nn.utils.clip_grad_norm_(red.parameters(), 5.0)
            optimizador.step()
        conserva = 0.0 if tandas < 5 else 0.8 if resta > 0.3 else 0.95
        with torch.no_grad():
            for lento, nuevo in zip(juega.parameters(), red.parameters(), strict=True):
                lento.lerp_(nuevo, 1 - conserva)

        recientes.append(total.mean().item())
        motivo = guardian.revisar(partidas)
        if motivo or time.monotonic() - ultimo > 30:
            ultimo = time.monotonic()
            curva.append(
                {
                    "minutos": round(guardian.minutos(), 1),
                    "partidas": partidas,
                    "promedio": round(sum(recientes) / len(recientes), 1),
                }
            )
            print(curva[-1], flush=True)
            estado = {"curva": curva, "motivo": motivo, "recursos": guardian.ultima_medicion}
            (carpeta / "estado.json").write_text(json.dumps(estado), encoding="utf-8")
            guardar(juega, carpeta / "modelo.pt", partidas=partidas, cautela=a.cautela)
    guardian.cerrar()
    print(f"Fin: {motivo}. Modelo en {carpeta / 'modelo.pt'}")


if __name__ == "__main__":
    main()
