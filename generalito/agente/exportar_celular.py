"""Pasa un modelo del entrenamiento nuevo a la página del celular (carpeta celular/).

    uv run python -m generalito.agente.exportar_celular modelos/<nombre>.pt \\
        --analisis corridas/<fecha>-analizar/estado.json

Escribe modelo.js (los pesos) y, con --analisis, estrategia.js (lo que muestra la pestaña
Estrategia, sacado del análisis de ese modelo en la interfaz).

Los pesos van como números de 16 bits: el archivo ocupa la mitad y las decisiones no
cambian (tests/test_celular.py).
"""

import argparse
import base64
import json
from pathlib import Path

import numpy as np

CELULAR = Path(__file__).parents[2] / "celular"


def exportar(ruta: Path, destino: Path = CELULAR / "modelo.js") -> Path:
    from generalito.agente.red_planilla import cargar
    from generalito.agente.turno import Juego
    from generalito.motor import VERSION_REGLAS

    red, _ = cargar(ruta, Juego())
    partes = {
        "tabla": red.tabla(),
        "b": red.b,
        "wc": red.wc,
        "bc": red.bc,
        "wj": red.wj,
        "bj": red.bj,
        "w3": red.l3.weight,
        "b3": red.l3.bias,
        "w4": red.l4.weight,
        "b4": red.l4.bias,
        "wdir": red.dir.weight,
        "bdir": red.dir.bias,
    }
    pesos = {k: v.detach().numpy().astype("<f2").ravel() for k, v in partes.items()}
    datos = {
        "nombre": Path(ruta).stem,
        "reglas": VERSION_REGLAS,
        "dims": list(red.dims),
        "partes": [[k, len(v)] for k, v in pesos.items()],
        "pesos": base64.b64encode(np.concatenate(list(pesos.values())).tobytes()).decode(),
    }
    texto = "// Lo genera generalito/agente/exportar_celular.py: no editar a mano.\n"
    texto += f"const MODELO = {json.dumps(datos, ensure_ascii=False)};\n"
    texto += 'if (typeof module !== "undefined") module.exports = MODELO;\n'
    destino.write_text(texto, encoding="utf-8")
    return destino


def exportar_analisis(estado: Path, destino: Path = CELULAR / "estrategia.js") -> Path:
    resultado = json.loads(Path(estado).read_text(encoding="utf-8"))["resultado"]
    texto = "// Lo genera generalito/agente/exportar_celular.py: no editar a mano.\n"
    texto += f"const ESTRATEGIA = {json.dumps(resultado, ensure_ascii=False)};\n"
    destino.write_text(texto, encoding="utf-8")
    return destino


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    p.add_argument("modelo", type=Path)
    p.add_argument("--analisis", type=Path, default=None, help="estado.json de un análisis")
    a = p.parse_args(argv)
    archivos = [exportar(a.modelo)]
    if a.analisis:
        archivos.append(exportar_analisis(a.analisis))
    for archivo in archivos:
        print(f"Listo: {archivo} ({archivo.stat().st_size / 1024:.0f} KB)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
