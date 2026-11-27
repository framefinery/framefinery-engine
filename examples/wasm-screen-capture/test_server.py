import io
import struct
import unittest

from server import Handler, MAX_WS_MESSAGE_BYTES, WebSocketProtocolError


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


if __name__ == "__main__":
    unittest.main()
