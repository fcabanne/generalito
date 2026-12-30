"""El juego en lotes: muchas partidas a la vez, con el turno resuelto de forma exacta.

Mismas reglas que `generalito.motor` (`tests/test_red_planilla.py` lo comprueba jugada
por jugada). Una planilla es un vector de 52 casillas con la "ranura" anotada en cada una
(-1 = libre). Las ranuras son los resultados posibles de una casilla: por ejemplo, el 4
puede quedar en X, 4, 8, 12, 16 o 20. Hay 115 por columna y 460 en total.
"""

from collections import Counter
from itertools import combinations, combinations_with_replacement
from math import factorial, prod

import numpy as np
import torch

ILEGAL = -1e9

# --- Dados: 252 tiradas distintas y 210 formas de guardar de 0 a 4 dados ---
DADOS = list(combinations_with_replacement(range(1, 7), 5))
INDICE_DADOS = {d: i for i, d in enumerate(DADOS)}
GUARDADOS = [g for n in range(6) for g in combinations_with_replacement(range(1, 7), n)]
INDICE_GUARDADO = {g: i for i, g in enumerate(GUARDADOS)}
N_GUARDADOS = 210  # los demás guardan los 5: eso es anotar


def _probabilidad(valores: tuple[int, ...]) -> float:
    cuentas = Counter(valores).values()
    return factorial(len(valores)) / prod(factorial(c) for c in cuentas) / 6 ** len(valores)


TRANSICION = np.zeros((N_GUARDADOS, 252))
for _i, _g in enumerate(GUARDADOS[:N_GUARDADOS]):
    for _r in combinations_with_replacement(range(1, 7), 5 - len(_g)):
        TRANSICION[_i, INDICE_DADOS[tuple(sorted(_g + _r))]] += _probabilidad(_r)

# Qué se puede guardar de cada tirada (se rellena con 0: no guardar nada)
SUBGUARDADOS = np.zeros((252, 31), dtype=np.int64)
for _d, _m in enumerate(DADOS):
    _s = {tuple(_m[i] for i in c) for n in range(5) for c in combinations(range(5), n)}
    SUBGUARDADOS[_d, : len(_s)] = sorted(INDICE_GUARDADO[g] for g in _s)

# De cada guardado, los que resultan de soltar un dado más
_HIJOS = np.zeros((462, 5), dtype=np.int64)
for _i, _g in enumerate(GUARDADOS[1:], start=1):
    _h = sorted({INDICE_GUARDADO[_g[:k] + _g[k + 1 :]] for k in range(len(_g))})
    _HIJOS[_i] = _h + [_h[0]] * (5 - len(_h))


def _puntajes_posibles(categoria: int) -> list[int]:
    if categoria < 6:
        return [(categoria + 1) * c for c in range(6)]
    if categoria in (6, 7):
        return [0, 20]
    if categoria in (10, 11):
        return [0, *range(5, 31)]
    base, paso = {8: (30, 3), 9: (40, 4), 12: (50, 5)}[categoria]
    return [0] + [base + paso * a for a in range(1, 7)]


_POR_CATEGORIA = [_puntajes_posibles(k) for k in range(13)]
RANURA_CATEGORIA = np.repeat(np.arange(13), [len(v) for v in _POR_CATEGORIA])
RANURA_PUNTOS = np.concatenate(_POR_CATEGORIA)
PRIMERA = np.cumsum([0] + [len(v) for v in _POR_CATEGORIA[:-1]])  # la X de cada categoría
RANURAS = len(RANURA_PUNTOS)  # 115 por columna

# (categoría, tirada) → ranura; -1 si con esa tirada solo se puede tachar
MAPA = np.full((13, 252), -1)
for _d, _m in enumerate(DADOS):
    _c = Counter(_m)
    _valor, _veces = _c.most_common(1)[0]
    for _k in range(6):
        if _c[_k + 1]:
            MAPA[_k, _d] = PRIMERA[_k] + _c[_k + 1]
    if _m in ((1, 2, 3, 4, 5), (2, 3, 4, 5, 6)):
        _k = 5 + _m[0]
        MAPA[_k, _d] = PRIMERA[_k] + 1
    if sorted(_c.values()) == [2, 3]:
        MAPA[8, _d] = PRIMERA[8] + _valor
    if _veces == 4:
        MAPA[9, _d] = PRIMERA[9] + _valor
    if _veces == 5:
        MAPA[12, _d] = PRIMERA[12] + _valor
    for _k in (10, 11):
        MAPA[_k, _d] = PRIMERA[_k] + sum(_m) - 4


