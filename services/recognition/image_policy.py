"""Bounded JPEG/PNG validation for the synthetic S02-19 consumer path."""

import zlib

MAX_PHOTO_BYTES = 10 * 1024 * 1024
MAX_IMAGE_WIDTH = 4096
MAX_IMAGE_HEIGHT = 4096
MAX_IMAGE_PIXELS = 16_777_216
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
_JPEG_SOF = frozenset((0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7,
                       0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF))
_JPEG_STANDALONE = frozenset((0x01, *range(0xD0, 0xD8)))


class InvalidPhoto(ValueError):
    """Encoded image is unsupported, malformed or outside the agreed bounds."""


def _bounded_dimensions(width, height):
    if (width < 1 or height < 1 or width > MAX_IMAGE_WIDTH
            or height > MAX_IMAGE_HEIGHT or width * height > MAX_IMAGE_PIXELS):
        raise InvalidPhoto("image dimensions exceed the configured limit")
    return width, height


def _png_dimensions(data):
    if len(data) < 8 or data[:8] != PNG_SIGNATURE:
        raise InvalidPhoto("malformed PNG header")
    offset = 8
    width = height = None
    saw_idat = False
    ended_idat = False
    while offset < len(data):
        if len(data) - offset < 12:
            raise InvalidPhoto("truncated PNG chunk")
        length = int.from_bytes(data[offset:offset + 4], "big")
        end = offset + 12 + length
        if end > len(data):
            raise InvalidPhoto("truncated PNG chunk")
        chunk_type = data[offset + 4:offset + 8]
        chunk_data = data[offset + 8:offset + 8 + length]
        expected_crc = int.from_bytes(data[offset + 8 + length:end], "big")
        if zlib.crc32(chunk_type + chunk_data) & 0xFFFFFFFF != expected_crc:
            raise InvalidPhoto("invalid PNG chunk checksum")
        if width is None:
            if chunk_type != b"IHDR" or length != 13:
                raise InvalidPhoto("PNG must start with one valid IHDR chunk")
            width = int.from_bytes(chunk_data[:4], "big")
            height = int.from_bytes(chunk_data[4:8], "big")
        elif chunk_type == b"IHDR":
            raise InvalidPhoto("duplicate PNG IHDR chunk")
        elif chunk_type == b"IDAT":
            if ended_idat:
                raise InvalidPhoto("PNG IDAT chunks must be consecutive")
            saw_idat = True
        elif saw_idat and chunk_type != b"IEND":
            ended_idat = True
        if chunk_type == b"IEND":
            if length != 0 or not saw_idat or end != len(data):
                raise InvalidPhoto("invalid PNG end chunk")
            return _bounded_dimensions(width, height)
        offset = end
    raise InvalidPhoto("PNG end chunk is missing")


def _jpeg_dimensions(data):
    if len(data) < 4 or data[:2] != b"\xff\xd8":
        raise InvalidPhoto("malformed JPEG header")
    index = 2
    while index < len(data):
        if data[index] != 0xFF:
            raise InvalidPhoto("malformed JPEG marker sequence")
        while index < len(data) and data[index] == 0xFF:
            index += 1
        if index >= len(data):
            break
        marker = data[index]
        index += 1
        if marker in _JPEG_STANDALONE:
            continue
        if marker in (0xD8, 0xD9, 0xDA):
            break
        if index + 2 > len(data):
            raise InvalidPhoto("truncated JPEG segment")
        segment_length = int.from_bytes(data[index:index + 2], "big")
        if segment_length < 2 or index + segment_length > len(data):
            raise InvalidPhoto("truncated JPEG segment")
        if marker in _JPEG_SOF:
            if segment_length < 8:
                raise InvalidPhoto("truncated JPEG frame header")
            height = int.from_bytes(data[index + 3:index + 5], "big")
            width = int.from_bytes(data[index + 5:index + 7], "big")
            return _bounded_dimensions(width, height)
        index += segment_length
    raise InvalidPhoto("JPEG frame dimensions are missing")


def encoded_dimensions(data):
    """Read dimensions from JPEG/PNG headers before allocating decoded pixels."""
    if not isinstance(data, bytes) or not data or len(data) > MAX_PHOTO_BYTES:
        raise InvalidPhoto("photo bytes are empty or exceed the encoded-size limit")
    if data.startswith(PNG_SIGNATURE):
        return _png_dimensions(data)
    if data.startswith(b"\xff\xd8"):
        return _jpeg_dimensions(data)
    raise InvalidPhoto("only JPEG and PNG images are supported")


def decode_photo(data, *, cv2=None, numpy=None):
    """Validate header bounds, then decode to a bounded BGR uint8 frame."""
    width, height = encoded_dimensions(data)
    if cv2 is None:
        import cv2 as cv2_module
        cv2 = cv2_module
    if numpy is None:
        import numpy as numpy_module
        numpy = numpy_module
    try:
        encoded = numpy.frombuffer(data, dtype=numpy.uint8)
        frame = cv2.imdecode(encoded, cv2.IMREAD_UNCHANGED)
    except Exception:
        raise InvalidPhoto("image decoding failed") from None
    if frame is None or frame.dtype != numpy.uint8 or frame.shape[:2] != (height, width):
        raise InvalidPhoto("image decoding failed or dimensions changed")
    if frame.ndim == 2:
        frame = cv2.cvtColor(frame, cv2.COLOR_GRAY2BGR)
    elif frame.ndim == 3 and frame.shape[2] == 4:
        frame = cv2.cvtColor(frame, cv2.COLOR_BGRA2BGR)
    elif frame.ndim != 3 or frame.shape[2] != 3:
        raise InvalidPhoto("decoded image must have one, three or four channels")
    return frame
