// Verifies that every workspace package resolves the exact pinned direct
// dependencies and tests whether an undeclared transitive dependency
// ("fast-querystring", pulled in by fastify) is blocked or leaked into apps/web.
import { readFileSync, existsSync } from 'node:fs';
import { createRequire } from 'node:module';
import { dirname, join } from 'node:path';

const root = process.argv[2] || process.cwd();

function findPkgVersion(req, pkgName) {
  let dir = dirname(req.resolve(pkgName));
  for (let i = 0; i < 8; i++) {
    const candidate = join(dir, 'package.json');
    if (existsSync(candidate)) {
      const data = JSON.parse(readFileSync(candidate, 'utf8'));
      if (data.name === pkgName) return data.version;
    }
    dir = dirname(dir);
  }
  throw new Error(`Could not locate package.json for ${pkgName}`);
}

const checks = [
  ['.', ['typescript', 'eslint', 'prettier']],
  ['packages/shared', ['zod', 'date-fns', 'picocolors']],
  ['apps/api', ['fastify', 'pino', 'commander', 'dotenv']],
  ['apps/web', ['react', 'react-dom', 'vite']],
];

const resolved = {};
for (const [dir, pkgs] of checks) {
  const req = createRequire(join(root, dir, 'package.json'));
  for (const name of pkgs) {
    resolved[`${dir}:${name}`] = findPkgVersion(req, name);
  }
}

// Phantom dependency probe: apps/web never declared "fast-querystring" (a transitive dep of fastify).
const webReq = createRequire(join(root, 'apps/web/package.json'));
let phantomBlocked = false;
try {
  webReq.resolve('fast-querystring');
  phantomBlocked = false;
} catch {
  phantomBlocked = true;
}

console.log(JSON.stringify({ resolved, phantomBlocked }));
