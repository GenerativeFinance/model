"""Opt-in local OCR for simple Cartesian chart images."""

from __future__ import annotations

import os
import selectors
import subprocess
from dataclasses import dataclass
from pathlib import Path
from time import monotonic

from .optical import Word, find_plot, label_pixels, read_layout, tick_windows
from .png import ImageRefusal, Raster, check, raster
from .records import Box, Layout, LocalImage

_MAX_TSV = 256 * 1024
_HEADER = b"level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext"


@dataclass(frozen=True)
class Tesseract:
    """The host supplies an approved executable and installed English OCR data."""

    executable: Path
    tessdata: Path
    timeout_seconds: float = 4.0

    def read(self, image: LocalImage) -> bytes:
        return self.inspect(image.png).model_dump_json().encode()

    def inspect(self, png: bytes) -> Layout:
        check(0 < self.timeout_seconds <= 10, "chart_layout_ocr_configuration")
        deadline = monotonic() + self.timeout_seconds
        source = raster(png)
        grey = _grey(source)
        width, height = source.image.width, source.image.height
        try:
            plot = find_plot(grey, width, height)
        except ImageRefusal:
            return read_layout(source, grey, (), None)
        labels = label_pixels(source, grey, plot)
        words = _words(self._recognize(_frame(width, height, labels), deadline, "11"), width, height)
        words = self._recheck(labels, width, tick_windows(grey, width, height, plot), words, deadline)
        return read_layout(source, grey, words, plot)

    def _recheck(self, labels: bytes, width: int, windows: tuple[Box, ...], words: tuple[Word, ...],
                 deadline: float) -> tuple[Word, ...]:  # fmt: skip
        pending = 4
        for box in windows:
            held = tuple(word for word in words if box.left <= word.x < box.right and box.top <= word.y < box.bottom)
            if len(held) > 1 or (held and held[0].confidence >= 70) or pending == 0:
                continue
            region = _word_frame(labels, width, box)
            if region is None:
                continue
            pending -= 1
            frame, w, h, left, top = region
            output = self._recognize(frame, deadline, "7")
            candidates = _words(output, w, h)
            if len(candidates) != 1 or candidates[0].confidence < 70:
                continue
            found = candidates[0]
            # A local rescan may recover a dropped word or confirm low-confidence text. Conflicts stay unresolved.
            if held and held[0].text.rstrip(".") != found.text:
                continue
            absolute = Word(found.text, found.left + left, found.top + top, found.right + left,
                            found.bottom + top, found.confidence)  # fmt: skip
            if not (box.left <= absolute.x < box.right and box.top <= absolute.y < box.bottom):
                continue
            words = (*tuple(word for word in words if word not in held), absolute)
        return words

    def _recognize(self, frame: bytes, deadline: float, psm: str) -> bytes:
        check(self.executable.is_absolute() and self.tessdata.is_absolute(), "chart_layout_ocr_configuration")
        _remaining(deadline)
        command = (
            str(self.executable), "stdin", "stdout", "--tessdata-dir", str(self.tessdata),
            "-l", "eng", "--psm", psm, "--dpi", "150", "tsv",
        )  # fmt: skip
        try:
            # Only the host configures the executable and data path. Image bytes stay on stdin.
            with subprocess.Popen(  # noqa: S603
                command,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                env={"LANG": "C.UTF-8", "OMP_THREAD_LIMIT": "1"},
            ) as child:
                try:
                    return _exchange(child, frame, deadline)
                finally:
                    if child.poll() is None:
                        child.kill()
        except (OSError, ValueError):
            raise ImageRefusal("chart_layout_ocr_unavailable") from None
        except subprocess.TimeoutExpired:
            raise ImageRefusal("chart_layout_ocr_timeout") from None


def _frame(width: int, height: int, pixels: bytes) -> bytes:
    return f"P5\n{width} {height}\n255\n".encode() + pixels


