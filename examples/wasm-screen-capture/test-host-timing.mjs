import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { runInNewContext } from "node:vm";

// Evaluate the demo's actual module. External browser, WASM and receiver
// operations advance a deterministic host clock and expose lifecycle events.
const page = readFileSync(process.argv[2] ?? new URL("index.html", import.meta.url), "utf8");
const script = page.match(/<script type="module">([\s\S]*?)<\/script>/)[1];

async function runCapture({ coarse = false, failSend = false, secondEncodeMs = 3 } = {}) {
  const events = [];
  let now = 0;
  let frames = 0;
  let pending = 0;
  let binarySends = 0;
  const advance = (ms) => { if (!coarse) now += ms; };
  const memory = { buffer: new ArrayBuffer(24) };
  const values = { width: 2, height: 2, frames: 2, fps: 1000, mode: "lossless" };
  const elements = new Map();
  const context = {
    drawImage() { advance(2); },
    getImageData() { return { data: new Uint8Array(16) }; },
  };
  const track = { addEventListener() {}, stop() {} };
  const stream = { getTracks: () => [track], getVideoTracks: () => [track] };
  const video = { videoWidth: 2, videoHeight: 2, async play() {}, pause() {} };

  class Socket {
    static OPEN = 1;
    static CONNECTING = 0;
    readyState = Socket.OPEN;
    bufferedAmount = 0;
    listeners = new Map();

    constructor() {
      queueMicrotask(() => this.emit("message", { data: JSON.stringify({ type: "started", path: "/fixture" }) }));
    }

    addEventListener(event, listener) {
      this.listeners.set(event, listener);
    }

    emit(event, data) {
      this.listeners.get(event)?.(data);
    }

    send(payload) {
      if (typeof payload === "string") {
        events.push("finish");
        advance(13);
        const { frames, bytes } = JSON.parse(payload);
        queueMicrotask(() => this.emit("message", {
          data: JSON.stringify({ type: "finished", frames, bytes, path: "/fixture" }),
        }));
      } else if (++binarySends === 2 && failSend) {
        events.push("send-error");
        throw new Error("injected send failure");
      } else {
        events.push("send");
        advance(5);
      }
    }

    close(code) {
      events.push(code === 1000 ? "close-finished" : "close-aborted");
      this.readyState = 3;
    }
  }

  const wasm = {
    memory,
    ff_wasm_version_ptr: () => 0,
    ff_wasm_version_len: () => 0,
    ff_wasm_codec_av2: () => 1,
    ff_wasm_configure() { events.push("configure"); return 0; },
    ff_wasm_encoded_frames: () => frames,
    ff_wasm_encoded_bytes: () => 3,
    ff_wasm_input_ptr: () => 0,
    ff_wasm_input_len: () => 16,
    ff_wasm_output_ptr: () => 16,
    ff_wasm_output_len: () => pending,
    ff_wasm_psnr_all: () => Infinity,
    ff_wasm_encode_frame() {
      events.push("encode");
      frames += 1;
      pending = 1;
      advance(frames === 2 ? secondEncodeMs : 3);
      return 0;
    },
    ff_wasm_flush() {
      events.push("flush");
      pending = 1;
      advance(11);
      return 0;
    },
    ff_wasm_drain_output() { events.push("drain"); pending = 0; advance(2); },
    ff_wasm_abort() { events.push("abort"); pending = 0; },
  };
  runInNewContext(script, {
    document: {
      getElementById(id) {
        const element = {
          value: values[id],
          textContent: "",
          addEventListener(_event, listener) { this.click = listener; },
          getContext: () => context,
        };
        elements.set(id, element);
        return element;
      },
      createElement: () => video,
    },
    navigator: { mediaDevices: { getDisplayMedia: async () => stream } },
    WebAssembly: { instantiate: async () => ({ instance: { exports: wasm } }) },
    WebSocket: Socket,
    fetch: async () => ({ arrayBuffer: async () => new ArrayBuffer(0) }),
    window: { location: { protocol: "http:", host: "fixture" } },
    performance: { now: () => now },
    TextDecoder,
    URLSearchParams,
    setTimeout,
    clearTimeout,
  });
  await new Promise(setImmediate);
  const start = elements.get("start");
  start.click();
  for (let attempts = 0; start.disabled && attempts < 50; attempts++) {
    await new Promise((resolve) => setTimeout(resolve, 1));
  }
  assert.equal(start.disabled, false, "start button restored");
  assert.equal(pending, 0, "pending WASM output released");
  const log = elements.get("log").textContent;
  const report = log.match(/browser-host-timing\/v1 (.+)$/m);
  return { events, log, record: report && JSON.parse(report[1]) };
}

const success = await runCapture();
assert.deepEqual(success.events, [
  "configure", "encode", "send", "drain", "encode", "send", "drain",
  "flush", "send", "drain", "finish", "close-finished", "abort",
]);
assert.deepEqual(success.record, {
  frames: 2,
  captureWallMs: 42,
  captureWallFps: 2000 / 42,
  encodeBinding: { successfulCalls: 2, resolvedCalls: 2, totalMs: 6, callsPerSecond: 2000 / 6 },
  flushBinding: { successfulCalls: 1, resolvedCalls: 1, totalMs: 11 },
  binaryUpload: { successfulCalls: 3, resolvedCalls: 3, totalMs: 21 },
  finishAckMs: 13,
  rustWasmCodecTimingMs: null,
});

const coarse = await runCapture({ coarse: true });
assert.deepEqual(coarse.events, success.events);
assert.deepEqual(coarse.record, {
  frames: 2,
  captureWallMs: null,
  captureWallFps: null,
  encodeBinding: { successfulCalls: 2, resolvedCalls: 0, totalMs: null, callsPerSecond: null },
  flushBinding: { successfulCalls: 1, resolvedCalls: 0, totalMs: null },
  binaryUpload: { successfulCalls: 3, resolvedCalls: 0, totalMs: null },
  finishAckMs: null,
  rustWasmCodecTimingMs: null,
});
assert.match(coarse.log, /host-encode-calls\/s=unavailable/);

const partiallyResolved = await runCapture({ secondEncodeMs: 0 });
assert.deepEqual(partiallyResolved.record.encodeBinding, {
  successfulCalls: 2, resolvedCalls: 1, totalMs: null, callsPerSecond: null,
});

const failed = await runCapture({ failSend: true });
assert.deepEqual(failed.events, ["configure", "encode", "send", "drain", "encode", "send-error", "close-aborted", "abort"]);
assert.match(failed.log, /stream failed: injected send failure/);
assert.equal(failed.record, null);
assert.doesNotMatch(failed.log, /saved /);
console.log("Browser host timing fixture passed (resolved, coincident clock and aborted)");
