"""Las preguntas al modelo: qué cuenta cada una y qué prohíbe cada costumbre."""

import pytest
import torch

from generalito.agente.red_planilla import JugadorPlanilla, RedPlanilla
from generalito.agente.turno import Juego
from generalito.motor import FuenteAzar, FuenteGuionada, Partida
from generalito.motor.categorias import Categoria
from generalito.motor.jugadas import anotar, volver_a_tirar
from generalito.motor.planilla import Columna
from generalito.preguntas import COSTUMBRES, Opcion, buenas_y_malas, costumbres, lo_que_hace

BAJA, SUBE, DESORDENADA, SERVIDA = Columna
FULL, GENERALA, MAYOR = Categoria.FULL, Categoria.GENERALA, Categoria.MAYOR
E15, E26 = Categoria.ESCALERA_1_5, Categoria.ESCALERA_2_6
PROHIBE = dict(COSTUMBRES)


def tachar(columna, categoria) -> int:
    return anotar(columna, categoria, tachar=True)


def _partida(*dados, tiro=1, servido=True) -> Partida:
    p = Partida(FuenteGuionada(list(dados)))
    p.tiro, p.ultimo_tiro_servido = tiro, servido
    return p


def _prohibidas(costumbre: str, p: Partida, *jugadas) -> list[bool]:
    return [bool(PROHIBE[costumbre](p, Opcion(p, j))) for j in jugadas]


def test_generala_de_sube():
    p = _partida(1, 2, 2, 4, 6)
    jugadas = tachar(SUBE, GENERALA), tachar(SERVIDA, GENERALA), volver_a_tirar(())
    assert _prohibidas("No tachar nunca la Generala de Sube", p, *jugadas) == [True, False, False]


def test_quedarse_con_los_iguales():
    p = _partida(1, 2, 2, 4, 6)
    jugadas = volver_a_tirar((1, 2)), volver_a_tirar((1,)), volver_a_tirar(()), anotar(BAJA, 0)
    esperado = [False, True, True, False]
    assert _prohibidas("Quedarse siempre con los iguales", p, *jugadas) == esperado
    assert _prohibidas("No volver a tirar los cinco", p, *jugadas) == [False, False, True, False]
    sin_iguales = _partida(1, 2, 3, 4, 6)
    assert not any(_prohibidas("Quedarse siempre con los iguales", sin_iguales, volver_a_tirar(())))


def test_tachar_pudiendo_anotar_y_mayor_flojo():
    p = _partida(1, 2, 2, 4, 6)
    jugadas = tachar(SERVIDA, GENERALA), anotar(BAJA, 0), anotar(DESORDENADA, MAYOR)
    texto = "No tachar nunca si se puede anotar algo"
    assert _prohibidas(texto, p, *jugadas) == [True, False, False]
    assert _prohibidas("Anotar el Mayor solo con 25 o más", p, *jugadas) == [False, False, True]
    p = _partida(5, 5, 5, 5, 6)
    assert _prohibidas("Anotar el Mayor solo con 25 o más", p, jugadas[2]) == [False]


def test_escalera():
    texto = "Con cuatro seguidos, ir siempre a la escalera"
    p = _partida(2, 3, 4, 5, 5, tiro=2)
    jugadas = volver_a_tirar((0, 1, 2, 3)), volver_a_tirar((3, 4)), anotar(DESORDENADA, 4)
    assert _prohibidas(texto, p, *jugadas) == [False, True, True]
    p.tiro = 3  # sin tiros por delante no hay nada que buscar
    assert _prohibidas(texto, p, jugadas[2]) == [False]
    p.tiro = 2
    for escalera in (E15, E26):  # sin dónde anotarla, tampoco
        p.planilla.anotar(DESORDENADA, escalera, 0)
    assert _prohibidas(texto, p, jugadas[1]) == [False]
    armada = _partida(2, 3, 4, 5, 6)
    jugadas = anotar(DESORDENADA, E26), anotar(SERVIDA, E26), volver_a_tirar(())
    assert _prohibidas(texto, armada, *jugadas) == [False, False, True]


