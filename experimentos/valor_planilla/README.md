# Experimento: aprender cuánto vale una planilla

Prototipo del entrenamiento propuesto en [`DECISIONES.md`](../../docs/DECISIONES.md) (2026-12-28). Todavía no está en la interfaz.

| Archivo | Qué hace |
| --- | --- |
| `juego.py` | Muchas partidas a la vez, con el turno resuelto exacto |
| `red.py` | La red: mira una planilla y estima cuántos puntos faltan sumar |
| `entrenar.py` | Aprende desde cero |
| `examen.py` | Examen oficial con el motor real, o con dados nuevos |
| `exacto.py` | Mejor promedio posible con solo Baja y Sube, sin red |
| `modelo.pt` | Modelo de 50 minutos en 4 núcleos: 992 de promedio |

```bash
uv run python experimentos/valor_planilla/examen.py experimentos/valor_planilla/modelo.pt
uv run python experimentos/valor_planilla/entrenar.py --minutos 50
```
