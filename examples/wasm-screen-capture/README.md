# FrameFinery WASM Screen Capture Example

This is a target-practice browser integration. It is not a published WASM or
npm package yet.

The page captures screen-share frames through `getDisplayMedia`, center-crops
one source-pixel-exact frame at the selected geometry without scaling, copies
RGBA bytes into the FrameFinery WASM target, immediately calls the Rust-style
`encode_frame` path, streams the encoded bytes from that call over a WebSocket
to the local server, and then schedules the next capture. If encoding or upload
backpressure takes longer than the requested frame interval, the next capture
is delayed instead of queuing raw frames in memory. Before copying a WASM output
step, the page waits until that entire step fits within an 8 MiB WebSocket send
budget. An oversized step or a wait exceeding ten seconds aborts the capture.
The receiver checks the same 8 MiB bound on each message, including all of its
fragments, before reading the frame body that would exceed it. The browser
waits up to ten seconds for each server acknowledgement: start before encoding
and finish before reporting a saved recording. A timeout or disconnect releases
the capture resources and lets the user start another recording.

The local Python server exposes `/stream` as a dependency-free WebSocket
receiver and writes binary messages to a `.part` file as they arrive. When the
browser sends the final frame count, the server renames the partial file to the
normal `screen_capture_<codec>_<frames>f_<timestamp>` filename. On interruption it
retains only the bytes already written in the `.part` file. Concurrent or
same-second recordings receive a numbered suffix if their usual filename has
already been taken.

<!-- wasm-host-exports:start -->
The WASM target uses one native owned encoder session per capture. Each call
exposes its complete output through `ff_wasm_output_ptr` and `ff_wasm_output_len`.
Copy that output before calling `ff_wasm_drain_output` or the next encode,
configure or flush call will fail while bytes remain pending. Finalize with
`ff_wasm_flush` and drain any final output before closing the transport.
After that, repeated flush calls succeed and encoding fails until
configuration. `ff_wasm_abort` releases the session and discards any pending
output. The encoded byte count is a counter. The server retains the
intentional file recording.
<!-- wasm-host-exports:end -->

After the server acknowledges a saved recording, the browser emits one
`browser-host-timing/v1` JSON log record. All intervals use the browser's
`performance.now()` clock and milliseconds.

| Field | Interval |
| --- | --- |
| `captureWallMs` | Capture setup complete through final flush output drain, before sending the finish message. This includes capture pacing, canvas readback, RGBA copy, encode, flush and binary upload. |
| `encodeBinding` | Successful synchronous `ff_wasm_encode_frame` calls. This includes work in the binding such as RGBA conversion, codec execution, metrics and output queuing. |
| `flushBinding` | The successful synchronous `ff_wasm_flush` call. |
| `binaryUpload` | Successful nonempty output steps, including waiting for send capacity, copying, enqueuing and draining each chunk. |
| `finishAckMs` | Finish message capacity wait, send and matching server acknowledgement. |
| `rustWasmCodecTimingMs` | Unavailable. This WASM target has no Rust codec clock. |

The encode, flush and binary upload intervals are included in capture wall.
Binary upload ends when the browser has enqueued and drained the chunk.
A coincident or invalid clock interval is represented by JSON `null`. Aggregated
scopes report successful and clock-resolved counts, and their totals require
every successful interval to resolve. `captureWallFps` divides saved frames by
capture wall, and `encodeBinding.callsPerSecond` divides successful calls by
the synchronous encode-binding total. Aborted captures produce no saved-record
timing. Historical browser log fields retain their original interpretation.

The deterministic host timing fixture runs the page module with a controlled
clock and tests resolved, partially resolved, coincident and aborted samples:

```sh
node examples/wasm-screen-capture/test-host-timing.mjs
```

The Node.js regression checks that every function named in the marked host
guidance is exported by the compiled WASM. It also checks multi-frame
lossless native parity and required decoder output for both codecs.

```sh
node examples/wasm-screen-capture/test-wasm-session.mjs \
  path/to/framefinery_wasm_target.wasm path/to/ff path/to/avmdec \
  path/to/DecoderAppStatic path/to/new-artifact-directory
```

Build and run:

```sh
rustup target add wasm32-unknown-unknown
make wasm-build
make wasm-screen-demo
```

Open:

```text
http://127.0.0.1:8008/
```

Successful streamed captures are written under:

```text
verification/generated/wasm_screen_capture/
```

The committed Rust target intentionally uses a small raw WASM ABI instead of
`wasm-bindgen`. That keeps this experiment dependency-free and makes the
published FrameFinery crates prove `wasm32-unknown-unknown` compatibility
without committing to a final web packaging strategy.
