import { readFileSync, writeFileSync } from 'node:fs';
import { stripTypeScriptTypes } from 'node:module';

const source = new URL('../index.ts', import.meta.url);
writeFileSync(new URL('../index.js', import.meta.url),
  stripTypeScriptTypes(readFileSync(source, 'utf8'), { mode: 'strip' }));
