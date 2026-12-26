// The Codex and Claude Code setups share guards, hooks and skills. These tests keep the
// two registrations in step and check the parts that only one harness runs.
const assert = require('node:assert/strict');
const { execFileSync, spawnSync } = require('node:child_process');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { test } = require('node:test');

const root = path.resolve(__dirname, '../..');
const read = file => fs.readFileSync(path.join(root, file), 'utf8');
const claude = JSON.parse(read('.claude/settings.json')).hooks;
const codex = JSON.parse(read('.codex/hooks.json')).hooks;
const PRODUCTION = '50022d5c-db02-4a48-8b5c-864f04af5118';

const run = (script, args, input, env = {}) => spawnSync('bash', [path.join(root, script), ...args], {
  input: JSON.stringify(input), encoding: 'utf8', env: { ...process.env, ...env },
});
const guard = (name, tool_name, tool_input) => run('.codex/hooks/guard.sh', [name], { tool_name, tool_input });

function tempRepo(t) {
  const dir = fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(), 'agent-setup-')));
  t.after(() => fs.rmSync(dir, { recursive: true, force: true }));
  execFileSync('git', ['init', '-q'], { cwd: dir });
  return dir;
}

test('Codex guards every tool that Claude Code guards', () => {
  const codexMatchers = codex.PreToolUse.map(entry => new RegExp(entry.matcher));
  for (const { matcher } of claude.PreToolUse) {
    for (const action of matcher.match(/\((.*)\)/)[1].split('|')) {
      for (const name of [action, action.replaceAll('-', '_')]) {
        assert.ok(codexMatchers.some(m => m.test(`mcp__some_server__${name}`)), name);
      }
    }
  }
});

