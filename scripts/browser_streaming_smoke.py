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

CAPTURE_HOOK = r"""
window.events = [];
window.failSend = false;
window.abortSocketClosed = false;
let inputNumber = 0;
Object.defineProperty(navigator.mediaDevices, "getDisplayMedia", {
  value: async () => {
    const canvas = document.createElement("canvas");
    canvas.width = 128;
    canvas.height = 128;
    const context = canvas.getContext("2d");
    context.fillStyle = "#23658a";
    context.fillRect(0, 0, 128, 128);
    const stream = canvas.captureStream(30);
    window.captureCanvas = canvas;
    return stream;
  },
});
const instantiate = WebAssembly.instantiate;
WebAssembly.instantiate = async (...args) => {
  const result = await instantiate(...args);
  const native = result.instance.exports;
  const api = { ...native };
  for (const name of ["configure", "encode_frame", "drain_output", "flush", "abort"]) {
    api[`ff_wasm_${name}`] = (...params) => {
      const value = native[`ff_wasm_${name}`](...params);
      const pending = native.ff_wasm_output_len();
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
                def execute(script):
                    return call(session+'/execute/sync', {'script':script,'args':[]})
                def snapshot():
                    return execute("return {events, log: document.querySelector('#log').textContent};")
                wait(lambda: 'loaded FrameFinery WASM' in snapshot()['log'])
                execute("""
                    for (const [id,value] of Object.entries({width:128,height:128,frames:2,fps:10,codec:'av2',mode:'lossless'})) {
                        document.getElementById(id).value=value;
                    }
                    document.querySelector('#start').click();
                """)
                wait(lambda: 'saved ' in snapshot()['log'])
                first = snapshot()
                assert [event[0] for event in first['events']] == [
                    'configure','encode_frame','send','drain_output','encode_frame','send',
                    'drain_output','flush','finish','abort'], first
                bytes_sent = sum(e[1] for e in first['events'] if e[0]=='send')
                assert first['events'][-2] == ['finish',2,bytes_sent]
                assert all(e[2]==0 for e in first['events'] if e[0] in ('drain_output','abort'))
                captures = list((packet/'recordings').glob('*.obu'))
                assert len(captures)==1 and captures[0].stat().st_size==bytes_sent
                decoded = packet/'browser-recording.raw'
                with (packet/'BROWSER-DECODE.log').open('wb') as decode_log:
                    subprocess.run([avm,'--rawvideo','-o',decoded,captures[0]], check=True, timeout=30,
                                   stdout=decode_log,stderr=subprocess.STDOUT)
                assert decoded.stat().st_size == 2*128*128*3
                execute("window.failSend = true; document.querySelector('#start').click();")
                wait(lambda: 'injected second capture send failure' in snapshot()['log'])
                final = snapshot()
                (packet/'EVENTS.json').write_text(json.dumps(final, indent=2))
                assert [event[0] for event in final['events'][len(first['events']):]] == [
                    'configure','encode_frame','send','drain_output','encode_frame','send-error','abort'], final
                assert final['events'][-1][2]==0
                wait(lambda: execute("return abortSocketClosed && !document.querySelector('#start').disabled;"))
                partials = list((packet/'recordings').glob('*.part'))
                assert len(partials) == 1
                sent_first = final['events'][len(first['events']) + 2][1]
                assert partials[0].read_bytes() == captures[0].read_bytes()[:sent_first]
                assert list((packet/'recordings').glob('*.obu'))==captures
                print('Chromium demo: real capture hook, drain after sends, flush before finish, abort after send failure')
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
