"""Open private copies with PyQGIS and export layers and print layouts offscreen."""

import json
import os
import sys
from pathlib import Path

from qgis.core import (
    NULL,
    QgsApplication,
    QgsFeatureRequest,
    QgsLayoutExporter,
    QgsMapRendererSequentialJob,
    QgsMapSettings,
    QgsProject,
    QgsProviderRegistry,
    QgsSingleSymbolRenderer,
    QgsSymbol,
    QgsVectorFileWriter,
    QgsVectorLayer,
    QgsWkbTypes,
)
from qgis.PyQt.QtCore import QSize
from qgis.PyQt.QtGui import QColor


def render_layer(layer):
    settings = QgsMapSettings()
    settings.setDestinationCrs(layer.crs())
    settings.setLayers([layer])
    settings.setOutputSize(QSize(1500, 1050))
    extent = layer.extent()
    if extent.isEmpty():
        extent = extent.buffered(max(extent.width(), extent.height(), 1) * 0.05)
    extent.scale(1.06)
    settings.setExtent(extent)
    if not settings.hasValidSettings():
        raise RuntimeError(f"no renderable extent for layer {layer.name()}")
    job = QgsMapRendererSequentialJob(settings)
    job.start()
    job.waitForFinished()
    if job.errors():
        raise RuntimeError(f"QGIS could not render layer {layer.name()}")
    return job.renderedImage()


def describe_layer(layer, include_rows):
    entry = {
        "name": layer.name(),
        "crs": layer.crs().authid(),
        "fields": layer.fields().names(),
        "feature_count": layer.featureCount(),
    }
    if layer.isSpatial():
        entry["geometry"] = QgsWkbTypes.displayString(layer.wkbType())
    if include_rows:
        request = QgsFeatureRequest().setFlags(QgsFeatureRequest.NoGeometry).setLimit(500)
        entry["attribute_sample"] = [
            [None if value == NULL else str(value)[:512] for value in feature.attributes()]
            for feature in layer.getFeatures(request)
        ]
    elif layer.renderer():
        renderer = layer.renderer()
        entry["renderer"] = renderer.type()
        if renderer.type() in ("categorizedSymbol", "graduatedSymbol"):
            entry["classification"] = renderer.classAttribute()
        entry["legend"] = [item.label() for item in renderer.legendSymbolItems()]
        entry["labels_enabled"] = layer.labelsEnabled()
    return entry


def inspect(path, tables, out):
    if (
        "ogr" not in QgsProviderRegistry.instance().providerList()
        or not QgsVectorFileWriter.driverForExtension("gpkg")
    ):
        raise RuntimeError("QGIS GeoPackage provider unavailable")
    project = QgsProject.instance()
    if tables:
        layers = [QgsVectorLayer(f"{path}|layername={name}", name, "ogr") for name in tables]
    else:
        if not project.read(str(path)):
            raise RuntimeError("QGIS could not load project: " + project.error())
        layers = list(project.mapLayers().values())
    if not layers or any(not layer.isValid() for layer in layers):
        return {"error": "one or more QGIS layers could not be opened"}

    images = []

    def save(image):
        name = f"map-{len(images) + 1}.png"
        if image.isNull() or not image.save(str(out / name)):
            raise RuntimeError("QGIS produced no image")
        images.append(name)
        return len(images)

    records = []
    for layer in layers:
        record = describe_layer(layer, include_rows=bool(tables))
        if layer.isSpatial() and layer.featureCount() != 0:
            if tables:
                # Standalone data layers get a random color from QGIS by default.
                symbol = QgsSymbol.defaultSymbol(layer.geometryType())
                symbol.setColor(QColor("#5D94B5"))
                layer.setRenderer(QgsSingleSymbolRenderer(symbol))
            record["image_number"] = save(render_layer(layer))
        records.append(record)
    layouts = []
    for layout in project.layoutManager().printLayouts():
        exporter = QgsLayoutExporter(layout)
        pages = []
        collection = layout.pageCollection()
        for page in range(collection.pageCount()):
            size = collection.page(page).pageSize()
            if size.width() <= 0 or size.height() <= 0:
                raise RuntimeError("invalid QGIS print layout dimensions")
            scale = 2400 / max(size.width(), size.height())
            pixels = QSize(
                max(1, round(size.width() * scale)), max(1, round(size.height() * scale))
            )
            pages.append(save(exporter.renderPageToImage(page, pixels)))
        layouts.append({"name": layout.name(), "image_numbers": pages})
    if not images:
        return {"error": "no populated spatial layers or printable layouts"}
    return {
        "method": "PyQGIS vector layer renders and print layouts",
        "layers": records,
        "layouts": layouts,
        "images": images,
    }


def main(work, out):
    request = json.loads((work / "request.json").read_text(encoding="utf-8"))
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    app = QgsApplication([], False, str(work / "profile"))
    app.initQgis()
    try:
        report = inspect(work / "input" / request["path"], request["tables"], out)
        (work / "result.json").write_text(json.dumps(report), encoding="utf-8")
    finally:
        QgsProject.instance().clear()
        app.exitQgis()


if __name__ == "__main__":
    main(Path(sys.argv[1]), Path(sys.argv[2]))