test('every registered hook script exists', () => {
  const commands = [claude, codex].flatMap(hooks =>
    Object.values(hooks).flat().flatMap(entry => entry.hooks.map(hook => hook.command)));
  assert.ok(commands.length > 5);
  for (const command of commands) {
    const script = command.match(/\/(\.(?:claude|codex)\/[\w./-]+\.sh)/)?.[1];
    assert.ok(script && fs.existsSync(path.join(root, script)), command);
    assert.doesNotMatch(command, /\/Users\/|\/home\//, 'hook paths must not name one machine');
  }
});

test('the Codex guard blocks what Claude Code would ask about', () => {
  const blocked = [
    guard('neon', 'mcp__neon__run_sql', { sql: 'DELETE FROM contacts' }),
    guard('neon', 'mcp__neon__delete_branch', {}),
    guard('railway', 'mcp__railway__set-variables', { projectId: 'p' }),
    guard('railway', 'mcp__railway__set-variables', { projectId: 'p', environmentId: PRODUCTION }),
    guard('railway', 'mcp__railway__delete_service', { projectId: 'p', environmentId: 'pr-env' }),
    guard('missing', 'mcp__neon__run_sql', { sql: 'SELECT 1' }),
  ];
  for (const result of blocked) {
    assert.equal(result.status, 2);
    assert.match(result.stderr, /blocked/);
  }
  assert.match(blocked[0].stderr, /not provably read-only/);
});

test('the Codex guard leaves other calls to normal approval, with no output', () => {
  for (const result of [
    guard('neon', 'mcp__neon__run_sql', { sql: 'SELECT 1' }),
    guard('railway', 'mcp__railway__set-variables', { projectId: 'p', environmentId: 'pr-env' }),
  ]) {
    assert.equal(result.status, 0, result.stderr);
    assert.equal(result.stdout + result.stderr, '');
  }
});

test('the formatter reads both harnesses\' edit payloads', { skip: !fs.existsSync(path.join(root, '.venv/bin/ruff')) && spawnSync('ruff', ['--version']).status !== 0 }, t => {
  const dir = tempRepo(t);
  const env = { PATH: `${path.join(root, '.venv/bin')}:${process.env.PATH}` };
  const ugly = 'x = {  "a":1 }\n';
  const files = ['claude.py', 'added.py', 'has space.py', 'notes.md'];
  for (const name of files) fs.writeFileSync(path.join(dir, name), ugly);
  const command = '*** Begin Patch\n*** Add File: added.py\n+x\n*** Update File: has space.py\n@@\n*** Update File: notes.md\n*** Delete File: gone.py\n*** End Patch';
  run('.claude/hooks/ruff-format.sh', [], { cwd: dir, tool_input: { file_path: path.join(dir, 'claude.py') } }, env);
  run('.claude/hooks/ruff-format.sh', [], { cwd: dir, tool_input: { command } }, env);
  const text = name => fs.readFileSync(path.join(dir, name), 'utf8');
  for (const name of files.slice(0, 3)) assert.equal(text(name), 'x = {"a": 1}\n', name);
  assert.equal(text('notes.md'), ugly);
});

test('only Codex development can replace an immutable CA store with the same roots minus G3', t => {
  const { checkSystem } = require('../check-node-trust.cjs');
  const { X509Certificate } = require('node:crypto');
  const [first, proxy, other] = require('node:tls').rootCertificates;
  const dir = tempRepo(t);
  const file = path.join(dir, 'filtered.pem');
  const empty = path.join(dir, 'empty');
  const extra = path.join(dir, 'proxy.pem');
  fs.mkdirSync(empty);
  fs.writeFileSync(extra, proxy);
  const g3 = execFileSync('openssl', [
    'req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-keyout', '/dev/null',
    '-subj', '/CN=emSign ECC Root CA - G3', '-days', '1',
  ], { encoding: 'utf8', stdio: ['ignore', 'pipe', 'pipe'] });
  const system = [first, proxy, g3].map(pem => new X509Certificate(pem));
  const env = {
    CODEX_CLOUD: '1', SSL_CERT_DIR: empty, SSL_CERT_FILE: file,
    CURL_CA_BUNDLE: file, REQUESTS_CA_BUNDLE: file, NODE_EXTRA_CA_CERTS: extra,
  };
  const verify = (overrides = {}, development = true) =>
    checkSystem(system, 'test system', development, { ...env, ...overrides });
  const write = (...certs) => fs.writeFileSync(file, certs.join('\n'));
  write(proxy, first);
  verify();
  assert.throws(() => verify({}, false), /compromised G3/);
  assert.throws(() => verify({ CODEX_CLOUD: '' }), /compromised G3/);
  assert.throws(() => verify({ SSL_CERT_DIR: dir }), /must be empty/);
  assert.throws(() => verify({ CURL_CA_BUNDLE: '' }), /same CA bundle/);
  assert.throws(() => verify({ REQUESTS_CA_BUNDLE: extra }), /same CA bundle/);
  assert.throws(() => verify({ NODE_TLS_REJECT_UNAUTHORIZED: '0' }), /verification/);
  for (const certs of [[first], [first, other], [first, proxy, other], [first, proxy, g3], []]) {
    write(...certs);
    assert.throws(() => verify(), /system roots|compromised G3|no certificates/);
  }
  write(first, proxy);
  fs.writeFileSync(extra, g3);
  assert.throws(() => verify(), /NODE_EXTRA_CA_CERTS/);
});

test('Cloud setup rejects a substituted Node archive before extraction', { skip: process.platform !== 'linux' }, t => {
  const dir = tempRepo(t);
  fs.mkdirSync(path.join(dir, 'scripts'));
  for (const file of ['.nvmrc', 'scripts/setup-remote-node.sh', 'scripts/node-linux.sha256']) {
    fs.copyFileSync(path.join(root, file), path.join(dir, file));
  }
  const fake = (name, body) =>
    fs.writeFileSync(path.join(dir, name), `#!/bin/sh\n${body}\n`, { mode: 0o755 });
  fake('node', 'echo v20.0.0');
  fake('uname', 'echo "$ARCH"');
  fake('curl', 'echo "unexpected data" > "${2##*/}"');
  fake('tar', 'touch "$HOME/extracted"');
  for (const arch of ['x86_64', 'aarch64']) {
    const result = spawnSync('bash', ['scripts/setup-remote-node.sh'], {
      cwd: dir, encoding: 'utf8', env: { HOME: dir, LC_ALL: 'C', ARCH: arch, PATH: `${dir}:${process.env.PATH}` },
    });
    assert.notEqual(result.status, 0);
    assert.match(result.stdout, /\.tar\.xz: FAILED/, result.stderr);
    assert.ok(!fs.existsSync(path.join(dir, 'extracted')));
  }
});

test('a new Cloud shell runs checks with the Node and pnpm selected during setup', t => {
  const dir = tempRepo(t);
  const version = read('.nvmrc').trim();
  const bin = path.join(dir, '.local/share/portfolio', `node-${version}`, 'bin');
  const old = path.join(dir, 'old');
  for (const folder of [bin, old, path.join(dir, 'scripts')]) fs.mkdirSync(folder, { recursive: true });
  for (const file of ['.nvmrc', 'scripts/setup-remote-node.sh', 'scripts/worktree-run.sh', 'scripts/check.sh']) {
    fs.copyFileSync(path.join(root, file), path.join(dir, file));
  }
  // Only the agent setup check should run in this fixture.
  execFileSync('git', ['add', 'scripts/check.sh'], { cwd: dir });
  const executable = (dir, name, body) =>
    fs.writeFileSync(path.join(dir, name), `#!/bin/sh\n${body}\n`, { mode: 0o755 });
  for (const name of ['node', 'pnpm', 'curl', 'npm']) executable(old, name, 'exit 99');
  executable(bin, 'node', `case "$1" in
    --version) echo v${version} ;;
    -p) echo 1.2.3 ;;
    -e|*check-node-trust.cjs) exit 0 ;;
    *) exit 1 ;;
  esac`);
  executable(bin, 'pnpm', 'if [ "$1" = --version ]; then echo 1.2.3; else echo "$1 with $(node --version)" > "$HOME/ran"; fi');
  const env = { HOME: dir, PATH: `${old}:${process.env.PATH}` };
  // Setup exits before the checks run. Its PATH cannot reach the new shells.
  execFileSync('bash', ['scripts/setup-remote-node.sh'], { cwd: dir, env });
  for (const marker of [{ CODEX_CLOUD: '1' }, { CODEX_ENVIRONMENT_ID: 'fixture' }, { CLAUDE_CODE_REMOTE: 'true' }]) {
    execFileSync('bash', ['scripts/check.sh'], { cwd: dir, env: { ...env, ...marker } });
    const ran = path.join(dir, 'ran');
    assert.equal(fs.readFileSync(ran, 'utf8'), `test:security with v${version}\n`);
    fs.rmSync(ran);
  }
});

test('check.sh prints one line for a check that passes and the end of one that fails', t => {
  const dir = tempRepo(t);
  fs.mkdirSync(path.join(dir, 'scripts'));
  fs.copyFileSync(path.join(root, 'scripts/check.sh'), path.join(dir, 'scripts/check.sh'));
  execFileSync('git', ['add', 'scripts/check.sh'], { cwd: dir });
  // A changed check.sh starts one check, and this stands in for it.
  const checks = exit => {
    const body = `#!/bin/sh\nseq 1 100\nexit ${exit}\n`;
    fs.writeFileSync(path.join(dir, 'scripts/worktree-run.sh'), body, { mode: 0o755 });
    return spawnSync('bash', ['scripts/check.sh'], { cwd: dir, encoding: 'utf8' });
  };
  const passed = checks(0);
  assert.equal(passed.stdout, 'security and agent setup tests: ok\n\nPassed: 1 check(s).\n');
  assert.equal(passed.status, 0);
  const failed = checks(1);
  assert.equal(failed.status, 1);
  const [, log] = failed.stdout.match(/tests: FAILED\. The last lines of (\S+):\n41\n/);
  assert.match(failed.stdout, /\n100\n[\s\S]*Failed: security and agent setup tests\n$/);
  assert.equal(fs.readFileSync(log, 'utf8').split('\n')[0], '1', 'the file has all of it');
  fs.rmSync(path.dirname(log), { recursive: true });
});

test('shared skills load in both harnesses', () => {
  const shared = path.join(root, '.agents/skills');
  for (const name of fs.readdirSync(shared)) {
    const text = fs.readFileSync(path.join(shared, name, 'SKILL.md'), 'utf8');
    const frontmatter = text.match(/^---\n([\s\S]*?)\n---\n/)?.[1] ?? '';
    assert.match(frontmatter, new RegExp(`^name: ${name}$`, 'm'), name);
    assert.match(frontmatter, /^description: \S/m, name);
  }
  const linked = fs.readdirSync(path.join(root, '.claude/skills'), { withFileTypes: true }).filter(e => e.isSymbolicLink());
  assert.ok(linked.length > 0);
  for (const { name } of linked) {
    assert.equal(fs.realpathSync(path.join(root, '.claude/skills', name)), path.join(fs.realpathSync(shared), name));
  }
});
