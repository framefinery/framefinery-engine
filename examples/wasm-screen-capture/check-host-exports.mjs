import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

const contract = /<!-- wasm-host-exports:start -->([\s\S]*?)<!-- wasm-host-exports:end -->/g;
const guides = [
  new URL("../../AGENTS.md", import.meta.url),
  new URL("./README.md", import.meta.url),
];

export function checkHostExports(module, documents = guides) {
  const functions = new Set(WebAssembly.Module.exports(module)
    .filter(({ kind }) => kind === "function")
    .map(({ name }) => name));

  for (const document of documents) {
    const source = readFileSync(document, "utf8");
    const sections = [...source.matchAll(contract)];
    assert.equal(sections.length, 1, `${document}: expected one operational WASM host section`);
    const identifiers = sections[0][1].match(/\bff_wasm_[A-Za-z0-9_]+\b/g) ?? [];
    assert.ok(identifiers.length > 0, `${document}: no documented WASM function names`);
    for (const name of identifiers) {
      assert.ok(functions.has(name), `${document}: compiled WASM does not export ${name}`);
    }
  }
}
