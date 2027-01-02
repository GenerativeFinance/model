"""Bound the PNG and optionally decode opaque pixels for local OCR."""

from __future__ import annotations

import struct
import zlib
from dataclasses import dataclass
from itertools import accumulate

from gefi_model.canonical import sha256_hex
from gefi_model.errors import GefiModelError

from .records import LocalImage

MAX_BYTES = 8 * 1024**2
MAX_PIXELS = 4 * 1024**2
MAX_SIDE = 4096
MAX_CHUNKS = 1024
SIGNATURE = b"\x89PNG\r\n\x1a\n"


class ImageRefusal(GefiModelError):
    def __init__(self, code: str) -> None:
        super().__init__(code, code.replace("_", " "))


def check(ok: object, reason: str) -> None:
    if not ok:
        raise ImageRefusal(reason)


@dataclass(frozen=True)
class Raster:
    image: LocalImage
    channels: int
    pixels: bytes


def open_png(png: bytes) -> LocalImage:
    """Bound the stream's decoded size before any OCR port can read it."""
    return _open(png)[0]


def raster(png: bytes) -> Raster:
    """Decode only checked scanlines. OCR never receives the original encoding or metadata."""
    samples = bytearray()
    image, channels = _open(png, samples)
    stride = image.width * channels + 1
    previous = bytearray(stride - 1)
    pixels = bytearray()
    for offset in range(0, len(samples), stride):
        mode = samples[offset]
        row = samples[offset + 1 : offset + stride]
        if mode == 1:
            for channel in range(channels):
                row[channel::channels] = bytes(value & 255 for value in accumulate(row[channel::channels]))
        elif mode == 2:
            row = bytearray((value + up) & 255 for value, up in zip(row, previous, strict=True))
        elif mode:
            for index in range(len(row)):
                left = row[index - channels] if index >= channels else 0
                up = previous[index]
                corner = previous[index - channels] if index >= channels else 0
                row[index] = (row[index] + _predict(mode, left, up, corner)) & 255
        pixels.extend(row)
        previous = row
    if channels == 4:
        check(pixels[3::4].count(255) == image.width * image.height, "chart_image_transparency_unsupported")
    return Raster(image, channels, bytes(pixels))


def _predict(mode: int, left: int, up: int, corner: int) -> int:
    if mode == 3:
        return (left + up) // 2
    guess = left + up - corner
    dl, du, dc = abs(guess - left), abs(guess - up), abs(guess - corner)
    return left if dl <= min(du, dc) else up if du <= dc else corner


def _open(png: bytes, samples: bytearray | None = None) -> tuple[LocalImage, int]:
    check(type(png) is bytes and len(png) <= MAX_BYTES, "chart_image_bytes_limit")
    check(png.startswith(SIGNATURE), "chart_image_png_required")
    view = memoryview(png)
    at = len(SIGNATURE)
    width = height = stride = inflated = count = channels = 0
    data = ended_data = finished = False
    inflater = zlib.decompressobj()
    while at < len(png):
        count += 1
        check(count <= MAX_CHUNKS and len(png) - at >= 12, "chart_image_chunk_invalid")
        size, kind = struct.unpack_from(">I4s", view, at)
        end = at + 8 + size
        check(end + 4 <= len(png), "chart_image_chunk_invalid")
        payload = view[at + 8 : end]
        check(zlib.crc32(view[at + 4 : end]) == struct.unpack_from(">I", view, end)[0], "chart_image_crc_invalid")
        at = end + 4
        if count == 1:
            check(kind == b"IHDR" and size == 13, "chart_image_header_invalid")
            width, height, depth, colour, method, filter_, interlace = struct.unpack(">IIBBBBB", payload)
            check(
                0 < width <= MAX_SIDE and 0 < height <= MAX_SIDE and width * height <= MAX_PIXELS,
                "chart_image_pixel_limit",
            )
            channels = {0: 1, 2: 3, 6: 4}.get(colour, 0)
            check(depth == 8 and channels and method == filter_ == interlace == 0, "chart_image_encoding_unsupported")
            stride = width * channels + 1
        elif kind == b"IDAT":
            check(not ended_data and not inflater.eof, "chart_image_chunk_invalid")
            data = True
            try:
                raw = inflater.decompress(payload, height * stride - inflated + 1)
            except zlib.error:
                raise ImageRefusal("chart_image_raster_invalid") from None
            check(
                len(raw) + inflated <= height * stride and not inflater.unused_data and not inflater.unconsumed_tail,
                "chart_image_decoded_limit",
            )
            check(all(code <= 4 for code in raw[(-inflated) % stride :: stride]), "chart_image_filter_invalid")
            inflated += len(raw)
            if samples is not None:
                samples.extend(raw)
        elif kind == b"IEND":
            check(size == 0 and at == len(png), "chart_image_chunk_invalid")
            finished = True
        else:
            # Ancillary metadata is never interpreted. Unsupported critical chunks are refused.
            check(len(kind) == 4 and 97 <= kind[0] <= 122, "chart_image_encoding_unsupported")
            ended_data |= data
    check(data and finished and inflater.eof and inflated == height * stride, "chart_image_raster_invalid")
    return LocalImage(png, width, height, sha256_hex(png)), channels
