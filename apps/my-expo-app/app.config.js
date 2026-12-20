const fs = require('node:fs');
const path = require('node:path');

// Only two public values belong in the Expo configuration. Never populate the
// bundler's environment with the API's credentials.
function mobileSettings() {
  if (process.env.EXPO_PUBLIC_CLERK_PUBLISHABLE_KEY && process.env.CUSTOM_RAILWAY_BACKEND_URL) return {};
  if (process.env.DEV_CONFIG_SOURCE === '1password') {
    const common = require('node:child_process').execFileSync(
      'git', ['rev-parse', '--path-format=absolute', '--git-common-dir'],
      { cwd: __dirname, encoding: 'utf8' },
    ).trim();
    const settings = path.resolve(common, '../.local/dev-settings.json');
    if (!fs.existsSync(settings)) return {};
    try {
      return JSON.parse(fs.readFileSync(settings, 'utf8')).expo ?? {};
    } catch {
      throw new Error('Cannot read local Expo settings.');
    }
  }
  const file = path.resolve(__dirname, '../../.env');
  return fs.existsSync(file) ? require('dotenv').parse(fs.readFileSync(file)) : {};
}

const settings = mobileSettings();

// Load and validate Clerk key
const clerkPublishableKey = process.env.EXPO_PUBLIC_CLERK_PUBLISHABLE_KEY || settings.EXPO_PUBLIC_CLERK_PUBLISHABLE_KEY;
if (!clerkPublishableKey) {
  throw new Error('Missing EXPO_PUBLIC_CLERK_PUBLISHABLE_KEY in Expo settings.');
}
if (!/^pk_(test|live)_/.test(clerkPublishableKey)) throw new Error('Expected a Clerk publishable key.');

// Load and validate the backend URL
const customRailwayBackendUrl = process.env.CUSTOM_RAILWAY_BACKEND_URL || settings.CUSTOM_RAILWAY_BACKEND_URL;
if (!customRailwayBackendUrl) {
  throw new Error('Missing CUSTOM_RAILWAY_BACKEND_URL in Expo settings.');
}

module.exports = {
  "expo": {
    "name": "Sernia Capital",
    "slug": "my-expo-app",
    "version": "1.0.0",
    "orientation": "portrait",
    "icon": "./assets/images/icon.png",
    "scheme": "myexpoapp",
    "userInterfaceStyle": "automatic",
    "newArchEnabled": true,
    "ios": {
      "supportsTablet": true,
      "bundleIdentifier": "com.eesposito.portfolio",
      "infoPlist": {
        "ITSAppUsesNonExemptEncryption": false
      }
    },
    "android": {
      "adaptiveIcon": {
        "foregroundImage": "./assets/images/adaptive-icon.png",
        "backgroundColor": "#ffffff"
      },
      "edgeToEdgeEnabled": true
    },
    "web": {
      "bundler": "metro",
      "output": "static",
      "favicon": "./assets/images/favicon.png"
    },
    "plugins": [
      "expo-router",
      "expo-notifications",
      [
        "expo-splash-screen",
        {
          "image": "./assets/images/splash-icon.png",
          "imageWidth": 200,
          "resizeMode": "contain",
          "backgroundColor": "#ffffff"
        }
      ]
    ],
    "experiments": {
      "typedRoutes": true
    },
    "extra": {
      "clerkPublishableKey": clerkPublishableKey,
      "apiBaseUrl": customRailwayBackendUrl,
      "eas": {
        "projectId": "27de649a-d093-4196-a459-e6f1d94ed905"
      }
    },
    "updates": {
      "url": "https://u.expo.dev/27de649a-d093-4196-a459-e6f1d94ed905"
    },
    "runtimeVersion": {
      "policy": "appVersion"
    }
  }
}
