#!/usr/bin/env bash
#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
# Build the Lite UI and copy it into the scope_lite package, so that the wheel carries it.
# Run from anywhere; build the wheel afterwards: `uv build --package ioc-scope-lite`.
set -euo pipefail
root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd)"
target="$root/backend/lite/src/scope_lite/ui_dist"
cd "$root/lite-ui"
corepack enable
yarn install --immutable
yarn build
rm -rf "$target"
cp -R dist "$target"
test -f "$target/index.html"
echo "Lite UI bundled in $target"
