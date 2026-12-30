"""El entrenamiento nuevo: turno exacto, red de la planilla y jugador (DECISIONES 2026-12-28)."""

import json
import random

import pytest

torch = pytest.importorskip("torch")

from generalito.agente.red_planilla import (  # noqa: E402
    RANURA_DE,
    JugadorPlanilla,
    RedPlanilla,
    cargar,
    es_de_planilla,
    guardar,
    ranuras_de,
    valorar,
)
from generalito.agente.turno import RANURAS, Juego  # noqa: E402
from generalito.motor import FuenteAzar, Partida  # noqa: E402
from generalito.motor.jugadas import CANTIDAD_VOLVER_A_TIRAR  # noqa: E402

DIMS = (16, 8, 16, 8)


@pytest.fixture(scope="module")
def juego():
    return Juego()


@pytest.fixture(scope="module")
def red(juego):
    """Red chica con números al azar: alcanza para probar las cuentas."""
    torch.manual_seed(1)
    red = RedPlanilla(juego, DIMS)
    with torch.no_grad():
        for p in red.parameters():
            p.add_(0.05 * torch.randn_like(p))
    return red.eval()


def test_anotaciones_y_puntos_iguales_a_los_del_motor(juego):
    """Partidas al azar: en cada mano, lo que permite y lo que suma coincide con el motor."""
    rng = random.Random(7)
    for semilla in range(6):
        partida = Partida(FuenteAzar(semilla))
        while not partida.terminada:
            planilla = torch.tensor([ranuras_de(partida.planilla.casillas)])
            legal, puntos = juego.legales(planilla)
            for jugada, valor in partida.anotaciones_legales():
                casilla = (jugada - CANTIDAD_VOLVER_A_TIRAR) // 2
                columna, categoria = divmod(casilla, 13)
                ranura = columna * RANURAS + RANURA_DE[categoria, valor]
                assert legal[0, ranura]
                antes = partida.total()
                copia = list(partida.planilla.casillas)
                partida.planilla.casillas[casilla] = valor
                assert puntos[0, ranura].item() == partida.total() - antes
                partida.planilla.casillas = copia
            partida.aplicar(rng.choice(partida.jugadas_legales()))


def test_el_valor_del_turno_es_el_promedio_de_jugarlo(juego, red):
    """Jugar muchas veces el mismo turno da, en promedio, el valor calculado exacto."""
    torch.manual_seed(0)
    n = 40_000
    q, _, _ = valorar(red, juego, juego.vacias(1))
    valor, _ = juego.turno(q)
    muchos = q.expand(n, -1)
    _, tablas = juego.turno(muchos)
    logrado = muchos.gather(1, juego.jugar(tablas)[:, None])
    error = 4 * logrado.std().item() / n**0.5
    assert logrado.mean().item() == pytest.approx(valor.item(), abs=error)


def test_el_atajo_de_la_red_da_lo_mismo_que_la_cuenta_entera(juego, red):
    planillas = juego.vacias(3)
    q, _, puntos = valorar(red, juego, planillas)
    legal, _ = juego.legales(planillas)
    for ranura in legal[0].nonzero().flatten().tolist()[::7]:
        despues = planillas[:1].clone()
        juego.anotar(despues, torch.tensor([ranura]))
        with torch.no_grad():
            directo = red(despues, juego.inicio_columna)[0] + puntos[0, ranura]
        assert q[0, ranura].item() == pytest.approx(directo.item(), abs=1e-3)


def test_juega_partidas_legales_y_ordena_sus_opciones(juego, red):
    jugador = JugadorPlanilla(red, juego)
    partidas = [Partida(FuenteAzar(s)) for s in range(4)]
    opciones = jugador.opciones(partidas[0])
    assert {j for j, _ in opciones} <= set(partidas[0].jugadas_legales())
    assert [v for _, v in opciones] == sorted((v for _, v in opciones), reverse=True)
    assert opciones[0][1] == pytest.approx(dict(opciones)[jugador.elegir(partidas[0])], abs=1e-4)
    sin_suerte = jugador.jugar(partidas)
    assert all(p.terminada for p in partidas) and len(sin_suerte) == 4


def test_guardar_y_cargar(juego, red, tmp_path):
    ruta = tmp_path / "m.pt"
    guardar(red, ruta, {"partidas_entrenadas": 5})
    assert es_de_planilla(ruta)
    otra, metricas = cargar(ruta, juego)
    assert metricas["partidas_entrenadas"] == 5 and tuple(otra.dims) == DIMS
    x = juego.vacias(1)
    assert torch.equal(otra(x, juego.inicio_columna), red(x, juego.inicio_columna))
    for campo, mensaje in (("version_reglas", "reglas"), ("version_codificacion", "codificación")):
        datos = torch.load(ruta, weights_only=False) | {campo: "otra"}
        torch.save(datos, tmp_path / "viejo.pt")
        with pytest.raises(ValueError, match=mensaje):
            cargar(tmp_path / "viejo.pt", juego)


def test_entrenamiento_corto_y_seguir_el_modelo(tmp_path):
    from generalito.agente.entrenar_planilla import main

    comun = ["--hilos", "1", "--max-cpu", "100", "--partidas-tanda", "8", "--partidas-examen", "4"]
    primera = tmp_path / "a"
    args = [*comun, "--minutos", "0.05", "--carpeta", str(primera)]
    assert main([*args, "--dims", *map(str, DIMS)]) == 0
    estado = json.loads((primera / "estado.json").read_text(encoding="utf-8"))
    assert estado["terminado"] and estado["partidas"] >= 8
    assert estado["entrenamiento"]["metodo"] == "planilla"
    assert estado["mejor_evaluacion"] is not None and len(estado["evaluaciones"]) >= 2
    config = json.loads((primera / "config.json").read_text(encoding="utf-8"))
    assert config["limites"]["max_minutos"] == 0.05

    segunda = tmp_path / "b"
    desde = ["--desde", str(primera / "mejor.pt")]
    assert main([*comun, "--minutos", "0.03", "--carpeta", str(segunda), *desde]) == 0
    sigue = json.loads((segunda / "estado.json").read_text(encoding="utf-8"))
    assert sigue["partidas_totales"] > sigue["partidas"]  # suma las del modelo que sigue
    assert sigue["entrenamiento"]["dims"] == list(DIMS)


def test_jugada_al_azar_es_legal_y_reparte_entre_casillas(juego, red):
    torch.manual_seed(0)
    q, _, _ = valorar(red, juego, juego.vacias(1))
    legal, _ = juego.legales(juego.vacias(1))
    ranuras = juego.al_azar(q.expand(28_000, -1))
    assert legal[0, ranuras].all()
    # Planilla vacía: 1 casilla en Baja, 1 en Sube y 13 en cada una de las otras
    veces = torch.bincount(juego.casilla[ranuras], minlength=52)
    assert (veces > 0).sum() == 28
    assert veces[veces > 0].min() > 850 and veces.max() < 1150


def test_tentar_solo_cambia_las_partidas_marcadas(juego, red):
    q, _, _ = valorar(red, juego, juego.vacias(400))
    _, tablas = juego.turno(q)
    marcadas = torch.arange(400) >= 200
    torch.manual_seed(1)
    normal = juego.jugar(tablas)
    torch.manual_seed(1)
    tentada = juego.jugar(tablas, marcadas)
    assert torch.equal(normal[:200], tentada[:200])
    assert (normal[200:] != tentada[200:]).any()
    legal, _ = juego.legales(juego.vacias(400))
    assert legal.gather(1, tentada[:, None]).all()