class Juego:
    """Tablas del juego y cálculo del turno, en CPU o en la placa de video."""

    def __init__(self, equipo: str = "cpu") -> None:
        def entero(a):
            return torch.as_tensor(np.asarray(a), dtype=torch.long, device=equipo)

        self.equipo = equipo
        self.transicion = torch.as_tensor(TRANSICION, dtype=torch.float32, device=equipo)
        self.acumulada = self.transicion.double().cumsum(1)
        self.acumulada[:, -1] = 1.0
        self.subguardados, self.hijos = entero(SUBGUARDADOS), entero(_HIJOS)
        tamanos = np.array([len(g) for g in GUARDADOS])
        self.niveles = [
            (int(np.argmax(tamanos == n)), int(np.sum(tamanos <= n))) for n in range(1, 6)
        ]
        self.categoria, self.primera = entero(RANURA_CATEGORIA), entero(PRIMERA)
        self.puntos = torch.as_tensor(RANURA_PUNTOS, dtype=torch.float32, device=equipo)
        self.columna = torch.arange(4, device=equipo).repeat_interleave(RANURAS)
        self.casilla = self.columna * 13 + self.categoria.repeat(4)  # de cada una de las 460
        self.puntos4 = self.puntos.repeat(4)
        self.mapa = entero(np.where(MAPA < 0, RANURAS, MAPA))
        self.inicio_columna = (torch.arange(52, device=equipo) // 13) * RANURAS

    def vacias(self, n: int) -> torch.Tensor:
        return torch.full((n, 52), -1, dtype=torch.long, device=self.equipo)

    def anotar(self, planillas: torch.Tensor, ranuras: torch.Tensor) -> None:
        filas = torch.arange(len(planillas), device=self.equipo)
        planillas[filas, self.casilla[ranuras]] = ranuras % RANURAS

    def legales(self, planillas: torch.Tensor) -> tuple[torch.Tensor, torch.Tensor]:
        """(N, 460): qué anotaciones admite cada planilla y cuánto sube el total con cada una."""
        n = len(planillas)
        libre = (planillas < 0).view(n, 4, 13)
        habilitada = libre.clone()
        habilitada[:, 0] &= libre[:, 0].cumsum(1) == 1
        habilitada[:, 1] &= libre[:, 1].flip(1).cumsum(1).flip(1) == 1
        legal = habilitada.view(n, 52)[:, self.casilla].view(n, 4, RANURAS)
        v = torch.where(planillas >= 0, self.puntos[planillas.clamp(min=0)], 0.0).view(n, 4, 13)
        menor, mayor = v[:, :, 10, None], v[:, :, 11, None]
        r = self.puntos
        legal &= ~((self.categoria == 10) & (r > 0) & (mayor > 0) & (r >= mayor))
        legal &= ~((self.categoria == 11) & (r > 0) & (menor > 0) & (r <= menor))
        suma = v[:, :, :6].sum(2, keepdim=True)
        bonus = 30.0 * ((self.categoria < 6) & (suma < 60) & (suma + r >= 60))
        return legal.view(n, -1), (r + bonus).view(n, -1)

    def _esperado(self, servida: torch.Tensor, normal: torch.Tensor) -> torch.Tensor:
        """Valor de cada forma de guardar, con probabilidades exactas."""
        e = normal @ self.transicion.T
        e[:, 0] = servida @ self.transicion[0]  # no guardar nada es un tiro servido
        return e

    def _mejor_guardado(self, e: torch.Tensor) -> torch.Tensor:
        """Para cada tirada, el valor de su mejor forma de guardar."""
        m = torch.empty(len(e), 462, device=e.device)
        m[:, 0] = e[:, 0]
        for a, b in self.niveles:
            m[:, a:b] = m[:, self.hijos[a:b].reshape(-1)].view(len(e), b - a, 5).amax(2)
            if a < N_GUARDADOS:
                m[:, a:b] = torch.maximum(m[:, a:b], e[:, a:b])
        return m[:, N_GUARDADOS:]

    def turno(self, q: torch.Tensor):
        """Resuelve el turno entero (3 tiros) sabiendo cuánto vale cada anotación.

        `q` es (N, 460), con ILEGAL donde no se puede. Devuelve el valor esperado exacto
        del turno jugado de la mejor forma, y las tablas para jugarlo.
        """
        n = len(q)
        por_columna = q.view(n, 4, RANURAS)
        nada = q.new_full((n, 1), ILEGAL)

        def anotando(columna):
            x = torch.cat([columna, nada], 1)[:, self.mapa.reshape(-1)]
            return x.view(n, 13, 252).amax(1)

        tachar = por_columna[:, :, self.primera].amax((1, 2))[:, None]
        normal = torch.maximum(anotando(por_columna[:, :3].amax(1)), tachar)
        servida = torch.maximum(anotando(por_columna[:, 3]), normal)
        guardar3 = self._esperado(servida, normal)
        seguir = self._mejor_guardado(guardar3)
        guardar2 = self._esperado(torch.maximum(servida, seguir), torch.maximum(normal, seguir))
        primer_tiro = torch.maximum(servida, self._mejor_guardado(guardar2))
        return primer_tiro @ self.transicion[0], (q, servida, normal, guardar2, guardar3)

    def _tirar(self, guardado: torch.Tensor) -> torch.Tensor:
        azar = torch.rand(len(guardado), 1, dtype=torch.float64, device=self.equipo)
        return torch.searchsorted(self.acumulada[guardado], azar).squeeze(1).clamp(max=251)

    def jugar(self, tablas, tienta: torch.Tensor | None = None) -> torch.Tensor:
        """Tira los dados y juega el turno. Devuelve la ranura (0 a 459) que anota cada una.

        En las partidas marcadas en `tienta` sortea dónde anotar: cuanto menos cree que
        pierde con una opción, más chance tiene (a 10 puntos menos, un tercio de la chance).
        """
        q, servida, normal, guardar2, guardar3 = tablas
        n = len(q)
        filas = torch.arange(n, device=self.equipo)
        dados = self._tirar(torch.zeros(n, dtype=torch.long, device=self.equipo))
        es_servido = torch.ones(n, dtype=torch.bool, device=self.equipo)
        listo = torch.zeros_like(es_servido)
        for guardar in (guardar2, guardar3):
            valor, cual = guardar.gather(1, self.subguardados[dados]).max(1)
            anotar = torch.where(es_servido, servida[filas, dados], normal[filas, dados])
            listo = listo | (anotar >= valor)
            guardado = self.subguardados[dados, cual]
            dados = torch.where(listo, dados, self._tirar(guardado))
            es_servido = torch.where(listo, es_servido, guardado == 0)
        valores, ranuras = self.opciones(q, dados, es_servido)
        cual = valores.argmax(1, keepdim=True)
        if tienta is not None and tienta.any():
            chances = torch.softmax(valores[tienta] / 10, 1)
            cual[tienta] = torch.multinomial(chances, 1)
        return ranuras.gather(1, cual).squeeze(1)

    def al_azar(self, q: torch.Tensor) -> torch.Tensor:
        """Una anotación legal cualquiera: primero sortea la casilla y después el puntaje."""
        legal = (q > ILEGAL / 2).float()
        por_casilla = q.new_zeros(len(q), 52).index_add_(1, self.casilla, legal)
        return torch.multinomial(legal / por_casilla[:, self.casilla].clamp(min=1), 1).squeeze(1)

    def opciones(self, q, dados, es_servido):
        """Valor y ranura de las 52 formas de anotar y las 52 de tachar con esos dados."""
        n = len(dados)
        inicio = (torch.arange(4, device=self.equipo) * RANURAS).repeat_interleave(13)
        anotar = self.mapa[:, dados].T.repeat(1, 4)
        puede = anotar < RANURAS
        puede[:, 39:] &= es_servido[:, None]
        anotar = torch.where(puede, anotar + inicio, 0)
        tachar = (self.primera.repeat(4) + inicio).expand(n, -1)
        valores = torch.cat(
            [q.gather(1, anotar).masked_fill(~puede, ILEGAL), q.gather(1, tachar)], 1
        )
        return valores, torch.cat([anotar, tachar], 1)