def _word_frame(labels: bytes, stride: int, box: Box) -> tuple[bytes, int, int, int, int] | None:
    ink = [
        (x, y) for y in range(box.top, box.bottom) for x in range(box.left, box.right)
        if labels[y * stride + x] <= 155
    ]  # fmt: skip
    if not ink:
        return None
    xs, ys = zip(*ink, strict=True)
    left, top, right, bottom = min(xs), min(ys), max(xs) + 1, max(ys) + 1
    padding = b"\xff" * 10
    width, height = right - left + 20, bottom - top + 20
    body = b"\xff" * width * 10
    body += b"".join(padding + labels[y * stride + left : y * stride + right] + padding for y in range(top, bottom))
    body += b"\xff" * width * 10
    return _frame(width, height, body), width, height, left - 10, top - 10


def _remaining(deadline: float) -> float:
    timeout = deadline - monotonic()
    check(timeout > 0, "chart_layout_ocr_timeout")
    return timeout


def _exchange(child: subprocess.Popen[bytes], frame: bytes, deadline: float) -> bytes:
    if child.stdin is None or child.stdout is None:
        raise ImageRefusal("chart_layout_ocr_failed")
    remaining = memoryview(frame)
    result = bytearray()
    with selectors.DefaultSelector() as selector:
        for stream, event in ((child.stdin, selectors.EVENT_WRITE), (child.stdout, selectors.EVENT_READ)):
            os.set_blocking(stream.fileno(), False)
            selector.register(stream, event)
        while selector.get_map():
            selected = selector.select(_remaining(deadline))
            check(selected, "chart_layout_ocr_timeout")
            for key, event in selected:
                if event == selectors.EVENT_WRITE:
                    try:
                        remaining = remaining[os.write(key.fd, remaining[:65536]) :]
                    except BrokenPipeError:
                        raise ImageRefusal("chart_layout_ocr_failed") from None
                    if not remaining:
                        selector.unregister(key.fileobj)
                        child.stdin.close()
                else:
                    part = os.read(key.fd, min(65536, _MAX_TSV - len(result) + 1))
                    if part:
                        result.extend(part)
                        check(len(result) <= _MAX_TSV, "chart_layout_ocr_output_limit")
                    else:
                        selector.unregister(key.fileobj)
    check(child.wait(timeout=_remaining(deadline)) == 0, "chart_layout_ocr_failed")
    return bytes(result)


def _grey(source: Raster) -> bytes:
    pixels = source.pixels
    if source.channels == 1:
        grey = pixels
    else:
        r, g, b = (pixels[index :: source.channels] for index in range(3))
        grey = bytes((299 * red + 587 * green + 114 * blue) // 1000 for red, green, blue in zip(r, g, b, strict=True))
    width = source.image.width
    corners = (grey[0], grey[width - 1], grey[-width], grey[-1])
    return grey.translate(bytes(range(255, -1, -1))) if sum(corners) < 4 * 112 else grey


def _words(output: bytes, width: int, height: int) -> tuple[Word, ...]:
    rows = output.splitlines()
    check(rows and rows[0] == _HEADER, "chart_layout_ocr_invalid")
    words: list[Word] = []
    try:
        for row in rows[1:]:
            data = row.split(b"\t", 11)
            check(len(data) == 12, "chart_layout_ocr_invalid")
            if data[0] != b"5":
                continue
            text = data[11].decode().strip()
            if not text:
                continue
            x, y, w, h = map(int, data[6:10])
            confidence = float(data[10])
            check(0 <= confidence <= 100 and 0 <= x < x + w <= width and 0 <= y < y + h <= height,
                  "chart_layout_ocr_invalid")  # fmt: skip
            check(len(words) < 256 and len(text) <= 128 and all(character.isprintable() for character in text),
                  "chart_layout_ocr_output_limit")  # fmt: skip
            words.append(Word(text, x, y, x + w, y + h, confidence))
    except (UnicodeError, ValueError, OverflowError):
        raise ImageRefusal("chart_layout_ocr_invalid") from None
    return tuple(words)
