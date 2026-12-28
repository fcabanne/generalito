"""La página del celular decide lo mismo que Python (necesita node; si no está, se saltea)."""

import base64
import json
import random
import shutil
import subprocess
from pathlib import Path

import numpy as np
import pytest

torch = pytest.importorskip("torch")

from generalito.agente.exportar_celular import exportar  # noqa: E402
from generalito.agente.red_planilla import JugadorPlanilla, ranuras_de  # noqa: E402
from generalito.motor import FuenteAzar, Partida  # noqa: E402
from generalito.motor.jugadas import Anotar, decodificar  # noqa: E402

RAIZ = Path(__file__).parents[1]
MODELO = RAIZ / "modelos" / "planilla-v1.pt"

PROGRAMA = """
const C = require(process.argv[1]), MODELO = require(process.argv[2]);
C.leerRed(MODELO);
const casos = JSON.parse(require("fs").readFileSync(0, "utf8"));
console.log(JSON.stringify(casos.map(({ planilla, dados, tiro, servido }) => {
  const tablas = C.resolver(planilla);
  return { total: C.total(planilla), valor: tablas.valor, opciones: C.opciones(planilla, tablas, dados, tiro, servido) };
})));
"""  # noqa: E501


def _clave(partida, jugada):
    accion = decodificar(jugada)
    if isinstance(accion, Anotar):
        puntos = dict(partida.anotaciones_legales())[jugada]
        return ("anotar", int(accion.columna), int(accion.categoria), puntos)
    return ("tirar", *sorted(partida.dados[i] for i in accion.guardar))


@pytest.mark.skipif(shutil.which("node") is None, reason="no hay node")
def test_mismas_jugadas_y_valores_que_python(tmp_path):
    jugador = JugadorPlanilla.desde(MODELO)
    rng = random.Random(3)
    casos, esperado = [], []
    for semilla in range(4):
        # Partidas del modelo, con algunas jugadas al azar para ver planillas raras
        partida = Partida(FuenteAzar(semilla))
        while not partida.terminada:
            opciones = jugador.opciones(partida)
            if rng.random() < 0.4:
                casos.append(
                    {
                        "planilla": ranuras_de(partida.planilla.casillas),
                        "dados": list(partida.dados),
                        "tiro": partida.tiro,
                        "servido": partida.ultimo_tiro_servido,
                    }
                )
                esperado.append(
                    {
                        "total": partida.total(),
                        "valor": jugador.tablas([partida])[0].exacto,
                        "opciones": {
                            _clave(partida, j): jugador.en_puntos(partida, v) for j, v in opciones
                        },
                    }
                )
            al_azar = rng.random() < 0.2
            partida.aplicar(rng.choice(partida.jugadas_legales()) if al_azar else opciones[0][0])
    modelo = exportar(MODELO, tmp_path / "modelo.js")
    salida = subprocess.run(
        ["node", "-e", PROGRAMA, str(RAIZ / "celular" / "cerebro.js"), str(modelo)],
        input=json.dumps(casos),
        capture_output=True,
        text=True,
        check=True,
        timeout=120,
    ).stdout
    assert len(casos) > 100
    for js, py in zip(json.loads(salida), esperado, strict=True):
        assert js["total"] == py["total"]
        assert js["valor"] == pytest.approx(py["valor"], abs=0.3)
        propias = {
            ("anotar", o["c"], o["k"], o["puntos"])
            if o["tipo"] == "anotar"
            else ("tirar", *o["guarda"]): o["valor"]
            for o in js["opciones"]
        }
        assert propias.keys() == py["opciones"].keys()
        for clave, valor in propias.items():
            assert valor == pytest.approx(py["opciones"][clave], abs=0.3)
        # Lo que elige vale lo mismo que lo mejor de Python (puede haber empates)
        elegida = next(iter(propias))
        assert py["opciones"][elegida] >= max(py["opciones"].values()) - 0.2


def _pesos(archivo: Path) -> tuple[dict, np.ndarray]:
    datos = json.loads(
        archivo.read_text(encoding="utf-8").split("const MODELO = ")[1].split(";\n")[0]
    )
    return datos, np.frombuffer(base64.b64decode(datos.pop("pesos")), dtype="<f2")


def test_el_modelo_del_celular_es_el_de_la_carpeta_modelos(tmp_path):
    datos, pesos = _pesos(exportar(MODELO, tmp_path / "modelo.js"))
    publicados, pesos_publicados = _pesos(RAIZ / "celular" / "modelo.js")
    assert datos == {**publicados, "nombre": "planilla-v1"}
    assert np.allclose(pesos, pesos_publicados, atol=1e-3)
