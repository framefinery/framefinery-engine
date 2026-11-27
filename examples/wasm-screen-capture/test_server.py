from concurrent.futures import ThreadPoolExecutor
import io
from pathlib import Path
import struct
from tempfile import TemporaryDirectory
import unittest

from server import (
    Handler,
    MAX_WS_MESSAGE_BYTES,
    WebSocketProtocolError,
    publish_recording,
    reserve_recording,
)


def frame_header(size, *, opcode=2, final=True):
    first = opcode | (0x80 if final else 0)
    if size < 126:
        return bytes((first, 0x80 | size))
    if size <= 0xFFFF:
        return struct.pack("!BBH", first, 0x80 | 126, size)
    return struct.pack("!BBQ", first, 0x80 | 127, size)


def frame(data, *, opcode=2, final=True):
    mask = b"ABCD"
    payload = bytes(value ^ mask[index % 4] for index, value in enumerate(data))
    return frame_header(len(data), opcode=opcode, final=final) + mask + payload


class WebSocketMessageTests(unittest.TestCase):
    def handler(self, data):
        handler = Handler.__new__(Handler)
        handler.rfile = io.BytesIO(data)
        return handler

    def test_unfragmented_oversized_header_is_rejected_before_mask_or_body(self):
        header = frame_header(MAX_WS_MESSAGE_BYTES + 1)
        handler = self.handler(header)
        with self.assertRaisesRegex(WebSocketProtocolError, "message exceeds"):
            handler.read_ws_message()
        self.assertEqual(handler.rfile.tell(), len(header))

    def test_fragmented_message_rejects_cumulative_overflow_before_body(self):
        prefix = frame(b"first", final=False)
        header = frame_header(MAX_WS_MESSAGE_BYTES - 4, opcode=0)
        handler = self.handler(prefix + header)
        with self.assertRaisesRegex(WebSocketProtocolError, "message exceeds"):
            handler.read_ws_message()
        self.assertEqual(handler.rfile.tell(), len(prefix + header))

    def test_fragmented_message_preserves_binary_bytes(self):
        handler = self.handler(frame(b"alpha", final=False) + frame(b"beta", opcode=0))
        self.assertEqual(handler.read_ws_message(), (2, b"alphabeta"))
        self.assertIsNone(handler.read_ws_message())

    def test_exact_budget_is_accepted(self):
        handler = self.handler(frame(b"even"))
        self.assertEqual(handler.read_ws_frame(budget=4), (True, 2, b"even"))

    def test_oversized_control_frame_remains_rejected(self):
        handler = self.handler(frame_header(126, opcode=9))
        with self.assertRaisesRegex(WebSocketProtocolError, "control frame is too large"):
            handler.read_ws_message()


class RecordingPathTests(unittest.TestCase):
    def test_same_second_interrupted_partials_preserve_each_stream(self):
        with TemporaryDirectory() as directory:
            base = Path(directory) / "screen_capture_vvc_stream_20300101T010101Z.vvc.part"

            def interrupted(data):
                with reserve_recording(base) as recording:
                    recording.write(data)
                return Path(recording.name)

            with ThreadPoolExecutor(max_workers=2) as workers:
                one, two = workers.map(interrupted, (b"first", b"second"))
            self.assertEqual(one.read_bytes(), b"first")
            self.assertEqual(two.read_bytes(), b"second")
            self.assertEqual({one.name, two.name}, {
                base.name, "screen_capture_vvc_stream_20300101T010101Z_2.vvc.part",
            })

    def test_completion_does_not_overwrite_past_upload_or_stream(self):
        with TemporaryDirectory() as directory:
            base = Path(directory) / "screen_capture_vvc_2f_20300101T010101Z.vvc"
            with reserve_recording(base) as upload:
                upload.write(b"past upload")
            first = base.with_name("first.vvc.part")
            second = base.with_name("second.vvc.part")
            first.write_bytes(b"first complete")
            second.write_bytes(b"second complete")
            with ThreadPoolExecutor(max_workers=2) as workers:
                completed = list(workers.map(lambda source: publish_recording(source, base), (first, second)))
            self.assertEqual(base.read_bytes(), b"past upload")
            self.assertEqual([path.read_bytes() for path in completed], [b"first complete", b"second complete"])
            self.assertEqual({path.name for path in completed}, {
                "screen_capture_vvc_2f_20300101T010101Z_2.vvc",
                "screen_capture_vvc_2f_20300101T010101Z_3.vvc",
            })
            self.assertFalse(first.exists())
            self.assertFalse(second.exists())


if __name__ == "__main__":
    unittest.main()
