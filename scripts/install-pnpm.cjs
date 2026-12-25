// Node 26 no longer includes Corepack. Check the exact package.json digest before
// extracting or executing pnpm. This helper runs in both Docker images and setup.
const { createHash } = require('node:crypto');
const { execFileSync } = require('node:child_process');
const { mkdtempSync, readFileSync, rmSync, writeFileSync } = require('node:fs');
const { tmpdir } = require('node:os');
const { join } = require('node:path');

async function install() {
  const { packageManager } = JSON.parse(readFileSync('package.json', 'utf8'));
  const pin = /^pnpm@(\d+\.\d+\.\d+)\+sha512\.([a-f0-9]{128})$/.exec(packageManager);
  if (!pin) throw new Error('Expected packageManager to pin pnpm with SHA-512');
  const [, version, digest] = pin;
  const response = await fetch(`https://registry.npmjs.org/pnpm/-/pnpm-${version}.tgz`, {
    signal: AbortSignal.timeout(60000),
  });
  if (!response.ok) throw new Error(`pnpm download failed (HTTP ${response.status})`);
  const bytes = Buffer.from(await response.arrayBuffer());
  if (createHash('sha512').update(bytes).digest('hex') !== digest) {
    throw new Error('pnpm archive does not match packageManager');
  }
  const dir = mkdtempSync(join(tmpdir(), 'pnpm-'));
  try {
    const file = join(dir, 'pnpm.tgz');
    writeFileSync(file, bytes);
    execFileSync('npm', [
      'install', '--global', '--offline', '--ignore-scripts', '--no-audit', '--no-fund', file,
    ], { stdio: 'inherit' });
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
}

install().catch((error) => {
  console.error(error.message);
  process.exitCode = 1;
});
