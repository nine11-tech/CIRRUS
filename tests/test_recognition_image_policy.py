import struct
import unittest
import zlib

from services.recognition.image_policy import (
    InvalidPhoto,
    MAX_PHOTO_BYTES,
    decode_photo,
    encoded_dimensions,
)


def png_chunk(kind, data):
    return (struct.pack(">I", len(data)) + kind + data
            + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF))


def png(width=1, height=1):
    return (b"\x89PNG\r\n\x1a\n"
            + png_chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
            + png_chunk(b"IDAT", zlib.compress(b"\0\x22\x66\xaa"))
            + png_chunk(b"IEND", b""))


def jpeg(width=3, height=2):
    # SOF0 with one component; dimensions are enough for the predecode bound check.
    frame_header = bytes((8,)) + height.to_bytes(2, "big") + width.to_bytes(2, "big") + bytes((1, 1, 0x11, 0))
    segment = len(frame_header + b"\x00\x00").to_bytes(2, "big") + frame_header
    return b"\xff\xd8\xff\xc0" + segment


class ImagePolicyTests(unittest.TestCase):
    def test_reads_bounded_png_and_jpeg_dimensions_before_decode(self):
        self.assertEqual(encoded_dimensions(png(640, 480)), (640, 480))
        self.assertEqual(encoded_dimensions(jpeg(3, 2)), (3, 2))

    def test_rejects_non_images_truncated_headers_and_bad_png_crc(self):
        bad_crc = bytearray(png())
        bad_crc[29] ^= 0x01
        for data in (b"", b"not an image", b"\x89PNG\r\n\x1a\n", bytes(bad_crc),
                     b"\xff\xd8\xff\xc0\x00\x11\x08"):
            with self.subTest(data=data[:12]), self.assertRaises(InvalidPhoto):
                encoded_dimensions(data)

    def test_rejects_encoded_size_and_dimension_limits(self):
        with self.assertRaises(InvalidPhoto):
            encoded_dimensions(b"\xff\xd8" + b"x" * MAX_PHOTO_BYTES)
        with self.assertRaises(InvalidPhoto):
            encoded_dimensions(png(4097, 1))
        with self.assertRaises(InvalidPhoto):
            encoded_dimensions(png(4096, 4096 + 1))

    def test_decode_rejects_a_valid_header_with_invalid_pixel_stream(self):
        class FakeNumpy:
            uint8 = object()

            @staticmethod
            def frombuffer(data, *, dtype):
                return data

        class FakeCv2:
            IMREAD_UNCHANGED = 0

            @staticmethod
            def imdecode(_data, _mode):
                return None

        with self.assertRaises(InvalidPhoto):
            decode_photo(png(), cv2=FakeCv2(), numpy=FakeNumpy())


if __name__ == "__main__":
    unittest.main()