def test_full_y_servido():
    p = _partida(5, 5, 5, 2, 2)
    en_desordenada, en_servida = anotar(DESORDENADA, FULL), anotar(SERVIDA, FULL)
    jugadas = en_desordenada, en_servida, volver_a_tirar((0, 1, 2))
    assert _prohibidas("Anotar siempre el Full", p, *jugadas) == [False, False, True]
    assert _prohibidas("Anotar siempre un juego servido", p, *jugadas) == [True, False, True]
    p.ultimo_tiro_servido = False
    jugadas = en_desordenada, volver_a_tirar((0, 1, 2))
    assert _prohibidas("Anotar siempre un juego servido", p, *jugadas) == [False, False]


def test_buenas_y_malas_reparte_toda_la_diferencia():
    def partida(casillas: dict) -> dict:
        lista = [casillas.get(i, 0) for i in range(52)]
        bonus = 30 * (sum(lista[:6]) >= 60)
        return {"total": sum(lista) + bonus, "casillas": lista}

    numeros = {0: 3, 1: 6, 2: 9, 3: 12, 4: 15, 5: 18}  # 63 en Baja: suma el Bonus
    partidas = [partida(numeros | {12: 80})] + [partida({8: 33})] * 4
    r = buenas_y_malas(partidas)
    assert (r["malas"], r["buenas"]) == (33, 63 + 30 + 80)
    partes = {n: b - a for n, a, b in r["partes"]}
    assert partes == {
        "Generalas": 80,
        "Números": 63,
        "Bonus": 30,
        "Póker": 0,
        "Escaleras": 0,
        "Menor y Mayor": 0,
        "Full": -33,
    }
    assert sum(partes.values()) == r["buenas"] - r["malas"]
    assert [(g["cuantas"], g["pct"], g["promedio"]) for g in r["generalas"]] == [
        (0, 80, 33),
        (1, 20, 173),
    ]


def test_lo_que_hace():
    dados = (1, 1, 6, 6, 6)
    decisiones = []
    for i in range(10):
        # Le toca el 1 de Baja con dos unos: 8 veces lo anota y 2 lo tacha
        jugada = anotar(BAJA, 0) if i < 8 else tachar(BAJA, 0)
        decisiones.append((i, 1, 3, dados, jugada, 2 if i < 8 else 0))
        decisiones.append((i, 2, 3, dados, tachar(SUBE, GENERALA), 0))
        # Ahora en Sube toca el Mayor: con 20 lo anota
        decisiones.append((i, 3, 3, dados, anotar(SUBE, MAYOR), 20))
    r = lo_que_hace(decisiones)
    assert r["dos_iguales"][0] == [80, None]
    assert dict((s, mayor) for s, _, mayor in r["sumas"])[20] == 100
    assert r["entregas"][0] == {
        "turnos": [1, 5],
        "por_partida": 1.2,
        "casillas": [["Generala de Sube", 83], ["1 de Baja", 17]],
    }


@pytest.fixture(scope="module")
def jugador():
    torch.manual_seed(0)
    torch.set_num_threads(1)  # con tan pocas partidas, repartir el trabajo solo demora
    juego = Juego()
    return JugadorPlanilla(RedPlanilla(juego, (16, 8, 16, 8)).eval(), juego)


def test_costumbres(jugador):
    avances = []
    r = costumbres(jugador, 4, 1, lambda: avances.append(1))
    assert len(avances) == 52 * 9
    assert r["partidas"] == 4 and len(r["parejas_pct"]) == 3
    assert {texto for texto, *_ in r["lista"]} == set(PROHIBE)
    assert r["lista"] == sorted(r["lista"], key=lambda x: -x[1])


def test_opciones_con_las_tablas_ya_calculadas(jugador):
    p = Partida(FuenteAzar(3))
    t = jugador.tablas([p])[0]
    assert jugador.opciones(p, t) == jugador.opciones(p)


def test_corta_si_se_lo_piden(jugador):
    with pytest.raises(InterruptedError, match="basta"):
        costumbres(jugador, 2, 1, lambda: "basta")
