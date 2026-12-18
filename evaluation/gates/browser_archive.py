"""Prepare a self-contained browser application from a submitted ZIP."""

import re
import shutil
import stat
import unicodedata
import zipfile
from pathlib import PurePosixPath

from .native import Blocked, Invalid


MAX_MEMBERS = 10_000
MAX_UNPACKED_BYTES = 2 * 1024**3
HTML_SUFFIXES = {".htm", ".html"}
LAUNCH_HINT = re.compile(
    r"\b(?:open|launch|load|start|visit|browse to)\s+(?:\[.*?\]\()?"
    r"[`'\"]?([\w./ -]+\.html?)(?:[\s)`'\"]|$)",
    re.IGNORECASE,
)
UNSAFE_MEMBER_CHARACTER = re.compile(r'[\\:*?"<>|\x00-\x1f]')
WINDOWS_DEVICE = re.compile(r"^((CON|PRN|AUX|NUL)|(?:COM|LPT)[1-9¹²³])(?:\.|$)", re.IGNORECASE)


def archive_members(archive):
    entries = archive.infolist()
    if len(entries) > MAX_MEMBERS or sum(member.file_size for member in entries) > MAX_UNPACKED_BYTES:
        raise Blocked("browser archive exceeds extraction budget")
    members = {}
    canonical = {}
    for member in entries:
        parts = member.orig_filename.removesuffix("/").split("/")
        mode = stat.S_IFMT(member.external_attr >> 16)
        if mode not in (0, stat.S_IFDIR, stat.S_IFREG):
            raise Invalid("browser archive contains a link or special file")
        if member.flag_bits & 1:
            raise Invalid("browser archive has encrypted members")
        if any(
            part in ("", ".", "..")
            or part.endswith((" ", "."))
            or UNSAFE_MEMBER_CHARACTER.search(part)
            or WINDOWS_DEVICE.match(part)
            for part in parts
        ):
            raise Invalid("browser archive contains an unsafe member name")
        path = PurePosixPath(*parts)
        if path in members:
            raise Invalid("browser archive contains duplicate members")
        members[path] = member
        for item in (path, *path.parents):
            key = unicodedata.normalize("NFC", item.as_posix()).casefold()
            if canonical.setdefault(key, item) != item:
                raise Invalid("browser archive contains conflicting member paths")
    if any(
        parent in members and not members[parent].is_dir()
        for path in members
        for parent in path.parents
    ):
        raise Invalid("browser archive uses a file as a directory")
    return members


def entry_page(files, root):
    pages = {path for path in files if path.suffix.lower() in HTML_SUFFIXES}
    if not pages:
        raise Invalid("browser application archive is missing an HTML entry page")
    readmes = [
        path for path in files
        if len(path.parts) <= 2 and path.stem.casefold() == "readme"
        and path.suffix.lower() in {".md", ".txt"}
    ]
    hints = set()
    for readme in readmes:
        with (root / readme).open("rb") as stream:
            text = stream.read(128 * 1024).decode("utf-8", errors="replace")
        for match in LAUNCH_HINT.finditer(text):
            path = readme.parent / match.group(1).strip()
            if path in pages:
                hints.add(path)
    if len(hints) == 1:
        return hints.pop()
    indexes = [path for path in pages if path.stem.casefold() == "index"]
    if indexes:
        depth = min(len(path.parts) for path in indexes)
        top = [path for path in indexes if len(path.parts) == depth]
        if len(top) == 1:
            return top[0]
    if len(pages) == 1:
        return pages.pop()
    raise Blocked("browser archive has multiple HTML pages without an identifiable launch page")


def extract_browser_application(artifact, root):
    """Extract checked regular files into a new private root and find the entry page."""
    root.mkdir(mode=0o755)
    try:
        with zipfile.ZipFile(artifact) as archive:
            members = archive_members(archive)
            files = [path for path, member in members.items() if not member.is_dir()]
            for path in files:
                target = root / path
                target.parent.mkdir(mode=0o755, parents=True, exist_ok=True)
                with archive.open(members[path]) as source, target.open("xb") as dest:
                    shutil.copyfileobj(source, dest, length=1024 * 1024)
    except zipfile.BadZipFile as error:
        raise Invalid("invalid browser archive: " + str(error)) from error
    except NotImplementedError as error:
        raise Blocked("browser archive compression method is unsupported") from error
    if not files:
        raise Invalid("browser archive is empty")
    return root / entry_page(files, root)
