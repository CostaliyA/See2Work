"""Decode audio from media declared in a frozen, offline HTML submission."""

import json
import re
import wave
from html.parser import HTMLParser
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import unquote, urlsplit

from .native import Blocked, Invalid, command, digest


DEMUXERS = {
    ".mp4": "mov", ".m4a": "mov", ".m4v": "mov", ".mov": "mov",
    ".webm": "matroska", ".wav": "wav", ".mp3": "mp3", ".flac": "flac",
    ".ogg": "ogg", ".opus": "ogg",
}
VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"}
IGNORED = {"iframe", "noscript", "object", "script", "style", "svg", "template"}
MAX_MEDIA_FILES = 8
MAX_MEDIA_BYTES = 128 * 1024**2
MAX_AUDIO_SECONDS = 60
MAX_TOTAL_SECONDS = 180


class MediaLinks(HTMLParser):
    def __init__(self):
        super().__init__()
        self.media = []
        self.owner = None
        self.skipped = []
        self.base = None

    def handle_starttag(self, tag, attrs):
        attrs = {key: value or "" for key, value in attrs}
        if self.skipped or tag in IGNORED or "hidden" in attrs:
            if tag not in VOID:
                self.skipped.append(tag)
            return
        if tag == "base" and attrs.get("href") and self.base is None:
            self.base = attrs["href"]
        if tag in {"audio", "video"}:
            if self.owner is not None:
                raise Blocked("nested media elements make the page audio sources ambiguous")
            self.owner = {"tag": tag, "id": attrs.get("id", ""), "sources": [], "tracks": [], "muted": "muted" in attrs}
            if attrs.get("src"):
                self.owner["sources"].append(attrs["src"])
                self.owner["src_attribute"] = True
            self.media.append(self.owner)
        elif tag == "source" and self.owner is not None and attrs.get("src"):
            if not self.owner.get("src_attribute"):
                self.owner["sources"].append(attrs["src"])
        elif tag == "track" and self.owner is not None and attrs.get("src"):
            if attrs.get("kind", "subtitles").lower() in {"captions", "subtitles"}:
                self.owner["tracks"].append(attrs)
        elif tag == "a" and attrs.get("href"):
            try:
                path = urlsplit(attrs["href"]).path
            except ValueError:
                return
            if Path(unquote(path)).suffix.lower() in DEMUXERS:
                self.media.append({"tag": tag, "id": attrs.get("id", ""), "sources": [attrs["href"]], "tracks": []})

    def handle_endtag(self, tag):
        if self.skipped:
            # Closing a parent also ends children with optional end tags, such as <p> and <li>.
            for index in range(len(self.skipped) - 1, -1, -1):
                if self.skipped[index] == tag:
                    del self.skipped[index:]
                    break
        elif self.owner is not None and tag == self.owner["tag"]:
            self.owner = None


def local_url(root, directory, reference):
    try:
        url = urlsplit(reference.strip())
        name = unquote(url.path, errors="strict")
    except ValueError as exc:
        raise Blocked("page media URL cannot be safely interpreted") from exc
    if url.scheme or url.netloc or not name or name.startswith("/") or any(c in name for c in "\\:\0"):
        raise Blocked("page media must reference a relative local path")
    path = (directory / name).resolve()
    if not path.is_relative_to(root):
        raise Blocked("page media path escapes the frozen submission")
    return path, url.fragment


def media_interval(fragment):
    if not fragment:
        return 0.0, None
    match = re.fullmatch(r"t=(?:npt:)?(\d{1,6}(?:\.\d+)?)(?:,(\d{1,6}(?:\.\d+)?))?", fragment)
    if not match:
        raise Blocked("page media selection has an unsupported temporal fragment")
    start, end = float(match[1]), float(match[2]) if match[2] else None
    if end is not None and not 0 < end - start <= MAX_AUDIO_SECONDS:
        raise Blocked("page media selection exceeds the audio evidence duration budget")
    return start, end


def checked_file(root, path, files):
    relative = path.relative_to(root).as_posix()
    expected = files.get(relative)
    try:
        matches = expected and path.is_file() and digest(path) == expected
    except OSError as exc:
        raise Blocked("cannot read linked media from the frozen submission") from exc
    if not matches:
        raise Blocked("linked media bytes do not match the frozen submission inventory")
    return relative, expected


