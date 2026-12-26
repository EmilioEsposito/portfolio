#!/usr/bin/env bash
set -euo pipefail
# Run from the repository root in disposable Linux development environments.
# Use the configured version if available. No changes to the system Node install.
setup_remote_node() {
  local version prefix arch archive base wanted checksums
  version="$(<.nvmrc)"
  prefix="$HOME/.local/share/portfolio/node-$version"
  export PATH="$prefix/bin:$PATH"
  if [[ "$(node --version 2>/dev/null)" != "v$version" ]]; then
    case "$(uname -m)" in
      x86_64) arch=x64 ;;
      aarch64|arm64) arch=arm64 ;;
      *) echo "Install Node $version for this architecture first" >&2; return 1 ;;
    esac
    archive="node-v$version-linux-$arch.tar.xz"
    base="https://nodejs.org/dist/v$version"
    checksums="$PWD/scripts/node-linux.sha256"
    (
      set -e
      dir="$(mktemp -d)"
      trap 'rm -rf "$dir"' EXIT
      cd "$dir"
      curl -fsSLO "$base/$archive"
      awk -v file="$archive" '$2 == file' "$checksums" | sha256sum --check -
      mkdir -p "$prefix"
      tar -xJf "$archive" -C "$prefix" --strip-components=1
    )
  fi
  node scripts/check-node-trust.cjs --development
  wanted="$(node -p "require('./package.json').packageManager.split('+')[0].slice(5)")"
  if [[ "$(pnpm --version 2>/dev/null)" != "$wanted" ]]; then
    # Hosted shells can export an uppercase prefix that wins over npm_config_prefix.
    env -u npm_config_prefix NPM_CONFIG_PREFIX="$prefix" node --use-env-proxy scripts/install-pnpm.cjs
  fi
  [[ "$(pnpm --version)" == "$wanted" ]]
}
setup_remote_node
