"""Drive the unmodified demo HTML with headless Chromium and the demo server."""
import argparse
import importlib.util
import json
import os
import re
from pathlib import Path
import shutil
import signal
import socket
import subprocess
import tempfile
import threading
import time
from urllib.error import URLError
from urllib.request import ProxyHandler, Request, build_opener

CAPTURE_SIZE = 126

CAPTURE_HOOK = r"""
window.events = [];
window.failSend = false;
window.abortSocketClosed = false;
window.sampledRgba = [];
window.fixtureBlockedReads = 0;
let capture;

function paintFrame(phase) {
  const { context, track } = capture;
  context.fillStyle = "#23658a";
  context.fillRect(0, 0, 128, 128);
  context.fillStyle = "#d12847";
  context.fillRect(13 + 16 * phase, 17, 49, 59);
  context.fillStyle = "#28cb75";
  context.fillRect(76, 74 - 12 * phase, 38, 27);
  track.requestFrame();
}

const getImageData = CanvasRenderingContext2D.prototype.getImageData;
CanvasRenderingContext2D.prototype.getImageData = function (...args) {
  const image = getImageData.apply(this, args);
  if (this.canvas.id === "preview" && !window.failSend) {
    window.sampledRgba.push(Array.from(image.data));
  }
  return image;
};
let inputNumber = 0;
Object.defineProperty(navigator.mediaDevices, "getDisplayMedia", {
  value: async () => {
    const canvas = document.createElement("canvas");
    canvas.width = 128;
    canvas.height = 128;
    const context = canvas.getContext("2d");
    const stream = canvas.captureStream(0);
    capture = { context, stream, track: stream.getVideoTracks()[0], requestedSecond: false };
    paintFrame(0);
    return stream;
  },
});
// Exercise the demo's own upload backpressure until the changed fixture
// picture is actually presented. The demo still reads and sends its own bytes.
const play = HTMLVideoElement.prototype.play;
HTMLVideoElement.prototype.play = function (...args) {
  if (this.srcObject === capture?.stream) capture.video = this;
  return play.apply(this, args);
};
const bufferedAmount = Object.getOwnPropertyDescriptor(WebSocket.prototype, "bufferedAmount");
Object.defineProperty(WebSocket.prototype, "bufferedAmount", {
  ...bufferedAmount,
  get() {
    if (capture?.awaitingSecond) {
      window.fixtureBlockedReads += 1;
      return Number.MAX_SAFE_INTEGER;
    }
    return bufferedAmount.get.call(this);
  },
});

function requestChangedFrame() {
  const fixture = capture;
  fixture.requestedSecond = true;
  fixture.awaitingSecond = true;
  const monitor = document.createElement("canvas");
  monitor.width = 1;
  monitor.height = 1;
  const context = monitor.getContext("2d", { willReadFrequently: true });

  function presented() {
    // This point is red in the initial patch and blue in the changed one.
    context.drawImage(fixture.video, 18, 20, 1, 1, 0, 0, 1, 1);
    const [red, , blue] = context.getImageData(0, 0, 1, 1).data;
    if (blue > red) {
      fixture.awaitingSecond = false;
    } else {
      fixture.video.requestVideoFrameCallback(presented);
    }
  }
  fixture.video.requestVideoFrameCallback(presented);
  paintFrame(1);
}

const instantiate = WebAssembly.instantiate;
WebAssembly.instantiate = async (...args) => {
  const result = await instantiate(...args);
  const native = result.instance.exports;
  const api = { ...native };
  for (const name of ["configure", "encode_frame", "drain_output", "flush", "abort"]) {
    api[`ff_wasm_${name}`] = (...params) => {
      const value = native[`ff_wasm_${name}`](...params);
      const pending = native.ff_wasm_output_len();
      if (name === "encode_frame" && value === 0 && !capture.requestedSecond) {
        requestChangedFrame();
      }
      window.events.push([name, value ?? null, pending]);
      return value;
    };
  }
  return { module: result.module, instance: { exports: api } };
};
const socketSend = WebSocket.prototype.send;
WebSocket.prototype.send = function (bytes) {
  if (bytes instanceof Uint8Array) {
    inputNumber += 1;
    if (window.failSend && inputNumber === 4) {
      this.addEventListener("close", () => {
        window.abortSocketClosed = true;
      }, { once: true });
      window.events.push(["send-error"]);
      throw new Error("injected second capture send failure");
    }
    window.events.push(["send", bytes.length]);
  } else if (typeof bytes === "string") {
    const message = JSON.parse(bytes);
    window.events.push([message.type, message.frames, message.bytes]);
  }
  return socketSend.call(this, bytes);
};
"""


