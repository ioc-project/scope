#!/bin/bash
# Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
# SPDX-License-Identifier: Apache-2.0
set -euo pipefail
umask 077

if [[ $# -lt 1 || $# -gt 2 || $1 != /* || ${2:-/} != /* ]]; then
  echo "Usage: INSTALLER.run -- /absolute/install/directory [/absolute/path/to/scope.env]" >&2
  echo "An environment file is required unless the installation directory already has .env." >&2
  exit 1
fi
install_dir="$1"
env_file="${2:-$install_dir/.env}"
if [[ ! -f "$env_file" ]]; then
  echo "Environment file not found: $env_file" >&2
  echo "Configure a copy of deploy/docker-compose/.env.template before installing." >&2
  exit 1
fi
if ! command -v docker >/dev/null 2>&1; then
  echo "Docker with the Compose plugin must be installed first." >&2
  exit 1
fi
docker compose version >/dev/null
docker info >/dev/null

payload="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
mkdir -p -- "$install_dir"
if [[ ! "$env_file" -ef "$install_dir/.env" ]]; then
  cp -- "$env_file" "$install_dir/.env"
fi
chmod 600 "$install_dir/.env"
cp -- "$payload/docker-compose.yml" "$payload/.env.template" "$payload/images.txt" "$install_dir/"
cp -R "$payload/config" "$payload/scripts" "$install_dir/"

compose=(docker compose --project-directory "$install_dir" -f "$install_dir/docker-compose.yml"
  --env-file "$install_dir/.env")
"${compose[@]}" config --quiet
docker image load --input "$payload/images.tar"
"${compose[@]}" up -d --no-build --pull never

echo "Containers started; deployment files are in $install_dir."
echo "Verify in the dashboard that an instrumented session appears under Applications > Inspect."
