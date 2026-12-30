"""Dilemas de probabilidad: qué chance da cada opción y qué hizo de verdad el modelo.

Las chances son exactas (se cuentan todas las tiradas posibles). Lo que hizo el modelo se
cuenta en sus propias partidas, en las manos donde el dilema apareció. Solo para mirar: no
se usa para entrenar.
"""

from collections import Counter
from functools import lru_cache
from itertools import combinations_with_replacement, product

from generalito.motor.categorias import NOMBRES, Categoria, puntaje
from generalito.motor.jugadas import Anotar, decodificar

E15, E26 = Categoria.ESCALERA_1_5, Categoria.ESCALERA_2_6
FULL, POKER, GENERALA = Categoria.FULL, Categoria.POKER, Categoria.GENERALA


def forma(dados) -> tuple[int, ...]:
    """Cuántos iguales hay: (3, 1, 1) es un trío y dos sueltos."""
    return tuple(sorted(Counter(dados).values(), reverse=True))


@lru_cache(None)
def _tiradas(n: int) -> tuple[tuple[tuple[int, ...], float], ...]:
    conteo = Counter(tuple(sorted(t)) for t in product(range(1, 7), repeat=n))
    return tuple((t, veces / 6**n) for t, veces in conteo.items())


def chance(guardados, *juegos: Categoria) -> float:
    """% de que salga alguno de esos juegos tirando una vez el resto de los dados."""
    guardados = tuple(guardados)
    return 100 * sum(
        prob
        for tirada, prob in _tiradas(5 - len(guardados))
        if any(puntaje(j, guardados + tirada) for j in juegos)
    )


def chance_en_el_turno(juego: Categoria) -> float:
    """% de sacarlo en los 3 tiros, guardando siempre lo que más ayuda a ese juego."""
    manos = list(combinations_with_replacement(range(1, 7), 5))
    valor = {m: float(bool(puntaje(juego, m))) for m in manos}
    hecho = dict(valor)
    for _ in range(2):
        previo, guardar = valor, {}

        def seguir(g, previo=previo, guardar=guardar):
            if g not in guardar:
                guardar[g] = sum(p * previo[tuple(sorted(g + t))] for t, p in _tiradas(5 - len(g)))
            return guardar[g]

        valor = {
            m: hecho[m]
            or max(seguir(tuple(d for i, d in enumerate(m) if x >> i & 1)) for x in range(31))
            for m in manos
        }
    return 100 * sum(p * valor[m] for m, p in _tiradas(5))


def chance_servida(juego: Categoria) -> float:
    """% de que salga servido en alguno de los 3 tiros, tirando siempre los 5."""
    return 100 * (1 - (1 - chance((), juego) / 100) ** 3)


# --- Los dilemas: con un solo tiro por delante y una mano no servida (si no, Servida pesa) ---


def _repetido(dados) -> int:
    return Counter(dados).most_common(1)[0][0]


def _guarda(*forma_pedida):
    return lambda dados, guardados: guardados is not None and forma(guardados) == forma_pedida


def _anota():
    return lambda dados, guardados: guardados is None


def _guarda_justo(*valores):
    return lambda dados, guardados: guardados == valores


def _solo_full(dados, faltan) -> bool:
    return FULL in faltan and not faltan & {POKER, GENERALA}


# pregunta, detalle, ejemplo, (mano, casillas que faltan) → aplica, opciones, juegos a mostrar
# Cada opción: texto, dados que guarda en el ejemplo (None = anota), cómo reconocerla
DILEMAS = [
    (
        "Tenés tres iguales y solo te falta el Full",
        "El Póker, la Generala y ese número ya están usados.",
        "33351",
        lambda d, f: forma(d) == (3, 1, 1) and _solo_full(d, f) and _repetido(d) - 1 not in f,
        [
            ("Guardar 4 y tirar 1", "3335", _guarda(3, 1)),
            ("Guardar los tres y tirar 2", "333", _guarda(3)),
        ],
        (FULL,),
    ),
    (
        "Tenés tres iguales y te faltan el Full y el Póker",
        "",
        "33351",
        lambda d, f: forma(d) == (3, 1, 1) and {FULL, POKER} <= f,
        [
            ("Guardar los tres y tirar 2", "333", _guarda(3)),
            ("Guardar 4 y tirar 1", "3335", _guarda(3, 1)),
        ],
        (FULL, POKER, GENERALA),
    ),
    (
        "Tenés dos pares y te falta el Full",
        "El Póker y la Generala ya están usados.",
        "33551",
        lambda d, f: forma(d) == (2, 2, 1) and _solo_full(d, f),
        [
            ("Guardar los dos pares y tirar 1", "3355", _guarda(2, 2)),
            ("Guardar un par y tirar 3", "55", _guarda(2)),
        ],
        (FULL,),
    ),
    (
        "Tenés el Full armado y también te falta el Póker",
        "",
        "55522",
        lambda d, f: forma(d) == (3, 2) and {FULL, POKER} <= f,
        [
            ("Anotar", None, _anota()),
            ("Romperlo: guardar los tres y tirar 2", "555", _guarda(3)),
        ],
        (FULL, POKER, GENERALA),
    ),
    (
        "Tenés el Póker armado y también te falta la Generala",
        "",
        "55552",
        lambda d, f: forma(d) == (4, 1) and {POKER, GENERALA} <= f,
        [
            ("Tirar el quinto dado", "5555", _guarda(4)),
            ("Anotar", None, _anota()),
        ],
        (POKER, GENERALA),
    ),
    (
        "Te falta un dado para la escalera, y sirve de las dos puntas",
        "Tenés 2-3-4-5 y te faltan las dos escaleras.",
        "23455",
        lambda d, f: len(set(d)) == 4 and {2, 3, 4, 5} <= set(d) and {E15, E26} <= f,
        [("Ir a buscarla: tirar 1", "2345", _guarda_justo(2, 3, 4, 5))],
        (E15, E26),
    ),
    (
        "Te falta un dado para la escalera, y sirve uno solo",
        "Tenés 1-2-3-4 y te falta la Escalera 1-5.",
        "12344",
        lambda d, f: len(set(d)) == 4 and {1, 2, 3, 4} <= set(d) and E15 in f,
        [("Ir a buscarla: tirar 1", "1234", _guarda_justo(1, 2, 3, 4))],
        (E15,),
    ),
]


