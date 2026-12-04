import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { join, resolve } from "node:path";
import { checkHostExports } from "./check-host-exports.mjs";

const args = process.argv.slice(2);
assert.equal(args.length, 5, "expected WASM, ff, AVM decoder, VTM decoder and a new output directory");
const [modulePath, native, avm, vtm, output] = args.map((path) => resolve(path));
mkdirSync(output);
const { module, instance } = await WebAssembly.instantiate(readFileSync(modulePath));
checkHostExports(module);
const wasm = instance.exports;
const width = 128;
const height = 128;
const pixels = width * height;
const phases = [0, 1, 1, 2];
const rgba = Buffer.alloc(pixels * 4);
const source = Buffer.alloc(pixels * 3 * phases.length);

function run(binary, args, log) {
  const result = spawnSync(binary, args, { timeout: 120_000 });
  if (result.error) throw result.error;
  writeFileSync(log, Buffer.concat([result.stdout, result.stderr]));
  assert.equal(result.status, 0, `see ${log}`);
}

function check(status) {
  const error = new Uint8Array(
    wasm.memory.buffer, wasm.ff_wasm_last_error_ptr(), wasm.ff_wasm_last_error_len(),
  );
  assert.equal(status, 0, new TextDecoder().decode(error));
}

function pendingOutput() {
  return Buffer.from(new Uint8Array(
    wasm.memory.buffer, wasm.ff_wasm_output_ptr(), wasm.ff_wasm_output_len(),
  ));
}

for (const [codec, id, decoder] of [
  ["av2", wasm.ff_wasm_codec_av2(), avm],
  ["vvc", wasm.ff_wasm_codec_vvc(), vtm],
]) {
  const caseDir = join(output, codec);
  mkdirSync(caseDir);
  const configure = () => wasm.ff_wasm_configure(id, width, height, phases.length, 1, 24, 3);
  check(configure());
  const chunks = [];
  for (const [index, phase] of phases.entries()) {
    for (let i = 0; i < pixels; i += 1) {
      const x = i % width;
      const y = Math.floor(i / width);
      const r = (x + 3 * y + phase) & 255;
      const g = (2 * x + y + phase) & 255;
      const b = (x + y + 2 * phase) & 255;
      rgba.set([r, g, b, 255], i * 4);
      const frame = index * pixels * 3;
      source[frame + i] = g;
      source[frame + pixels + i] = b;
      source[frame + 2 * pixels + i] = r;
    }

    assert.equal(wasm.ff_wasm_input_len(), rgba.length);
    new Uint8Array(wasm.memory.buffer, wasm.ff_wasm_input_ptr(), rgba.length).set(rgba);
    check(wasm.ff_wasm_encode_frame());
    const chunk = pendingOutput();
    assert.ok(chunk.length > 0);
    assert.equal(wasm.ff_wasm_encoded_frames(), index + 1);
    assert.equal(wasm.ff_wasm_encode_frame(), -1, "encoding with pending bytes must fail");
    assert.equal(wasm.ff_wasm_flush(), -1, "flushing with pending bytes must fail");
    assert.equal(configure(), -1, "reconfiguration with pending bytes must fail");
    assert.equal(wasm.ff_wasm_encoded_frames(), index + 1);
    assert.deepEqual(pendingOutput(), chunk);
    wasm.ff_wasm_drain_output();
    assert.equal(wasm.ff_wasm_output_len(), 0);
    chunks.push(chunk);

    const prefix = join(caseDir, `prefix-${index + 1}.bin`);
    const decoded = join(caseDir, `prefix-${index + 1}.raw`);
    writeFileSync(prefix, Buffer.concat(chunks));
    run(decoder, codec === "av2"
      ? ["--rawvideo", "-o", decoded, prefix]
      : ["-b", prefix, "-o", decoded], `${decoded}.log`);
    assert.deepEqual(readFileSync(decoded), source.subarray(0, (index + 1) * pixels * 3));
  }

  assert.equal(wasm.ff_wasm_encode_frame(), -1, "configured frame limit must be terminal to input");
  check(wasm.ff_wasm_flush());
  assert.equal(wasm.ff_wasm_output_len(), 0, "these codecs emit complete prefixes before flush");
  assert.equal(wasm.ff_wasm_input_len(), 0);
  assert.equal(wasm.ff_wasm_encoded_frames(), phases.length);
  check(wasm.ff_wasm_flush());
  assert.equal(wasm.ff_wasm_encode_frame(), -1, "flushed session rejects input");
  wasm.ff_wasm_abort();
  assert.equal(wasm.ff_wasm_encoded_frames(), 0);
  assert.equal(wasm.ff_wasm_flush(), -1);
  check(configure());
  wasm.ff_wasm_abort();

  const encoded = Buffer.concat(chunks);
  const rawPath = join(caseDir, "source.gbrp");
  const nativePath = join(caseDir, "native.bin");
  writeFileSync(rawPath, source);
  run(native, ["encode", rawPath, "--video", `${width}x${height}:gbrp8`,
    "--frames", String(phases.length), "--encode", `${codec}:${nativePath}`,
    "--no-progress", "--set", "lossless=true", "--set", "gop=3"], join(caseDir, "native.log"));
  assert.deepEqual(encoded, readFileSync(nativePath), `${codec} native/WASM stream differs`);
  console.log(`${codec}: ${chunks.length} exact decoded prefixes, native bitstream parity, drain/flush/abort passed`);
}
