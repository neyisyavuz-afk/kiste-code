// Load hook for node_strip_types.mjs: .ts/.mts/.cts files are loaded with their types stripped by amaro.
import { readFile } from 'node:fs/promises';
import { createRequire } from 'node:module';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

const { transformSync } = createRequire(import.meta.url)('amaro');  // found via NODE_PATH

async function packageType(file) {
  for (let dir = dirname(file); ; dir = dirname(dir)) {
    try {
      return JSON.parse(await readFile(join(dir, 'package.json'), 'utf8')).type === 'module' ? 'module' : 'commonjs';
    } catch (err) {
      if (err.code !== 'ENOENT') throw err;
    }
    if (dirname(dir) === dir) return 'commonjs';
  }
}

export async function load(url, context, nextLoad) {
  const match = url.startsWith('file:') && /\.([mc]?)ts$/.exec(new URL(url).pathname);
  if (!match) return nextLoad(url, context);
  const file = fileURLToPath(url);
  const { code } = transformSync(await readFile(file, 'utf8'), { mode: 'strip-only' });
  const format = match[1] === 'm' ? 'module' : match[1] === 'c' ? 'commonjs' : await packageType(file);
  return { format, source: code, shortCircuit: true };
}
