const { getDefaultConfig } = require('expo/metro-config');
const path = require('node:path');

const config = getDefaultConfig(__dirname);
const workspaceRoot = path.resolve(__dirname, '../..');

// Metro includes the app itself. Only expose the shared mobile sources and
// pnpm dependencies alongside it, including when a device connects over LAN.
config.watchFolders = [
  path.join(workspaceRoot, 'packages/ui'),
  path.join(workspaceRoot, 'packages/features'),
  path.join(workspaceRoot, 'node_modules'),
];
config.resolver.blockList = [
  ...[config.resolver.blockList].flat(),
  /(?:^|[\\/])\.local(?:[\\/]|$)/,
];

module.exports = config;
