"""Las chances exactas y el conteo de lo que hizo el modelo."""

import pytest

from generalito.motor import FuenteAzar, Partida
from generalito.motor.categorias import Categoria
from generalito.motor.jugadas import anotar, volver_a_tirar
from generalito.motor.planilla import Columna
from generalito.probabilidades import (
    DILEMAS,
    chance,
    chance_en_el_turno,
    chance_servida,
    resumen,
)

FULL, POKER, GENERALA = Categoria.FULL, Categoria.POKER, Categoria.GENERALA


def test_chances_de_un_tiro():
    # Contadas a mano: con 3-3-3 hacen falta dos iguales que no sean 3 (5 de 36)
    assert chance((3, 3, 3), FULL) == pytest.approx(100 * 5 / 36)
    assert chance((3, 3, 3, 5), FULL) == pytest.approx(100 / 6)
    assert chance((3, 3, 5, 5), FULL) == pytest.approx(100 / 3)
    assert chance((3, 3, 3), POKER) == pytest.approx(100 * 10 / 36)
    assert chance((3, 3, 3), GENERALA) == pytest.approx(100 / 36)
    escaleras = (Categoria.ESCALERA_1_5, Categoria.ESCALERA_2_6)
    assert chance((2, 3, 4, 5), *escaleras) == pytest.approx(100 / 3)


def test_chances_del_turno():
    assert chance_en_el_turno(GENERALA) == pytest.approx(4.603, abs=0.001)  # valor conocido
    assert chance_servida(GENERALA) == pytest.approx(100 * (1 - (1 - 6 / 6**5) ** 3))
    assert chance_en_el_turno(FULL) > chance_servida(FULL)


def test_los_ejemplos_son_del_dilema():
    todas = set(range(13))
    faltan = [{8}, todas, {8}, todas, todas, todas, todas]
    for (_, _, ejemplo, aplica, opciones, _), f in zip(DILEMAS, faltan, strict=True):
        dados = tuple(map(int, ejemplo))
        assert aplica(dados, f)
        for _, guarda, es in opciones:
            assert es(dados, None if guarda is None else tuple(map(int, guarda)))


def _decision(turno, tiro, dados, jugada, partida=0):
    return (partida, turno, tiro, dados, jugada, None)


def test_cuenta_solo_manos_no_servidas_y_lo_que_falta():
    dados = (3, 3, 3, 5, 1)
    guardar_tres, guardar_cuatro = volver_a_tirar((0, 1, 2)), volver_a_tirar((0, 1, 2, 3))
    full = anotar(Columna.DESORDENADA, FULL)
    decisiones = [
        _decision(1, 1, dados, guardar_tres),
        _decision(1, 2, dados, guardar_tres),  # cuenta: guardó 3 y tiró 2
        _decision(1, 3, dados, full),
        _decision(2, 1, dados, volver_a_tirar(())),
        _decision(2, 2, dados, guardar_cuatro),  # no cuenta: la mano salió servida
        _decision(2, 3, dados, anotar(Columna.DESORDENADA, POKER)),
        _decision(3, 1, dados, guardar_tres),
        # no cuenta: ya usó Full y Póker en Desordenada, y en Baja y Sube no son los próximos
        _decision(3, 2, dados, guardar_tres),
        # otra partida, intercalada: tiene su propia planilla
        _decision(1, 1, dados, guardar_tres, partida=1),
        _decision(1, 2, dados, guardar_cuatro, partida=1),
    ]
    dilema = resumen(decisiones)["dilemas"][1]
    assert dilema["casos"] == 2
    assert [o["modelo_pct"] for o in dilema["opciones"]] == [50.0, 50.0]


def test_anda_con_partidas_enteras():
    import random

    rng = random.Random(0)
    decisiones = []
    for i in range(20):
        p = Partida(FuenteAzar(i))
        while not p.terminada:
            jugada = rng.choice(p.jugadas_legales())
            decisiones.append((i, p.turno, p.tiro, p.dados, jugada, None))
            p.aplicar(jugada)
    r = resumen(decisiones)
    assert len(r["dilemas"]) == len(DILEMAS) and len(r["pares"]) == len(r["fulls"]) == 6
    assert [t["juego"] for t in r["turno"]] == ["Full", "Póker", "Escalera 1-5", "Generala"]
