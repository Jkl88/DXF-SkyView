"""Перенос всех объектов на слой «0» с удалением остальных слоёв."""

from __future__ import annotations

from dataclasses import dataclass, field

ZERO_LAYER = "0"


@dataclass
class MergeResult:
    moved: int = 0
    removed_layers: list[str] = field(default_factory=list)


def _bake_bylayer(entity, layers) -> None:
    """Зафиксировать свойства «по слою» до переноса, чтобы внешний вид не изменился."""
    source = layers.get(entity.dxf.get("layer", ZERO_LAYER))
    if source is None:
        return
    if entity.dxf.get("color", 256) == 256:
        entity.dxf.color = source.dxf.get("color", 7)
    if entity.dxf.get("linetype", "BYLAYER") in ("BYLAYER", ""):
        entity.dxf.linetype = source.dxf.get("linetype", "Continuous")
    if entity.dxf.get("lineweight", -1) == -1:
        entity.dxf.lineweight = source.dxf.get("lineweight", -3)


def _retarget(container, layers) -> int:
    """Перенести все объекты контейнера (модель или блок) на слой «0»."""
    moved = 0
    for entity in container:
        if not entity.dxf.hasattr("layer"):
            continue
        if entity.dxf.layer == ZERO_LAYER:
            continue
        _bake_bylayer(entity, layers)
        entity.dxf.layer = ZERO_LAYER
        moved += 1
    return moved


def merge_layers_to_zero(doc, records) -> MergeResult:
    """Все объекты (модель и блоки) переносятся на «0», прочие слои удаляются.

    doc — DxfDocument; records — записи сцены (их слой обновляется на месте).
    """
    result = MergeResult()
    layers = doc.doc.layers

    result.moved += _retarget(doc.doc.modelspace(), layers)
    for block in doc.doc.blocks:
        _retarget(block, layers)

    for rec in records:
        if rec.layer != ZERO_LAYER:
            rec.layer = ZERO_LAYER
            rec.properties = None
            if rec.entity.dxf.hasattr("layer"):
                rec.entity.dxf.layer = ZERO_LAYER

    for layer in list(layers):
        name = layer.dxf.name
        if name == ZERO_LAYER:
            continue
        try:
            layers.remove(name)
            result.removed_layers.append(name)
        except Exception:  # слой может быть занят системными объектами — оставляем
            continue
    return result
