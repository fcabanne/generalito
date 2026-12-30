"""La red que estima cuántos puntos faltan sumar mirando una planilla, y cómo juega.

Entrada cruda: qué hay en cada una de las 52 casillas. No recibe dados ni sumas ya
hechas: los dados los resuelve `Juego.turno` con probabilidades exactas (DECISIONES
2026-12-28). `JugadorPlanilla` la conecta con el motor: elige jugadas y da su valor.
"""

import math
import threading
from pathlib import Path
from typing import NamedTuple

import numpy as np
import torch
from torch import nn

from generalito.agente.turno import (
    GUARDADOS,
    ILEGAL,
    INDICE_DADOS,
    RANURA_CATEGORIA,
    RANURA_PUNTOS,
    RANURAS,
    SUBGUARDADOS,
    Juego,
)
from generalito.motor import VERSION_REGLAS, Partida
from generalito.motor.jugadas import CANTIDAD_VOLVER_A_TIRAR, volver_a_tirar

METODO = "planilla"  # así se marca en el snapshot, en corridas/ y en modelos/
VERSION_CODIFICACION = "planilla-1"
ESCALA = 100.0  # la red trabaja en centenas de puntos


class RedPlanilla(nn.Module):
    """Cada columna se resume con su propia mini red; otra mira los 4 resúmenes juntos."""

    def __init__(self, juego: Juego, dims=(192, 64, 192, 32)) -> None:
        super().__init__()
        columna, resumen, conjunta, final = self.dims = tuple(dims)
        self.emb = nn.Parameter(torch.zeros(4 * RANURAS, columna))
        self.lle = nn.Parameter(torch.randn(52, columna) / math.sqrt(6))
        self.lin = nn.Parameter(torch.randn(52, columna) / math.sqrt(6))
        self.b = nn.Parameter(torch.randn(4, columna) * 0.5)
        self.wc = nn.Parameter(torch.randn(4, columna, resumen) * math.sqrt(2 / columna))
        self.bc = nn.Parameter(torch.zeros(4, resumen))
        self.wj = nn.Parameter(torch.randn(4, resumen, conjunta) * math.sqrt(0.5 / resumen))
        self.bj = nn.Parameter(torch.zeros(conjunta))
        self.l3, self.l4 = nn.Linear(conjunta, final), nn.Linear(final, 1)
        self.dir = nn.Linear(conjunta, 1)
        for capa in (self.l4, self.dir):  # recién creada estima 0 para todo
            nn.init.zeros_(capa.weight)
            nn.init.zeros_(capa.bias)
        self.register_buffer("v", juego.puntos4[:, None] / 40.0)
        self.register_buffer("cas", juego.casilla)

    def tabla(self) -> torch.Tensor:
        """Lo que suma cada ranura a la primera capa de su columna."""
        return self.emb + self.lle[self.cas] + self.v * self.lin[self.cas]

    def primera_capa(self, planillas, tabla, inicio_columna) -> torch.Tensor:
        n = len(planillas)
        ranuras = torch.where(planillas >= 0, planillas + inicio_columna, 4 * RANURAS)
        con_vacia = torch.cat([tabla, tabla.new_zeros(1, tabla.shape[1])])
        z = nn.functional.embedding_bag(ranuras.view(n * 4, 13), con_vacia, mode="sum")
        return z.view(n, 4, -1) + self.b

    def partes(self, z) -> torch.Tensor:
        e = torch.relu(torch.einsum("nch,che->nce", torch.relu(z), self.wc) + self.bc)
        return torch.einsum("nce,cej->ncj", e, self.wj)

    def cola(self, h) -> torch.Tensor:
        a = torch.relu(h)
        return ESCALA * (self.l4(torch.relu(self.l3(a))) + self.dir(a)).squeeze(-1)

    def forward(self, planillas, inicio_columna) -> torch.Tensor:
        z = self.primera_capa(planillas, self.tabla(), inicio_columna)
        return self.cola(self.partes(z).sum(1) + self.bj)


