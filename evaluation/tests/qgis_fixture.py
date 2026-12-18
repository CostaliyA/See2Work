"""Build a project with a relative GeoPackage reference in a PyQGIS interpreter."""

import os
import sys
import tempfile
from pathlib import Path

from qgis.core import (
    QgsApplication,
    QgsFeature,
    QgsGeometry,
    QgsLayoutItemMap,
    QgsLayoutSize,
    QgsPrintLayout,
    QgsProject,
    QgsVectorFileWriter,
    QgsVectorLayer,
)


def write_project(root):
    project = QgsProject.instance()
    project.setFileName(str(root / "map.qgz"))
    source = QgsVectorLayer("Polygon?crs=EPSG:4326&field=county:string", "Counties", "memory")
    feature = QgsFeature(source.fields())
    feature.setAttributes(["Wake"])
    feature.setGeometry(QgsGeometry.fromWkt("POLYGON ((0 0, 0 3, 3 3, 3 0, 0 0))"))
    source.dataProvider().addFeatures([feature])
    options = QgsVectorFileWriter.SaveVectorOptions()
    options.driverName = "GPKG"
    options.layerName = "counties"
    path = root / "data.gpkg"
    result = QgsVectorFileWriter.writeAsVectorFormatV3(
        source, str(path), project.transformContext(), options
    )
    if result[0] != QgsVectorFileWriter.NoError:
        raise RuntimeError(result[1])
    layer = QgsVectorLayer(f"{path}|layername=counties", "Counties", "ogr")
    project.addMapLayer(layer)
    project.setCrs(layer.crs())
    layout = QgsPrintLayout(project)
    layout.initializeDefaults()
    layout.setName("Overview")
    item = QgsLayoutItemMap(layout)
    item.attemptResize(QgsLayoutSize(100, 100))
    item.setExtent(layer.extent())
    layout.addLayoutItem(item)
    project.layoutManager().addLayout(layout)
    if not project.write():
        raise RuntimeError(project.error())


if __name__ == "__main__":
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    with tempfile.TemporaryDirectory() as profile:
        app = QgsApplication([], False, profile)
        app.initQgis()
        try:
            write_project(Path(sys.argv[1]))
        finally:
            QgsProject.instance().clear()
            app.exitQgis()
