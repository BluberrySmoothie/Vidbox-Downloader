// The same WebAssembly interface used by the player's vsdec.js.
// Only data is accepted on stdin; no downloaded JavaScript is evaluated.
'use strict';
let input = '';
process.stdin.setEncoding('utf8');
process.stdin.on('data', part => {
  input += part;
  if (input.length > 8 * 1024 * 1024) process.exit(1);
});
process.stdin.on('end', async () => {
  try {
    const data = JSON.parse(input);
    const module = await WebAssembly.compile(Buffer.from(data.wasm, 'base64'));
    if (WebAssembly.Module.imports(module).length) throw new Error('Unexpected WASM imports');
    const instance = await WebAssembly.instantiate(module, {});
    const ex = instance.exports;
    const encrypted = Buffer.from(data.encrypted, 'base64');
    const pointer = ex.alloc(encrypted.length);
    new Uint8Array(ex.memory.buffer, pointer, encrypted.length).set(encrypted);
    const length = ex.decrypt(pointer, encrypted.length);
    if (length < 0 || length > 1024 * 1024) throw new Error('Invalid decoded length');
    const text = new TextDecoder('utf-8', {fatal: true}).decode(
      new Uint8Array(ex.memory.buffer, pointer + 12, length));
    process.stdout.write(JSON.stringify(text.split('\n').map(s => s.trim()).filter(Boolean)));
  } catch (error) {
    process.stderr.write('Stream URL decoding failed: ' + error.message);
    process.exitCode = 1;
  }
});
