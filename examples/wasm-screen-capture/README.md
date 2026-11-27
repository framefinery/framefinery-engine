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

The WASM target uses one native owned encoder session per capture. Each call
exposes its complete output through `ff_wasm_output_ptr/len`. Copy that output
before calling `ff_wasm_drain_output` or the next encode, configure or flush
call will fail while bytes remain pending. Finalize with `ff_wasm_flush` and
drain any final output before closing the transport. After that, repeated flush
calls succeed and encoding fails until configuration. `ff_wasm_abort` releases
the session and discards any pending output. The encoded byte count is a
counter. The server retains the intentional file recording.

The Node.js regression runs the compiled WASM and checks multi-frame
lossless native parity and required decoder output for both codecs:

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
