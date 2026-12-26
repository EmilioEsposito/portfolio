// Offline inventory for Node's bundled/effective roots and the image OS bundle.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const tls = require('node:tls');
const { X509Certificate } = require('node:crypto');

const compromised = cert => cert.subject.split('\n').includes('CN=emSign ECC Root CA - G3');
const parse = pems => pems.map(pem => new X509Certificate(pem));
const fingerprints = certs => new Set(certs.map(cert => cert.fingerprint256));

function check(certs, label) {
  assert.ok(certs.length, `${label}: no certificates loaded`);
  assert.ok(!certs.some(compromised), `${label}: compromised G3 root remains`);
  console.log(`${label}: ${certs.length} certificates; compromised G3 absent`);
}

function bundle(file, strict = false) {
  const text = fs.readFileSync(file, 'utf8');
  const pem = /-----BEGIN CERTIFICATE-----[\s\S]*?-----END CERTIFICATE-----/g;
  if (strict) assert.ok(!text.replace(pem, '').trim(), 'Expected a PEM-only CA bundle');
  return parse(text.match(pem) || []);
}

function checkSystem(roots, label, development, env) {
  const cloud = env.CODEX_CLOUD === '1' || env.CODEX_ENVIRONMENT_ID;
  if (!development || !cloud || !roots.some(compromised)) {
    return check(roots, label);
  }

  // In a rootless Codex image, require the same trust store with only G3
  // removed. Keep the managed proxy root and prevent lazy CA directory loads.
  const file = env.SSL_CERT_FILE;
  const dir = env.SSL_CERT_DIR;
  assert.ok(file && path.isAbsolute(file) && dir && path.isAbsolute(dir),
    'Codex needs explicit CA file and directory overrides');
  assert.ok(!dir.includes(':') && fs.readdirSync(dir).length === 0, 'SSL_CERT_DIR must be empty');
  assert.ok(env.CURL_CA_BUNDLE === file && env.REQUESTS_CA_BUNDLE === file,
    'curl and Requests must use the same CA bundle');
  assert.ok(env.NODE_TLS_REJECT_UNAUTHORIZED !== '0', 'Node TLS verification must be enabled');
  const selected = bundle(file, true);
  check(selected, 'Codex CA bundle');
  const expected = fingerprints(roots.filter(cert => !compromised(cert)));
  const actual = fingerprints(selected);
  assert.ok(actual.size === expected.size && [...expected].every(id => actual.has(id)),
    'Codex CA bundle must match all system roots except G3');
  for (const name of ['NODE_EXTRA_CA_CERTS', 'NPM_CONFIG_CAFILE', 'npm_config_cafile']) {
    if (!env[name] || env[name] === file) continue;
    const extra = bundle(env[name], true);
    assert.ok(extra.length && extra.every(cert => expected.has(cert.fingerprint256)),
      `${name} must use roots from the verified bundle`);
  }
}

if (require.main === module) {
  console.log(`Node ${process.version}, OpenSSL ${process.versions.openssl}`);
  check(parse(tls.rootCertificates), 'Node bundled roots');
  check(parse(tls.getCACertificates('default')), 'Node effective default roots');
  const development = process.argv[2] === '--development';
  for (const file of process.platform === 'linux' ? ['/etc/ssl/cert.pem', '/etc/ssl/certs/ca-certificates.crt'] : []) {
    if (fs.existsSync(file)) checkSystem(bundle(file), file, development, process.env);
  }
}

module.exports = { checkSystem };
