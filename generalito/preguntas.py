"""Preguntas al modelo: qué hace en sus partidas y cuánto le cuesta cada costumbre.

Las respuestas salen de contar sus propias decisiones. Las costumbres se miden obligándolo a
respetarlas y mirando cuánto pierde. Solo para mirar: no se usa para entrenar.
"""

import statistics
from collections import Counter

from generalito.motor import FuenteReservada, Partida
from generalito.motor.categorias import NOMBRES, Categoria
from generalito.motor.jugadas import CANTIDAD_VOLVER_A_TIRAR, Anotar, decodificar
from generalito.motor.planilla import NOMBRES_COLUMNAS, Columna

E15, E26 = Categoria.ESCALERA_1_5, Categoria.ESCALERA_2_6
FULL, POKER, GENERALA = Categoria.FULL, Categoria.POKER, Categoria.GENERALA
MENOR, MAYOR = Categoria.MENOR, Categoria.MAYOR
JUEGOS = (E15, E26, FULL, POKER, GENERALA)

# --- Las partidas buenas y las malas ---

PARTES = [
    ("Generalas", (GENERALA,)),
    ("Póker", (POKER,)),
    ("Escaleras", (E15, E26)),
    ("Números", tuple(range(6))),
    ("Full", (FULL,)),
    ("Menor y Mayor", (MENOR, MAYOR)),
]


def _bonus(casillas) -> int:
    return sum(30 for c in range(4) if sum(max(0, v) for v in casillas[c * 13 : c * 13 + 6]) >= 60)


