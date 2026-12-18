"""Prepare local GeoPackage layers and QGIS projects for headless rendering."""

import json
import shutil
import sqlite3
import sys
import tempfile
import zipfile
from contextlib import closing
from pathlib import Path, PureWindowsPath

from defusedxml import ElementTree
from defusedxml.common import DefusedXmlException

from .native import Blocked, Invalid, command, within


def _tables(path):
    with path.open("rb") as stream:
        header = stream.read(72)
    if not header.startswith(b"SQLite format 3\0") or header[68:72] not in (
        b"GPKG",
        b"GP10",
        b"GP11",
    ):
        raise Invalid("missing GeoPackage file signature")
    uri = path.resolve().as_uri() + "?mode=ro&immutable=1"
    try:
        with closing(sqlite3.connect(uri, uri=True)) as db:
            db.execute("PRAGMA trusted_schema=OFF")
            if db.execute("PRAGMA quick_check(1)").fetchone() != ("ok",):
                raise Invalid("GeoPackage database integrity check failed")
            db.execute("SELECT srs_id FROM gpkg_spatial_ref_sys LIMIT 1")
            contents = db.execute(
                "SELECT table_name, data_type FROM gpkg_contents ORDER BY table_name"
            ).fetchall()
    except sqlite3.DatabaseError as exc:
        if isinstance(exc, sqlite3.OperationalError) and not str(exc).startswith(
            ("no such table:", "no such column:")
        ):
            raise
        raise Invalid(f"invalid GeoPackage database: {exc}") from exc
    if not contents:
        raise Invalid("GeoPackage contains no layers")
    if any(not isinstance(name, str) or not name for name, _ in contents):
        raise Invalid("invalid GeoPackage table name")
    if any(kind not in ("features", "attributes") or "|" in name for name, kind in contents):
        raise Blocked("GeoPackage needs a renderer for additional layer types or names")
    return [name for name, _ in contents]


def _project_sources(path, root):
    try:
        with zipfile.ZipFile(path) as archive:
            members = archive.infolist()
            if sum(item.file_size for item in members) > 512 * 1024**2:
                raise Blocked("QGIS project exceeds the extraction budget")
            for item in members:
                name = PureWindowsPath(item.filename)
                if (
                    name.anchor
                    or ".." in name.parts
                    or (item.external_attr >> 16) & 0o170000 == 0o120000
                ):
                    raise Invalid("unsafe QGIS archive member")
            projects = [item for item in members if item.filename.lower().endswith(".qgs")]
            if len(projects) != 1 or archive.testzip():
                raise Invalid("expected a single readable QGIS project in the archive")
            project = ElementTree.fromstring(archive.read(projects[0]))
    except (zipfile.BadZipFile, ElementTree.ParseError, DefusedXmlException) as exc:
        raise Invalid(f"invalid QGIS project: {exc}") from exc
    if project.tag != "qgis":
        raise Invalid("missing QGIS project root")
    sources = {}
    for layer in project.findall("./projectlayers/maplayer"):
        uri = layer.findtext("datasource", "")
        name = uri.partition("|")[0]
        if layer.findtext("provider") != "ogr" or not name.lower().endswith(".gpkg"):
            raise Blocked("QGIS renderer supports local OGR GeoPackage layers only")
        if PureWindowsPath(name).anchor or ":" in name:
            raise Invalid("QGIS project requires a relative GeoPackage path")
        source = within(root, path.parent / name)
        if not source.is_file():
            raise Invalid(f"missing QGIS layer source: {name}")
        sources[uri] = source
    if not sources:
        raise Invalid("QGIS project has no map layers")
    return sources


def inspect_gis(path, out, config):
    path = path.resolve()
    root = Path(config.get("submission_root", path.parent)).resolve()
    project = path.suffix.lower() == ".qgz"
    sources = _project_sources(path, root) if project else {}
    tables = [] if project else _tables(path)
    if not config.get("local_renderers") and not config.get("qgis_python"):
        raise Blocked("configure qgis_python or enable local_renderers with PyQGIS installed")

    # SQLite and QGIS may create sidecar files. Preserve relative links in a private copy.
    with tempfile.TemporaryDirectory(prefix="gis-") as folder:
        work = Path(folder)
        for source in {path, *sources.values()}:
            copy = work / "input" / source.relative_to(root)
            copy.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, copy)
        request = {"path": str(path.relative_to(root)), "tables": tables}
        (work / "request.json").write_text(json.dumps(request), encoding="utf-8")
        command(
            [
                config.get("qgis_python", sys.executable),
                "-B",
                Path(__file__).with_name("qgis_render.py").resolve(),
                work,
                out.resolve(),
            ]
        )
        report = json.loads((work / "result.json").read_text(encoding="utf-8"))
    if "error" in report:
        raise Invalid(report["error"])
    images = [out / name for name in report["images"]]
    if not images or any(not image.is_file() or not image.stat().st_size for image in images):
        raise Blocked("QGIS produced no complete set of map images")
    report["images"] = [str(image) for image in images]
    if project:
        report["layer_sources"] = list(sources)
    return report
