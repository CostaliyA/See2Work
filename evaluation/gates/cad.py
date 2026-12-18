"""Render DXF layouts and report editable entities in drawing coordinates."""

from collections import Counter
from itertools import islice

from .native import Blocked, Invalid


def _entity_record(entity):
    from ezdxf.math import Vec3

    record = {"type": entity.dxftype(), "layer": entity.dxf.layer, "handle": entity.dxf.handle}
    for key in ("start", "end", "center", "insert", "location"):
        point = entity.dxf.get(key) if entity.dxf.hasattr(key) else None
        if isinstance(point, Vec3):
            record[key] = list(point)
    if entity.dxftype() in ("CIRCLE", "ARC"):
        record["radius"] = entity.dxf.radius
    if entity.dxftype() in ("LWPOLYLINE", "POLYLINE"):
        points = entity.vertices() if entity.dxftype() == "LWPOLYLINE" else entity.points()
        record["vertex_sample"] = [list(point) for point in islice(points, 16)]
    if entity.dxftype() in ("TEXT", "MTEXT", "ATTRIB"):
        record["text"] = entity.plain_text()
    if entity.dxftype() == "INSERT":
        record["block"] = entity.dxf.name
    return record


def inspect_drawing(path, out):
    import ezdxf
    from ezdxf.addons.drawing import Frontend, RenderContext, layout, pymupdf
    from ezdxf.addons.drawing.config import Configuration, ImagePolicy
    from ezdxf.lldxf.validator import is_binary_dxf_file, is_dxf_file

    try:
        drawing = ezdxf.readfile(path)
    except (ezdxf.DXFStructureError, UnicodeError, ValueError) as exc:
        raise Invalid(f"could not parse DXF: {exc}") from exc
    except OSError as exc:
        if not is_dxf_file(path) and not is_binary_dxf_file(path):
            raise Invalid("file is not a DXF drawing") from exc
        raise

    images, layouts = [], []
    settings = Configuration(image_policy=ImagePolicy.IGNORE)
    for space in drawing.layouts:
        if not len(space):
            continue
        backend = pymupdf.PyMuPdfBackend()
        Frontend(RenderContext(drawing), backend, settings).draw_layout(space)
        entry = {
            "name": space.name,
            "entity_counts": dict(Counter(e.dxftype() for e in space)),
            "layers": dict(Counter(e.dxf.layer for e in space)),
            "entity_sample": [_entity_record(e) for e in islice(space, 250)],
        }
        layouts.append(entry)
        if backend.records:
            image = out / f"layout-{len(images) + 1}.png"
            pixels = backend.get_pixmap_bytes(layout.Page(300, 210), dpi=144)
            if not pixels:
                raise Blocked("DXF renderer produced no image")
            image.write_bytes(pixels)
            images.append(str(image))
            entry["image_number"] = len(images)
    if not layouts:
        raise Invalid("DXF contains no drawing entities")
    if not images:
        raise Blocked("DXF opened but no visible geometry could be rendered")
    return {
        "images": images,
        "layouts": layouts,
        "units_code": drawing.units,
        "method": "ezdxf layout renders and entity inventory; external raster images omitted",
    }
