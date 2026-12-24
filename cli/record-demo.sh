#!/bin/sh
# Records stack/demo.gif: packs this checkout, installs it in a temporary folder so `npx ratified` runs it,
# and plays cli/demo.tape there with VHS (https://github.com/charmbracelet/vhs).
set -eu
repo=$(cd "$(dirname "$0")/.." && pwd)
command -v vhs >/dev/null 2>&1 || { echo "record-demo.sh: install VHS first (brew install vhs)" >&2; exit 1; }
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
cd "$work"
npm pack --silent --pack-destination "$work" "$repo" >/dev/null
npm install --silent --no-save --no-package-lock ./ratified-*.tgz
vhs "$repo/cli/demo.tape"
cp demo.gif "$repo/stack/demo.gif"
echo "wrote $repo/stack/demo.gif"