def buenas_y_malas(partidas: list[dict]) -> dict:
    """De dónde salen los puntos que separan al mejor 20% del peor 20%."""
    orden = sorted(partidas, key=lambda p: p["total"])
    quinto = max(1, len(orden) // 5)
    malas, buenas = orden[:quinto], orden[-quinto:]

    def puntos(grupo, categorias) -> float:
        return statistics.fmean(
            sum(p["casillas"][c * 13 + k] for c in range(4) for k in categorias) for p in grupo
        )

    partes = [[nombre, puntos(malas, ks), puntos(buenas, ks)] for nombre, ks in PARTES]
    partes.append(
        ["Bonus", *(statistics.fmean(_bonus(p["casillas"]) for p in g) for g in (malas, buenas))]
    )
    partes.sort(key=lambda x: x[1] - x[2])
    por_generalas: dict[int, list[int]] = {}
    for p in partidas:
        cuantas = sum(p["casillas"][c * 13 + GENERALA] > 0 for c in range(4))
        por_generalas.setdefault(min(cuantas, 3), []).append(p["total"])
    return {
        "malas": round(statistics.fmean(p["total"] for p in malas), 1),
        "buenas": round(statistics.fmean(p["total"] for p in buenas), 1),
        "partes": [[n, round(a, 1), round(b, 1)] for n, a, b in partes],
        "generalas": [
            {
                "cuantas": k,
                "pct": round(100 * len(t) / len(partidas), 1),
                "promedio": round(statistics.fmean(t), 1),
            }
            for k, t in sorted(por_generalas.items())
        ],
    }


# --- Lo que hace en sus partidas ---

TRAMOS = [(1, 5), (6, 13), (14, 26), (27, 39), (40, 52)]
SUMAS = range(16, 31)


def lo_que_hace(decisiones: list[tuple]) -> dict:
    """`decisiones`: (partida, turno, tiro, dados, jugada, valor) en el orden en que se jugaron."""
    libres: dict[int, list[set[int]]] = {}
    entregas = [Counter() for _ in TRAMOS]
    dos = {(c, n): [0, 0] for c in (0, 1) for n in range(6)}  # lo anotó, veces que le pasó
    sumas = {(k, s): [0, 0] for k in (MENOR, MAYOR) for s in SUMAS}
    for partida, turno, tiro, dados, jugada, valor in decisiones:
        planilla = libres.setdefault(partida, [set(range(13)) for _ in range(4)])
        accion = decodificar(jugada)
        anota = isinstance(accion, Anotar)
        aca = (accion.columna, accion.categoria) if anota and valor > 0 else None
        if tiro == 3:
            for c, toca in ((Columna.BAJA, min), (Columna.SUBE, max)):
                if not planilla[c]:
                    continue
                n = toca(planilla[c])
                if n < 6 and dados.count(n + 1) == 2:
                    dos[c, n][0] += aca == (c, n)
                    dos[c, n][1] += 1
                if c == Columna.SUBE and (n, sum(dados)) in sumas:
                    sumas[n, sum(dados)][0] += aca == (c, n)
                    sumas[n, sum(dados)][1] += 1
        if anota:
            planilla[accion.columna].discard(int(accion.categoria))
            if valor == 0:
                i = next(i for i, (_, hasta) in enumerate(TRAMOS) if turno <= hasta)
                entregas[i][int(accion.columna), int(accion.categoria)] += 1

    def pct(par) -> float | None:
        return round(100 * par[0] / par[1], 1) if par[1] >= 5 else None

    n = max(1, len(libres))
    return {
        "entregas": [
            {
                "turnos": list(tramo),
                "por_partida": round(sum(conteo.values()) / n, 1),
                "casillas": [
                    [
                        f"{NOMBRES[k]} de {NOMBRES_COLUMNAS[c]}",
                        round(100 * v / sum(conteo.values())),
                    ]
                    for (c, k), v in conteo.most_common(3)
                ],
            }
            for tramo, conteo in zip(TRAMOS, entregas, strict=True)
        ],
        "dos_iguales": [[pct(dos[c, n]) for c in (0, 1)] for n in range(6)],
        "sumas": [[s, pct(sumas[MENOR, s]), pct(sumas[MAYOR, s])] for s in SUMAS],
    }


# --- Las costumbres: qué le prohíbe cada una ---


class Opcion:
    """Una jugada, con los puntos que anota o los dados que guarda."""

    __slots__ = ("accion", "guarda", "puntos")

    def __init__(self, partida: Partida, jugada: int) -> None:
        self.accion = decodificar(jugada)
        self.guarda = self.puntos = None
        if isinstance(self.accion, Anotar):
            self.puntos = 0
            if not self.accion.tachar:
                self.puntos = dict(partida.anotaciones_legales())[jugada]
        else:
            self.guarda = tuple(sorted(partida.dados[i] for i in self.accion.guardar))

    def anota(self, *categorias, columna=None) -> bool:
        """Si anota con puntos alguna de esas categorías."""
        return (
            bool(self.puntos)
            and self.accion.categoria in categorias
            and columna in (None, self.accion.columna)
        )


def _se_puede(partida: Partida, *categorias, columna=None) -> bool:
    """Si hay dónde anotar con puntos alguna de esas categorías."""
    for jugada, puntos in partida.anotaciones_legales():
        c, k = divmod((jugada - CANTIDAD_VOLVER_A_TIRAR) // 2, 13)
        if puntos > 0 and k in categorias and columna in (None, c):
            return True
    return False


def _tacha_generala_de_sube(p, o) -> bool:
    return o.puntos == 0 and (o.accion.columna, o.accion.categoria) == (Columna.SUBE, GENERALA)


def _suelta_iguales(p, o) -> bool:
    cuenta = Counter(p.dados)
    veces = max(cuenta.values())
    if o.guarda is None or veces < 2:
        return False
    return o.guarda.count(max(v for v, c in cuenta.items() if c == veces)) < veces


def _tacha_pudiendo_anotar(p, o) -> bool:
    return o.puntos == 0 and _se_puede(p, *range(13))


def _tira_los_cinco(p, o) -> bool:
    return o.guarda == ()


def _mayor_flojo(p, o) -> bool:
    return o.anota(MAYOR) and o.puntos < 25


def _deja_la_escalera(p, o) -> bool:
    if _se_puede(p, E15, E26):
        return not o.anota(E15, E26)
    if p.tiro == 3:
        return False
    toca = {k for c in range(3) for k in p.planilla.casillas_habilitadas(Columna(c))}
    sirven = {
        (a, a + 1, a + 2, a + 3)
        for a in (1, 2, 3)
        if {a, a + 1, a + 2, a + 3} <= set(p.dados)
        and ((a <= 2 and E15 in toca) or (a >= 2 and E26 in toca))
    }
    return bool(sirven) and o.guarda not in sirven


def _deja_el_full(p, o) -> bool:
    return _se_puede(p, FULL) and not o.anota(FULL)


def _deja_lo_servido(p, o) -> bool:
    servida = Columna.SERVIDA
    return _se_puede(p, *JUEGOS, columna=servida) and not o.anota(*JUEGOS, columna=servida)


COSTUMBRES = [
    ("No tachar nunca la Generala de Sube", _tacha_generala_de_sube),
    ("Quedarse siempre con los iguales", _suelta_iguales),
    ("No tachar nunca si se puede anotar algo", _tacha_pudiendo_anotar),
    ("No volver a tirar los cinco", _tira_los_cinco),
    ("Anotar el Mayor solo con 25 o más", _mayor_flojo),
    ("Con cuatro seguidos, ir siempre a la escalera", _deja_la_escalera),
    ("Anotar siempre el Full", _deja_el_full),
    ("Anotar siempre un juego servido", _deja_lo_servido),
]


def _jugar(jugador, partidas: list[Partida], prohibe, al_avanzar, parejas=None) -> list[float]:
    """Juega respetando la costumbre. Devuelve el puntaje "sin suerte" de cada partida."""
    puntaje = [0.0] * len(partidas)
    for turno in range(1, 53):
        for i, (p, t) in enumerate(zip(partidas, jugador.tablas(partidas), strict=True)):
            puntaje[i] += t.exacto - (t.estimado if turno > 1 else 0)
            while not p.terminada and p.turno == turno:
                jugada = jugador.decidir(p, t)
                if parejas is not None:
                    valores = [v for _, v in jugador.opciones(p, t)]
                    if len(valores) > 1:
                        parejas[p.tiro - 1].append(valores[0] - valores[1] < 1)
                elif prohibe(p, Opcion(p, jugada)):
                    # La mejor que respeta la costumbre; si no hay ninguna, juega como siempre
                    opciones = jugador.opciones(p, t)
                    puede = (o for o in opciones if not prohibe(p, Opcion(p, o[0])))
                    otra, valor = next(puede, opciones[0])
                    puntaje[i] -= opciones[0][1] - valor
                    jugada = otra
                p.aplicar(jugada)
        if al_avanzar and (motivo := al_avanzar()):
            raise InterruptedError(motivo)
    return puntaje


def costumbres(jugador, cuantas: int, semilla: int, al_avanzar=None) -> dict:
    """Cuántos puntos pierde un modelo nuevo si se lo obliga a respetar cada costumbre.

    Todas se miden con los mismos dados. Es lo que le cuesta a él, que no se adapta: sigue
    creyendo que en el turno siguiente va a poder jugar libre.
    """

    def dados() -> list[Partida]:
        return [Partida(FuenteReservada(semilla, i)) for i in range(cuantas)]

    parejas: list[list[bool]] = [[], [], []]
    libre = _jugar(jugador, dados(), None, al_avanzar, parejas)
    lista = []
    for texto, prohibe in COSTUMBRES:
        con = _jugar(jugador, dados(), prohibe, al_avanzar)
        pierde = [a - b for a, b in zip(libre, con, strict=True)]
        error = 1.96 * statistics.pstdev(pierde) / len(pierde) ** 0.5
        lista.append([texto, round(statistics.fmean(pierde), 1), round(error, 1)])
    lista.sort(key=lambda x: -x[1])
    return {
        "partidas": cuantas,
        "lista": lista,
        # % de decisiones donde las dos mejores jugadas difieren en menos de 1 punto, por tiro
        "parejas_pct": [round(100 * statistics.fmean(p), 1) for p in parejas],
    }
