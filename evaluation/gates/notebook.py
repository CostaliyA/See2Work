"""Read Jupyter cells and saved outputs without starting a kernel or browser."""

import base64
import json

from .native import Blocked, Invalid, _render_text, inspect


def _read_notebook(path):
    import nbformat

    try:
        document = json.loads(path.read_text(encoding="utf-8-sig"))
        if not isinstance(document, dict) or type(document.get("nbformat")) is not int:
            raise Invalid("missing notebook format version")
        version = document["nbformat"]
        if version > nbformat.current_nbformat:
            raise Blocked("notebook version is newer than the installed reader")
        nbformat.validate(document)
        book = nbformat.versions[version].to_notebook_json(
            document, minor=document.get("nbformat_minor", 0)
        )
        return nbformat.convert(book, 4)
    except (ValueError, KeyError, TypeError, nbformat.ValidationError) as exc:
        raise Invalid(f"invalid notebook: {str(exc)[:240]}") from exc


def _output_text(output):
    if output.output_type == "stream":
        return output.text
    if output.output_type == "error":
        return "\n".join([f"{output.ename}: {output.evalue}", *output.traceback])
    data = output.data
    for mime in ("text/plain", "text/markdown", "text/html", "application/json"):
        if mime in data:
            value = data[mime]
            return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    return "Saved formats: " + ", ".join(data)


def inspect_notebook(path, out, config):
    book = _read_notebook(path)
    lines = [f"Jupyter notebook: {len(book.cells)} cells"]
    figures = []
    for number, cell in enumerate(book.cells, 1):
        lines.extend([f"Cell {number} ({cell.cell_type})", cell.source])
        for index, output in enumerate(cell.get("outputs", []), 1):
            label = f"Cell {number}, output {index}"
            lines.extend([label, _output_text(output)])
            data = output.get("data", {})
            for mime, ext in (
                ("image/png", "png"),
                ("image/jpeg", "jpg"),
                ("image/svg+xml", "svg"),
            ):
                if mime not in data:
                    continue
                image = out / f"cell-{number}-output-{index}.{ext}"
                if ext == "svg":
                    image.write_text(data[mime], encoding="utf-8")
                else:
                    try:
                        image.write_bytes(
                            base64.b64decode("".join(data[mime].split()), validate=True)
                        )
                    except ValueError as exc:
                        raise Invalid(f"invalid embedded image at {label}") from exc
                rendered = inspect(image, out / image.stem, config)
                figures.extend(rendered["images"])
                lines.append(f"Figure {len(figures)}: {label}")
                break
    evidence = _render_text("\n\n".join(lines), out, config)
    evidence["images"].extend(figures)
    evidence["method"] = (
        "notebook source and saved outputs, followed by saved figures; no execution"
    )
    evidence["render_representation"] = "notebook"
    return evidence
