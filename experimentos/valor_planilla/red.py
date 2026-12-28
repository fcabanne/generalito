"""La red: mira una planilla y estima cuántos puntos faltan sumar. Nada más.

Entrada cruda: qué hay en cada una de las 52 casillas. No recibe dados ni sumas ya
hechas: los dados los resuelve `Juego.turno` con probabilidades exactas.
"""

import math

import torch
from juego import ILEGAL, RANURAS, Juego
from torch import nn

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


def turno_con_cautela(juego: Juego, q, v, cautela: float):
    """El turno exacto, maximizando el promedio (0) o cuidando también la dispersión (> 0).

    Con cautela usa utilidad exponencial: la única forma de medir el riesgo que se puede
    calcular exacta turno a turno. Devuelve el valor en puntos y las tablas para jugar.
    """
    if cautela == 0:
        return juego.turno(q)
    exponente = (-cautela * (q - v[:, None])).clamp(-12, 9)
    utilidad = torch.where(q > ILEGAL / 10, -torch.exp(exponente), ILEGAL)
    valor, tablas = juego.turno(utilidad)
    return v - torch.log(-valor) / cautela, tablas


def guardar(red: RedPlanilla, ruta, **datos) -> None:
    torch.save({"pesos": red.state_dict(), "dims": red.dims, **datos}, ruta)


def cargar(ruta, juego: Juego) -> tuple[RedPlanilla, dict]:
    datos = torch.load(ruta, map_location=juego.equipo)
    red = RedPlanilla(juego, datos["dims"]).to(juego.equipo)
    red.load_state_dict(datos["pesos"])
    return red, datos