@torch.no_grad()
def valorar(red: RedPlanilla, juego: Juego, planillas: torch.Tensor, bloque: int = 16384):
    """(N, 460) puntos que gana + lo que queda por sumar, para cada anotación legal.

    Entre una anotación y otra cambia una sola casilla, así que solo se recalcula su
    columna. Devuelve también el valor de cada planilla y los puntos de cada anotación.
    """
    legal, puntos = juego.legales(planillas)
    tabla = red.tabla()
    z = red.primera_capa(planillas, tabla, juego.inicio_columna)
    partes = red.partes(z)
    h = partes.sum(1) + red.bj
    ultima = (planillas >= 0).sum(1) == 51  # después de esta no queda nada por sumar
    q = torch.full(legal.shape, ILEGAL, device=planillas.device)
    for c in range(4):
        filas, ranuras = legal[:, c * RANURAS : (c + 1) * RANURAS].nonzero(as_tuple=True)
        ranuras = ranuras + c * RANURAS
        resto = h - partes[:, c]
        for i in range(0, len(filas), bloque):
            f, r = filas[i : i + bloque], ranuras[i : i + bloque]
            e = torch.relu(torch.relu(z[f, c] + tabla[r]) @ red.wc[c] + red.bc[c])
            v = red.cola(torch.addmm(resto[f], e, red.wj[c]))
            q[f, r] = torch.where(ultima[f], 0.0, v) + puntos[f, r]
    return q, red.cola(h), puntos


# --- Guardar y leer ---


def es_de_planilla(ruta) -> bool:
    """Si el modelo guardado en `ruta` es de este método (los de PPO no lo son)."""
    return torch.load(ruta, map_location="cpu", weights_only=False).get("metodo") == METODO


def guardar(red: RedPlanilla, ruta: Path, metricas: dict) -> None:
    ruta = Path(ruta)
    ruta.parent.mkdir(parents=True, exist_ok=True)
    temporal = ruta.with_suffix(".parcial")
    torch.save(
        {
            "metodo": METODO,
            "pesos": red.state_dict(),
            "dims": red.dims,
            "version_reglas": VERSION_REGLAS,
            "version_codificacion": VERSION_CODIFICACION,
            "metricas": metricas,
        },
        temporal,
    )
    temporal.replace(ruta)


def cargar(ruta, juego: Juego) -> tuple[RedPlanilla, dict]:
    datos = torch.load(ruta, map_location=juego.equipo, weights_only=False)
    if datos.get("metodo") != METODO:
        raise ValueError("Ese modelo es del entrenamiento anterior.")
    if datos["version_reglas"] != VERSION_REGLAS:
        raise ValueError(
            f"El modelo se entrenó con reglas {datos['version_reglas']}"
            f" y ahora son {VERSION_REGLAS}"
        )
    if datos["version_codificacion"] != VERSION_CODIFICACION:
        raise ValueError("El modelo usa otra codificación de la planilla")
    red = RedPlanilla(juego, datos["dims"]).to(juego.equipo)
    red.load_state_dict(datos["pesos"])
    red.eval()
    return red, datos["metricas"]


# --- Jugar con el motor real ---

RANURA_DE = {
    (int(k), int(p)): i
    for i, (k, p) in enumerate(zip(RANURA_CATEGORIA, RANURA_PUNTOS, strict=True))
}


def ranuras_de(casillas) -> list[int]:
    """Las 52 casillas del motor (puntos, 0 = tachada, -1 = libre) como ranuras."""
    return [v if v < 0 else RANURA_DE[c % 13, v] for c, v in enumerate(casillas)]


def _posiciones(dados: tuple[int, ...], guardado: tuple[int, ...]) -> list[int]:
    """Qué dados de la mesa forman ese guardado."""
    faltan, posiciones = list(guardado), []
    for i, valor in enumerate(dados):
        if valor in faltan:
            faltan.remove(valor)
            posiciones.append(i)
    return posiciones


class TablasTurno(NamedTuple):
    """Todo lo que hace falta para jugar el turno de una planilla."""

    q: np.ndarray  # (460,) valor de cada anotación
    guardar: tuple[np.ndarray, np.ndarray]  # (210,) valor de cada guardado, tiros 1 y 2
    estimado: float  # lo que la red dice que falta sumar
    exacto: float  # lo mismo, calculando este turno exacto