def caption_tracks(root, directory, tracks, files):
    found = []
    for track in tracks[:4]:
        try:
            path, fragment = local_url(root, directory, track["src"])
            if fragment or path.suffix.lower() != ".vtt" or not path.is_file() or path.stat().st_size > 65536:
                continue
            relative, sha = checked_file(root, path, files)
            text = path.read_text(encoding="utf-8-sig")
            if text.lstrip().startswith("WEBVTT"):
                found.append({
                    "path": relative, "sha256": sha, "language": track.get("srclang", "")[:24],
                    "text": text[:8192], "truncated": len(text) > 8192,
                })
        except (Blocked, OSError, ValueError):
            continue
    return found


def decode(path, output, start, end):
    kind = DEMUXERS.get(path.suffix.lower())
    if not kind or path.stat().st_size > MAX_MEDIA_BYTES:
        raise Blocked("linked media format or size is outside the audio evidence budget")
    source = ["-protocol_whitelist", "file", "-f", kind]
    if kind == "mov":
        source += ["-enable_drefs", "0", "-use_absolute_path", "0"]
    try:
        info = json.loads(command(
            ["ffprobe", "-v", "error", *source, "-select_streams", "a", "-show_entries",
             "stream=index", "-of", "json", "-i", path], timeout=30,
        ))
    except (Invalid, Blocked, ValueError) as exc:
        raise Blocked("cannot inspect the audio tracks of the linked local media") from exc
    if len(info["streams"]) != 1:
        raise Blocked("linked media has no audio track or an ambiguous audio track selection")
    limit = end - start if end is not None else MAX_AUDIO_SECONDS + 1
    try:
        command(
            ["ffmpeg", "-v", "error", "-xerror", "-nostdin", *source, "-ss", str(start),
             "-i", path, "-t", str(limit), "-map", "0:a:0", "-vn", "-ac", "1", "-ar", "16000",
             "-c:a", "pcm_s16le", "-f", "wav", output], timeout=90,
        )
        with wave.open(str(output), "rb") as stream:
            duration = stream.getnframes() / stream.getframerate()
    except (Blocked, Invalid, OSError, EOFError, wave.Error) as exc:
        raise Blocked("cannot decode audio from the linked local media") from exc
    if not 0 < duration <= MAX_AUDIO_SECONDS or end is not None and duration + 0.1 < limit:
        raise Blocked("decoded audio did not cover the full supported media selection")
    return duration


def observe_html_audio(root, page, page_sha, files, workspace, attach):
    """Read only declared media paths; an attachment confirms bytes, not runtime playback."""
    page_path, actual_sha = checked_file(root, page, files)
    if actual_sha != page_sha:
        raise Blocked("page hash does not match the frozen target artifact")
    parser = MediaLinks()
    try:
        parser.feed(page.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeError) as exc:
        raise Blocked("the frozen HTML page cannot be read as UTF-8") from exc
    parser.close()
    directory = page.parent
    if parser.base:
        base, fragment = local_url(root, directory, parser.base)
        if fragment:
            raise Blocked("the page base URL makes the native media paths ambiguous")
        directory = base if urlsplit(parser.base).path.endswith("/") else base.parent
    selected = {}
    for index, item in enumerate(parser.media, 1):
        sources = {local_url(root, directory, ref) for ref in item["sources"]}
        if len(sources) != 1:
            raise Blocked("the page has a media element without one unambiguous local source")
        (path, fragment), = sources
        key = (path, media_interval(fragment))
        selected.setdefault(key, []).append((index, item))
    if not 0 < len(selected) <= MAX_MEDIA_FILES:
        raise Blocked("no declared local page media or too many linked files for audio evidence")

    linked = []
    total_duration = 0
    with TemporaryDirectory(prefix="html-audio-", dir=workspace) as scratch:
        for number, ((path, (start, end)), entries) in enumerate(selected.items(), 1):
            relative, source_sha = checked_file(root, path, files)
            wav = Path(scratch) / f"track-{number}.wav"
            duration = decode(path, wav, start, end)
            total_duration += duration
            if total_duration > MAX_TOTAL_SECONDS:
                raise Blocked("aggregate linked audio exceeds the evidence duration budget")
            audio = attach(wav, "submission_audio")
            audio["derived_from_submission_sha256"] = page_sha
            linked.append({
                "media_path": relative, "media_sha256": source_sha,
                "media_start_seconds": start, "decoded_duration_seconds": round(duration, 6),
                "page_references": [
                    {"tag": item["tag"], "id": item["id"][:64], "index": index,
                     "declared_muted": item.get("muted", False)} for index, item in entries[:8]
                ],
                "caption_tracks": caption_tracks(root, directory, [
                    track for _, item in entries for track in item["tracks"]
                ], files),
                "audio": audio,
            })
    return {
        "status": "ready", "page": page_path, "page_sha256": page_sha, "media": linked,
        "scope": "Local HTML declarations and decoded media; playback, visibility and original-source correspondence are judged separately.",
    }