def browser_versions(chromium: Path, chromedriver: Path) -> dict[str, str]:
    versions = {}
    builds = []
    for name, executable in (("chromium", chromium), ("chromedriver", chromedriver)):
        version = subprocess.check_output([executable, "--version"], text=True, timeout=15).strip()
        match = re.search(r"\b(\d+\.\d+\.\d+)\.\d+\b", version)
        if match is None:
            raise ValueError(f"cannot identify {name} version: {version}")
        versions[name] = version
        builds.append(match[1])
    if builds[0] != builds[1]:
        raise ValueError(f"Chromium and ChromeDriver builds differ: {versions}")
    return versions


def stop_driver(process: subprocess.Popen) -> None:
    try:
        if os.name == "posix":
            os.killpg(process.pid, signal.SIGTERM)
        elif process.poll() is None:
            process.terminate()
    except ProcessLookupError:
        pass
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()
    finally:
        if os.name == "posix":
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        process.wait(timeout=5)


def interrupt(signum, _frame):
    raise SystemExit(128 + signum)


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("chromium", type=Path)
    parser.add_argument("chromedriver", type=Path)
    parser.add_argument("wasm", type=Path)
    parser.add_argument("avm", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--chromium-arg", action="append", default=[])
    parser.add_argument("--browser-temp-dir", type=Path)
    args = parser.parse_args()
    demo = Path(__file__).resolve().parents[1] / "examples" / "wasm-screen-capture"
    packet = args.output.resolve()
    wasm = args.wasm.resolve()
    avm = args.avm.resolve()
    packet.mkdir()
    versions = browser_versions(args.chromium, args.chromedriver)
    (packet / "VERSIONS.json").write_text(json.dumps(versions, indent=2) + "\n")
    signal.signal(signal.SIGTERM, interrupt)
    static = packet/'served'
    static.mkdir()
    shutil.copyfile(demo/'index.html', static/'index.html')
    shutil.copyfile(wasm, static/'framefinery_wasm_target.wasm')
    spec = importlib.util.spec_from_file_location('demo_server', demo/'server.py')
    server = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(server)
    server.EXAMPLE_DIR = static
    os.environ['FRAMEFINERY_WASM_CAPTURE_DIR'] = str(packet/'recordings')
    http = server.ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
    threading.Thread(target=http.serve_forever, daemon=True).start()

    def wait(action, seconds=20):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            try:
                result = action()
                if result:
                    return result
            except URLError:
                pass
            time.sleep(0.1)
        raise RuntimeError('browser step timed out')

    with socket.socket() as probe:
        probe.bind(('127.0.0.1', 0))
        port = probe.getsockname()[1]
    driver = f'http://127.0.0.1:{port}'
    opener = build_opener(ProxyHandler({}))
    def call(path, data=None, method=None, timeout=30):
        body = json.dumps(data).encode() if data is not None else None
        request = Request(driver+path, body, {'Content-Type':'application/json'}, method=method)
        with opener.open(request, timeout=timeout) as response:
            return json.load(response)['value']

    with (
        tempfile.TemporaryDirectory(prefix="ff-chromium-", dir=args.browser_temp_dir) as profile,
        (packet / "CHROMEDRIVER.log").open("w") as log,
    ):
        with subprocess.Popen([args.chromedriver, f"--port={port}"], stdout=log, stderr=log,
                              start_new_session=os.name == "posix") as child:
            session = None
            try:
                wait(lambda: call('/status', timeout=2)['ready'])
                response = call('/session', {'capabilities': {'alwaysMatch': {'browserName':'chrome',
                    'goog:chromeOptions': {'binary':str(args.chromium),
                       'args':['--headless','--disable-background-networking','--remote-debugging-pipe',
                               f'--user-data-dir={profile}', *args.chromium_arg]}}}}, timeout=45)
                session = '/session/'+response['sessionId']
                caps = response['capabilities']
                (packet/'BROWSER.json').write_text(json.dumps(caps, indent=2))
                call(session+'/goog/cdp/execute', {'cmd':'Page.addScriptToEvaluateOnNewDocument',
                                                  'params':{'source':CAPTURE_HOOK}})
                call(session+'/url', {'url':f'http://127.0.0.1:{http.server_port}/'})
                def execute(script, *args):
                    return call(session+'/execute/sync', {'script':script,'args':args})
                def snapshot():
                    return execute("return {events, log: document.querySelector('#log').textContent};")
                wait(lambda: 'loaded FrameFinery WASM' in snapshot()['log'])
                execute("""
                    const [size] = arguments;
                    const values = {width: size, height: size, frames: 2,
                                    fps: 10, codec: 'av2', mode: 'lossless'};
                    for (const [id,value] of Object.entries(values)) {
                        document.getElementById(id).value=value;
                    }
                    document.querySelector('#start').click();
                """, CAPTURE_SIZE)
                wait(lambda: 'saved ' in snapshot()['log'])
                first = snapshot()
                require([event[0] for event in first['events']] == [
                    'configure','encode_frame','send','drain_output','encode_frame','send',
                    'drain_output','flush','finish','abort'], f"unexpected capture events: {first}")
                bytes_sent = sum(e[1] for e in first['events'] if e[0]=='send')
                require(first['events'][-2] == ['finish',2,bytes_sent], 'incorrect finish acknowledgement')
                require(all(e[2] == 0 for e in first['events'] if e[0] in ('drain_output','abort')),
                        'WASM output remained pending after drain or abort')
                captures = list((packet/'recordings').glob('*.obu'))
                require(len(captures) == 1 and captures[0].stat().st_size == bytes_sent,
                        'unexpected completed recording count or size')
                decoded = packet/'browser-recording.raw'
                with (packet/'BROWSER-DECODE.log').open('wb') as decode_log:
                    subprocess.run([avm,'--rawvideo','-o',decoded,captures[0]], check=True, timeout=30,
                                   stdout=decode_log,stderr=subprocess.STDOUT)
                require(execute("return fixtureBlockedReads") > 0, "fixture did not exercise backpressure")
                rgba_frames = execute("return sampledRgba;")
                require(len(rgba_frames) == 2, 'expected two observed browser frames')
                expected = []
                for samples in rgba_frames:
                    rgba = bytes(samples)
                    require(len(rgba) == CAPTURE_SIZE * CAPTURE_SIZE * 4, 'incorrect observed RGBA length')
                    red, green, blue = rgba[0::4], rgba[1::4], rgba[2::4]
                    require(red != green and green != blue and red != blue, 'capture fixture lost its color channels')
                    require(len(set(green)) > 1, "capture fixture lost its spatial pattern")
                    expected.append(green + blue + red)
                require(expected[0] != expected[1], "capture did not submit a changed picture")
                (packet / "browser-input.gbr").write_bytes(b"".join(expected))
                raw = decoded.read_bytes()
                frame_bytes = CAPTURE_SIZE * CAPTURE_SIZE * 3
                require(len(raw) == len(expected) * frame_bytes, 'incorrect AVM reconstruction length')
                for index, frame in enumerate(expected):
                    start = index * frame_bytes
                    require(raw[start:start + frame_bytes] == frame,
                            f"AVM reconstruction differs from observed browser input at frame {index}")
                execute("window.failSend = true; document.querySelector('#start').click();")
                wait(lambda: 'injected second capture send failure' in snapshot()['log'])
                final = snapshot()
                (packet/'EVENTS.json').write_text(json.dumps(final, indent=2))
                require([event[0] for event in final['events'][len(first['events']):]] == [
                    'configure','encode_frame','send','drain_output','encode_frame','send-error','abort'],
                    f"unexpected interrupted capture events: {final}")
                require(final['events'][-1][2] == 0, 'WASM output remained pending after interrupted capture')
                wait(lambda: execute("return abortSocketClosed && !document.querySelector('#start').disabled;"))
                partials = list((packet/'recordings').glob('*.part'))
                require(len(partials) == 1, 'expected one interrupted recording')
                sent_first = final['events'][len(first['events']) + 2][1]
                require(partials[0].read_bytes() == captures[0].read_bytes()[:sent_first],
                        'interrupted recording differs from the accepted first chunk')
                require(list((packet/'recordings').glob('*.obu')) == captures,
                        'interrupted capture changed the completed recording set')
                print('Chromium demo: stock-exact changed capture, send/drain/finish, abort after send failure')
            finally:
                try:
                    if session:
                        call(session, method='DELETE', timeout=5)
                finally:
                    try:
                        stop_driver(child)
                    finally:
                        http.shutdown()


if __name__ == "__main__":
    main()