class JugadorPlanilla:
    """Elige jugadas en partidas del motor. Resuelve cada turno una sola vez."""

    objetivo = {"tipo": "puntaje"}

    def __init__(self, red: RedPlanilla, juego: Juego) -> None:
        self.red, self.juego = red, juego
        self._tablas: dict[tuple[int, ...], TablasTurno] = {}
        self._lock = threading.Lock()  # la interfaz puede pedir desde varios hilos

    @classmethod
    def desde(cls, ruta) -> "JugadorPlanilla":
        juego = Juego()
        return cls(cargar(ruta, juego)[0], juego)

    def tablas(self, partidas: list[Partida]) -> list[TablasTurno]:
        """Las del turno de cada partida. Guarda solo las que se acaban de pedir."""
        with self._lock:
            claves = [tuple(p.planilla.casillas) for p in partidas]
            nuevas = [c for c in dict.fromkeys(claves) if c not in self._tablas]
            if nuevas:
                self._tablas |= zip(nuevas, self._calcular(nuevas), strict=True)
            self._tablas = {c: self._tablas[c] for c in dict.fromkeys(claves)}
            return [self._tablas[c] for c in claves]

    def _calcular(self, casillas: list[tuple[int, ...]]) -> list[TablasTurno]:
        planillas = torch.tensor([ranuras_de(c) for c in casillas], device=self.juego.equipo)
        q, estimado, _ = valorar(self.red, self.juego, planillas)
        exacto, (_, _, _, guardar2, guardar3) = self.juego.turno(q)
        q, guardar2, guardar3 = (x.cpu().numpy() for x in (q, guardar2, guardar3))
        return [
            TablasTurno(q[i], (guardar2[i], guardar3[i]), v, e)
            for i, (v, e) in enumerate(zip(estimado.tolist(), exacto.tolist(), strict=True))
        ]

    @staticmethod
    def _anotaciones(partida: Partida, t: TablasTurno) -> list[tuple[int, float]]:
        opciones = []
        for jugada, puntos in partida.anotaciones_legales():
            columna, categoria = divmod((jugada - CANTIDAD_VOLVER_A_TIRAR) // 2, 13)
            opciones.append((jugada, float(t.q[columna * RANURAS + RANURA_DE[categoria, puntos]])))
        return opciones

    def decidir(self, partida: Partida, t: TablasTurno) -> int:
        """La mejor jugada, con las tablas de este turno ya calculadas."""
        jugada, valor = max(self._anotaciones(partida, t), key=lambda o: o[1])
        if partida.tiro < 3:
            guardados = SUBGUARDADOS[INDICE_DADOS[tuple(sorted(partida.dados))]]
            valores = t.guardar[partida.tiro - 1][guardados]
            mejor = int(valores.argmax())
            if valores[mejor] > valor:
                return volver_a_tirar(_posiciones(partida.dados, GUARDADOS[guardados[mejor]]))
        return jugada

    def elegir_lote(self, partidas: list[Partida]) -> list[int]:
        tablas = self.tablas(partidas)
        return [self.decidir(p, t) for p, t in zip(partidas, tablas, strict=True)]

    def elegir(self, partida: Partida) -> int:
        return self.elegir_lote([partida])[0]

    def opciones(self, partida: Partida, t: TablasTurno | None = None) -> list[tuple[int, float]]:
        """Todas las jugadas con su valor, de la mejor a la peor."""
        t = t or self.tablas([partida])[0]
        opciones = self._anotaciones(partida, t)
        if partida.tiro < 3:
            guardados = SUBGUARDADOS[INDICE_DADOS[tuple(sorted(partida.dados))]]
            for g in dict.fromkeys(guardados.tolist()):
                jugada = volver_a_tirar(_posiciones(partida.dados, GUARDADOS[g]))
                opciones.append((jugada, float(t.guardar[partida.tiro - 1][g])))
        return sorted(opciones, key=lambda o: -o[1])

    def en_puntos(self, partida: Partida, valor: float) -> float:
        """Puntaje final esperado: lo que ya tiene más lo que vale la jugada."""
        return partida.total() + valor

    def jugar(self, partidas: list[Partida], al_avanzar=None) -> list[float]:
        """Juega las partidas hasta el final. Devuelve el puntaje "sin suerte" de cada una.

        Es lo que esperaba al empezar más lo que corrigió en cada turno: no incluye la
        suerte de los dados. Su promedio es el mismo que el de los totales, con mucho
        menos ruido (±0,5 en vez de ±7 con 500 partidas).
        """
        sin_suerte = [0.0] * len(partidas)
        for turno in range(1, 53):
            for i, (p, t) in enumerate(zip(partidas, self.tablas(partidas), strict=True)):
                sin_suerte[i] += t.exacto - (t.estimado if turno > 1 else 0)
                while not p.terminada and p.turno == turno:
                    p.aplicar(self.decidir(p, t))
            if al_avanzar and (motivo := al_avanzar(turno)):
                raise InterruptedError(motivo)
        return sin_suerte
