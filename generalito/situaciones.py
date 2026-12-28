"""Situaciones de prueba: la misma mano cambiando un solo detalle, para ver cómo decide.

Solo para mirar (etapa 5 del PRD): no se usan para entrenar. Valen para los modelos del
entrenamiento nuevo, que dan el puntaje final que esperan con cada jugada.
"""

from generalito.historial import texto_jugada
from generalito.motor import Partida
from generalito.motor.planilla import LIBRE

# Casillas ya usadas: columna (B, S, D, V) + categoría → puntos (0 = tachada)
VACIA: dict[str, int] = {}
SUBE_ABIERTA = {"S12": 0, "B0": 2}  # la Generala de Sube tachada y el 1 de Baja hecho

# (pregunta, detalle, dados, tiro, último tiro servido, casillas usadas)
SITUACIONES = [
    ("Full servido de primera: ¿lo anota o lo rompe?", "Full de 2", "22211", 1, True, VACIA),
    ("Full servido de primera: ¿lo anota o lo rompe?", "Full de 3", "33355", 1, True, VACIA),
    ("Full servido de primera: ¿lo anota o lo rompe?", "Full de 4", "44411", 1, True, VACIA),
    ("Full servido de primera: ¿lo anota o lo rompe?", "Full de 6", "66611", 1, True, VACIA),
    ("Póker servido de primera: ¿va por la Generala?", "Póker de 1", "11112", 1, True, VACIA),
    ("Póker servido de primera: ¿va por la Generala?", "Póker de 6", "66661", 1, True, VACIA),
    (
        "Póker servido de primera: ¿va por la Generala?",
        "Póker de 6, con el Póker de Servida ya usado",
        "66661", 1, True, {"V9": 56},
    ),
    ("Escalera servida: ¿dónde la pone?", "Planilla vacía", "12345", 1, True, VACIA),
    (
        "Escalera servida: ¿dónde la pone?",
        "Con la de Servida ya usada", "12345", 1, True, {"V6": 20},
    ),
    (
        "Escalera servida: ¿dónde la pone?",
        "Con las de Servida y Desordenada ya usadas", "12345", 1, True, {"V6": 20, "D6": 20},
    ),
    ("A un dado de la escalera", "Primer tiro", "12346", 1, True, VACIA),
    ("Dos pares de primera: ¿con cuál se queda?", "Pares de 6 y 5", "66553", 1, True, VACIA),
    ("Dos pares de primera: ¿con cuál se queda?", "Pares de 2 y 1", "22115", 1, True, VACIA),
    ("Generala de 6: ¿en qué columna?", "De primera, planilla vacía", "66666", 1, True, VACIA),
    (
        "Generala de 6: ¿en qué columna?",
        "De primera, con la de Sube ya tachada", "66666", 1, True, {"S12": 0},
    ),
    (
        "Generala de 6: ¿en qué columna?",
        "En el segundo tiro, con la de Sube ya tachada", "66666", 2, False, {"S12": 0},
    ),
    ("Último tiro y no salió nada: ¿qué entrega?", "Planilla vacía", "11235", 3, False, VACIA),
    (
        "Último tiro y no salió nada: ¿qué entrega?",
        "Sube ya abierta, los dados suman 19", "44236", 3, False, SUBE_ABIERTA,
    ),
    (
        "Último tiro y no salió nada: ¿qué entrega?",
        "Sube ya abierta, los dados suman 21", "55236", 3, False, SUBE_ABIERTA,
    ),
    ("Último tiro, servido: ¿alcanza para el Mayor?", "Suman 21", "24456", 3, True, VACIA),
    ("Último tiro, servido: ¿alcanza para el Mayor?", "Suman 22", "34456", 3, True, VACIA),
]  # fmt: skip


class _DadosPuestos:
    """Fuente de dados que da siempre la mano elegida."""

    def __init__(self, dados: tuple[int, ...]) -> None:
        self.dados = dados

    def tirar(self, turno: int, tiro: int, posiciones: tuple[int, ...]) -> list[int]:
        return [self.dados[i] for i in posiciones]


def armar(dados: str, tiro: int, servido: bool, usadas: dict[str, int]) -> Partida:
    partida = Partida(_DadosPuestos(tuple(map(int, dados))))
    casillas = [LIBRE] * 52
    for nombre, puntos in usadas.items():
        casillas["BSDV".index(nombre[0]) * 13 + int(nombre[1:])] = puntos
    partida.planilla.casillas = casillas
    partida.turno = 1 + len(usadas)
    partida.tiro, partida.ultimo_tiro_servido = tiro, servido
    return partida


def resolver(jugador, opciones: int = 3) -> list[dict]:
    """Qué hace el jugador en cada situación, con el puntaje final que espera."""
    resultado = []
    for pregunta, detalle, dados, tiro, servido, usadas in SITUACIONES:
        partida = armar(dados, tiro, servido, usadas)
        mejores = jugador.opciones(partida)[:opciones]
        resultado.append(
            {
                "pregunta": pregunta,
                "detalle": detalle,
                "dados": list(partida.dados),
                "tiro": tiro,
                "opciones": [
                    {
                        "texto": texto_jugada(partida, jugada),
                        "valor": round(jugador.en_puntos(partida, valor), 1),
                    }
                    for jugada, valor in mejores
                ],
            }
        )
    return resultado
