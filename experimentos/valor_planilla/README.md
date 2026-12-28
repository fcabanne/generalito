# Vara: el mejor promedio posible con dos columnas

`exacto.py` resuelve entero, sin red, el juego con solo Baja y Sube: el mejor promedio posible es 369,4. Sirvió para comprobar que el entrenamiento nuevo encuentra el techo cuando se lo conoce ([`DECISIONES.md`](../../docs/DECISIONES.md), 2026-12-28).

```bash
uv run python experimentos/valor_planilla/exacto.py
```

El resto del prototipo pasó a `generalito/agente/` y el modelo, a `modelos/planilla-v1.pt`.