def _faltan(libres: list[set[int]]) -> set[int]:
    """Lo que se puede anotar guardando dados: Servida no cuenta (exige tirar los 5)."""
    baja, sube, desordenada, _ = libres
    return desordenada | ({min(baja)} if baja else set()) | ({max(sube)} if sube else set())


def resumen(decisiones: list[tuple]) -> dict:
    """`decisiones`: (partida, turno, tiro, dados, jugada, valor) en el orden en que se jugaron."""
    libres: dict[int, list[set[int]]] = {}
    servido: dict[int, bool] = {}  # si los dados de la mesa salieron tirando los 5
    conteos = [Counter() for _ in DILEMAS]
    pares = {valor: [0, 0] for valor in range(1, 7)}  # guardó el par, veces que lo tuvo
    fulls = {valor: [0, 0] for valor in range(1, 7)}  # anotó el Full, veces que lo tuvo
    for partida, _, tiro, dados, jugada, _ in decisiones:
        planilla = libres.setdefault(partida, [set(range(13)) for _ in range(4)])
        accion = decodificar(jugada)
        guardados = None
        if not isinstance(accion, Anotar):
            guardados = tuple(sorted(dados[i] for i in accion.guardar))
        if tiro == 1 and forma(dados) == (2, 1, 1, 1):
            par = _repetido(dados)
            pares[par][0] += guardados == (par, par)
            pares[par][1] += 1
        if tiro == 2 and not servido[partida]:
            faltan = _faltan(planilla)
            for (_, _, _, aplica, opciones, _), conteo in zip(DILEMAS, conteos, strict=True):
                if aplica(dados, faltan):
                    conteo["casos"] += 1
                    for i, (_, _, es) in enumerate(opciones):
                        conteo[i] += es(dados, guardados)
            if forma(dados) == (3, 2) and {FULL, POKER} <= faltan:
                fulls[_repetido(dados)][0] += guardados is None and accion.categoria == FULL
                fulls[_repetido(dados)][1] += 1
        servido[partida] = not guardados
        if guardados is None:
            planilla[accion.columna].discard(int(accion.categoria))

    def pct(parte: int, total: int) -> float | None:
        return round(100 * parte / total, 1) if total else None

    dilemas = []
    for (pregunta, detalle, ejemplo, _, opciones, juegos), conteo in zip(
        DILEMAS, conteos, strict=True
    ):
        filas = []
        for i, (texto, guarda, _) in enumerate(opciones):
            dados = None if guarda is None else tuple(map(int, guarda))
            chances = [] if dados is None else [(j, chance(dados, j)) for j in juegos]
            filas.append(
                {
                    "texto": texto,
                    "chances": [[NOMBRES[j], round(c, 1)] for j, c in chances if c],
                    "modelo_pct": pct(conteo[i], conteo["casos"]),
                }
            )
        dilemas.append(
            {
                "pregunta": pregunta,
                "detalle": detalle,
                "dados": list(map(int, ejemplo)),
                "casos": conteo["casos"],
                "opciones": filas,
            }
        )
    return {
        "dilemas": dilemas,
        "pares": [pct(*pares[valor]) for valor in range(1, 7)],
        "fulls": [pct(*fulls[valor]) for valor in range(1, 7)],
        "turno": [
            {
                "juego": NOMBRES[j],
                "categoria": int(j),
                "turno_pct": round(chance_en_el_turno(j), 1),
                "servida_pct": round(chance_servida(j), 1),
            }
            for j in (FULL, POKER, E15, GENERALA)
        ],
    }
