#!/bin/bash
# Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
# SPDX-License-Identifier: Apache-2.0
set -euo pipefail

script_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
export REAL_DOCKER
REAL_DOCKER="$(command -v docker)"
command -v makeself >/dev/null
export PACKAGE_TEST_DIR
PACKAGE_TEST_DIR="$(mktemp -d)"
trap 'rm -rf -- "$PACKAGE_TEST_DIR"' EXIT
mkdir -p "$PACKAGE_TEST_DIR/bin"

# Use real Compose parsing and makeself, but never pull images or start containers.
cat > "$PACKAGE_TEST_DIR/bin/docker" <<'SH'
#!/bin/bash
set -euo pipefail
original=("$@")
case "$1" in
  info) exit 0 ;;
  image)
    case "$2" in
      save)
        [[ "$3" == --output ]]
        printf 'test image archive\n' > "$4"
        shift 4
        printf '%s\n' "$@" > "$PACKAGE_TEST_DIR/saved-images"
        ;;
      load)
        [[ "$3" == --input ]]
        grep -qx 'test image archive' "$4"
        echo loaded >> "$PACKAGE_TEST_DIR/loads"
        ;;
      *) exit 1 ;;
    esac
    ;;
  compose)
    shift
    while [[ $# -gt 0 ]]; do
      case "$1" in
        --project-directory|--env-file|-f) shift 2 ;;
        version|config) exec "$REAL_DOCKER" "${original[@]}" ;;
        pull)
          if [[ ${PACKAGE_TEST_FAIL_PULL:-0} == 1 ]]; then
            echo "Simulated pull failure" >&2
            exit 1
          fi
          exit 0
          ;;
        up)
          printf '%s\n' "$@" > "$PACKAGE_TEST_DIR/start-args"
          exit "${PACKAGE_TEST_FAIL_UP:-0}"
          ;;
        *) echo "Unexpected Compose argument: $1" >&2; exit 1 ;;
      esac
    done
    ;;
  *) echo "Unexpected Docker call: $*" >&2; exit 1 ;;
esac
SH
chmod +x "$PACKAGE_TEST_DIR/bin/docker"
export PATH="$PACKAGE_TEST_DIR/bin:$PATH"

installer="$PACKAGE_TEST_DIR/scope installer.run"
SCOPE_VERSION=packaging-test SCOPE_IMAGE_REGISTRY=example.invalid/scope \
  LLM_GATEWAY_API_KEY=packaging-secret NEO4J_PASSWORD=packaging-password \
  "$script_dir/package.sh" "$installer"
bash "$installer" --check

install_dir="$PACKAGE_TEST_DIR/installed scope"
env_file="$PACKAGE_TEST_DIR/runtime.env"
cp "$script_dir/../docker-compose/.env.template" "$env_file"
bash "$installer" -- "$install_dir" "$env_file"
test -f "$install_dir/config/nginx.conf"
test -f "$install_dir/scripts/session-end-trigger.sh"
cmp "$env_file" "$install_dir/.env"
diff -u "$PACKAGE_TEST_DIR/saved-images" "$install_dir/images.txt"
LC_ALL=C sort -u "$PACKAGE_TEST_DIR/saved-images" > "$PACKAGE_TEST_DIR/unique-images"
diff -u "$PACKAGE_TEST_DIR/unique-images" "$PACKAGE_TEST_DIR/saved-images"
grep -q 'example.invalid/scope/scope-api:packaging-test' "$install_dir/docker-compose.yml"
grep -q 'LLM_MODEL_NAME.*set LLM_MODEL_NAME' "$install_dir/docker-compose.yml"
if grep -Eq '"build":|packaging-secret|packaging-password|images.tar' "$install_dir/docker-compose.yml"; then
  echo "Generated Compose file leaked packaging values or retained build dependencies." >&2
  exit 1
fi
test ! -e "$install_dir/images.tar"
grep -qx -- --no-build "$PACKAGE_TEST_DIR/start-args"
grep -qx -- --pull "$PACKAGE_TEST_DIR/start-args"
grep -qx never "$PACKAGE_TEST_DIR/start-args"

# A second invocation must preserve the existing environment and work after extraction cleanup.
printf '\n# Preserve this configuration\n' >> "$install_dir/.env"
cp "$install_dir/.env" "$PACKAGE_TEST_DIR/expected.env"
bash "$installer" -- "$install_dir"
cmp "$PACKAGE_TEST_DIR/expected.env" "$install_dir/.env"

if "$script_dir/package.sh" "$installer"; then
  echo "Packaging unexpectedly overwrote an existing installer." >&2
  exit 1
fi
if PACKAGE_TEST_FAIL_PULL=1 "$script_dir/package.sh" "$PACKAGE_TEST_DIR/failed.run"; then
  echo "Packaging unexpectedly ignored a failed image pull." >&2
  exit 1
fi
test ! -e "$PACKAGE_TEST_DIR/failed.run"
if bash "$installer" -- "$PACKAGE_TEST_DIR/missing-env" "$PACKAGE_TEST_DIR/missing.env"; then
  echo "Installation unexpectedly accepted a missing environment file." >&2
  exit 1
fi
test ! -e "$PACKAGE_TEST_DIR/missing-env"
if PACKAGE_TEST_FAIL_UP=1 bash "$installer" -- "$install_dir"; then
  echo "Installation unexpectedly ignored a Compose startup failure." >&2
  exit 1
fi
echo "Packaging tests passed."
