#!/usr/bin/env bash
#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
# Fail unless every wheel given carries the Lite UI.
set -euo pipefail
for wheel in "$@"; do
  listing="$(unzip -l "$wheel")"
  grep -q "scope_lite/ui_dist/index.html" <<<"$listing" || { echo "$wheel has no Lite UI" >&2; exit 1; }
  echo "$wheel carries the Lite UI"
done
