#!/bin/bash
# Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
# SPDX-License-Identifier: Apache-2.0
set -euo pipefail

if [[ $# -gt 1 || ${1:-} == --help || ${1:-} == -h ]]; then
  echo "Usage: $0 [OUTPUT.run]"
  echo "Pull the Compose images and create a makeself installer (default: dist/scope-installer.run)."
  if [[ $# -gt 1 ]]; then exit 1; fi
  exit 0
fi

for tool in docker makeself python3; do
  if ! command -v "$tool" >/dev/null 2>&1; then
    echo "Required packaging tool not found: $tool" >&2
    exit 1
  fi
done
docker compose version >/dev/null
docker info >/dev/null

script_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
repo_root="$(cd -- "$script_dir/../.." && pwd)"
compose_dir="$repo_root/deploy/docker-compose"
output="${1:-$repo_root/dist/scope-installer.run}"
if [[ -e "$output" || -L "$output" ]]; then
  echo "Refusing to overwrite existing output: $output" >&2
  exit 1
fi
mkdir -p -- "$(dirname -- "$output")"
output="$(cd -- "$(dirname -- "$output")" && pwd)/$(basename -- "$output")"

work_dir="$(mktemp -d)"
trap 'rm -rf -- "$work_dir"' EXIT
payload="$work_dir/payload"
mkdir -p "$payload"
compose=(docker compose --project-directory "$compose_dir"
  --env-file "$compose_dir/.env.template" -f "$compose_dir/docker-compose.yml")

# Only image names from the resolved model may enter the bundle, not environment values.
"${compose[@]}" config --format json |
  python3 -c 'import json, sys; print(json.dumps({
      name: service["image"] for name, service in json.load(sys.stdin)["services"].items()
  }))' > "$work_dir/images.json"
"${compose[@]}" config --no-interpolate --no-path-resolution --format json > "$work_dir/compose.json"
python3 - "$work_dir/compose.json" "$work_dir/images.json" "$payload/docker-compose.yml" <<'PY'
import json
import sys

with open(sys.argv[1]) as source:
    config = json.load(source)
with open(sys.argv[2]) as source:
    images = json.load(source)
for name, service in config["services"].items():
    service.pop("build", None)
    service["image"] = images[name]
with open(sys.argv[3], "w") as target:
    json.dump(config, target, indent=2)
    target.write("\n")
PY

cp -R "$compose_dir/config" "$compose_dir/scripts" "$payload/"
cp "$compose_dir/.env.template" "$payload/.env.template"
cp "$script_dir/install.sh" "$payload/install.sh"

compose=(docker compose --project-directory "$payload"
  --env-file "$payload/.env.template" -f "$payload/docker-compose.yml")
"${compose[@]}" pull
"${compose[@]}" config --images | LC_ALL=C sort -u > "$payload/images.txt"
images=()
while IFS= read -r image; do
  images+=("$image")
done < "$payload/images.txt"
if [[ ${#images[@]} -eq 0 ]]; then
  echo "Compose did not resolve any images to package." >&2
  exit 1
fi

docker image save --output "$payload/images.tar" "${images[@]}"
makeself --gzip "$payload" "$work_dir/scope-installer.run" \
  "SCOPE Docker Compose installer" /bin/bash ./install.sh
mv -- "$work_dir/scope-installer.run" "$output"
echo "Installer created: $output"
echo "Run: bash \"$output\" -- /absolute/install/directory /absolute/path/to/scope.env"
