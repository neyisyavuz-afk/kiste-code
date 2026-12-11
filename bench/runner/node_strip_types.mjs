// Type stripping for Node builds without built-in TypeScript (ERR_NO_TYPESCRIPT, e.g. distribution
// packages). Use: NODE_OPTIONS="--import <this file>" and NODE_PATH=<dir with node_modules/amaro>.
// amaro is the stripper that Node itself uses for --experimental-strip-types, so the semantics match:
// type annotations are erased, features that need code generation (enums, namespaces) stay errors.
// Does nothing when the running Node strips types itself.
import { register } from 'node:module';

if (!process.features.typescript) register('./node_strip_types_hooks.mjs', import.meta.url);
