const path = require('path');
const { getDefaultConfig } = require('expo/metro-config');

const config = getDefaultConfig(__dirname);
config.watchFolders = [
  __dirname,
  path.resolve(__dirname, '../../node_modules'),
  path.resolve(__dirname, '../../packages/domain'),
  path.resolve(__dirname, '../../packages/fixtures'),
  path.resolve(__dirname, '../../packages/design-tokens'),
];
config.resolver.unstable_enablePackageExports = true;
config.resolver.assetExts = [...config.resolver.assetExts, 'wasm'];
module.exports = config;
