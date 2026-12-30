#!/usr/bin/env bash
set -euo pipefail

# Build a versioned source release tarball in dist/captcha-<version>.tar.gz.
# Compatible with both macOS bsdtar and GNU tar.

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
cd "${PROJECT_ROOT}"

PYTHON_BIN=""
if command -v python3 >/dev/null 2>&1; then
  PYTHON_BIN="python3"
elif [ -x "${PROJECT_ROOT}/.venv/bin/python" ]; then
  PYTHON_BIN="${PROJECT_ROOT}/.venv/bin/python"
else
  echo "Error: python3 is required to parse pyproject.toml version." >&2
  exit 1
fi

VERSION="$("${PYTHON_BIN}" - <<'PY'
import pathlib, re, sys
path = pathlib.Path("pyproject.toml")
try:
    import tomllib
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    version = str(data["project"]["version"]).strip()
except Exception:
    text = path.read_text(encoding="utf-8")
    m = re.search(r'(?m)^version\s*=\s*"([^"]+)"', text)
    if not m:
        print("Error: unable to find project.version in pyproject.toml", file=sys.stderr)
        sys.exit(1)
    version = m.group(1).strip()

if not version or not re.match(r"^[0-9A-Za-z._+-]+$", version):
    print(f"Error: invalid version string: {version!r}", file=sys.stderr)
    sys.exit(1)
print(version)
PY
)"

DIST_DIR="${PROJECT_ROOT}/dist"
ARCHIVE_NAME="captcha-${VERSION}.tar.gz"
ARCHIVE_PATH="${DIST_DIR}/${ARCHIVE_NAME}"
PACKAGE_ROOT="captcha-${VERSION}"

mkdir -p "${DIST_DIR}"

STAGING_DIR="$(mktemp -d "${TMPDIR:-/tmp}/captcha-build.XXXXXX")"
trap 'rm -rf "${STAGING_DIR}"' EXIT

STAGE_ROOT="${STAGING_DIR}/${PACKAGE_ROOT}"
mkdir -p "${STAGE_ROOT}/scripts"

copy_if_exists() {
  local src="$1"
  local dst="$2"
  if [ -e "${src}" ]; then
    mkdir -p "$(dirname "${dst}")"
    cp -R "${src}" "${dst}"
  else
    echo "Warning: optional/missing path skipped: ${src}" >&2
  fi
}

# Required project metadata and runtime manifest
for file in pyproject.toml uv.lock .python-version .env.example README.md; do
  if [ ! -f "${file}" ]; then
    echo "Error: required file missing: ${file}" >&2
    exit 1
  fi
  cp "${file}" "${STAGE_ROOT}/${file}"
done

# Deployment scripts
for script_file in scripts/deploy.sh scripts/captcha.service; do
  if [ -f "${script_file}" ]; then
    cp "${script_file}" "${STAGE_ROOT}/${script_file}"
  else
    echo "Warning: deployment file missing: ${script_file}" >&2
  fi
done

# Application code and offline static assets
copy_if_exists "app" "${STAGE_ROOT}/app"
copy_if_exists "static" "${STAGE_ROOT}/static"

# Strip excluded files and directories from staging tree
find "${STAGE_ROOT}" \( \
  -name ".env" -o \
  -name ".env.local" -o \
  -name ".env.*.local" -o \
  -name ".venv" -o \
  -name ".venv-*" -o \
  -name ".uv-cache" -o \
  -name ".python" -o \
  -name ".git" -o \
  -name "__pycache__" -o \
  -name ".pytest_cache" -o \
  -name ".ruff_cache" -o \
  -name ".coverage" -o \
  -name ".coverage.*" -o \
  -name "htmlcov" -o \
  -name "dist" -o \
  -name "tests" -o \
  -name "test_*.py" -o \
  -name "*.pyc" -o \
  -name "*.pyo" -o \
  -name ".DS_Store" -o \
  -name "*.pem" -o \
  -name "*.key" -o \
  -name "id_rsa" -o \
  -name "id_ed25519" \
\) -prune -exec rm -rf {} +

# Exclude test images outside static/
find "${STAGE_ROOT}" -path "${STAGE_ROOT}/static" -prune -o -type f \( \
  -iname "*.png" -o \
  -iname "*.jpg" -o \
  -iname "*.jpeg" -o \
  -iname "*.webp" -o \
  -iname "*.bmp" -o \
  -iname "*.gif" \
\) -exec rm -f {} +

# Ensure deploy.sh is executable inside archive
if [ -f "${STAGE_ROOT}/scripts/deploy.sh" ]; then
  chmod 755 "${STAGE_ROOT}/scripts/deploy.sh"
fi

# Prevent macOS AppleDouble (._*) metadata files in bsdtar
export COPYFILE_DISABLE=1

TAR_ARGS=(-czf "${ARCHIVE_PATH}" -C "${STAGING_DIR}" "${PACKAGE_ROOT}")
if tar --version 2>/dev/null | grep -qi "bsdtar"; then
  TAR_ARGS=(--no-xattrs --no-mac-metadata -czf "${ARCHIVE_PATH}" -C "${STAGING_DIR}" "${PACKAGE_ROOT}")
fi

tar "${TAR_ARGS[@]}"

FILE_BYTES="$(wc -c < "${ARCHIVE_PATH}" | tr -d ' ')"
FILE_HUMAN="$(du -h "${ARCHIVE_PATH}" | awk '{print $1}')"

echo "Built release package: ${ARCHIVE_PATH}"
echo "Version: ${VERSION}"
echo "Size: ${FILE_HUMAN} (${FILE_BYTES} bytes)"

if command -v sha256sum >/dev/null 2>&1; then
  sha256sum "${ARCHIVE_PATH}"
elif command -v shasum >/dev/null 2>&1; then
  shasum -a 256 "${ARCHIVE_PATH}"
fi

echo "Archive contents summary:"
TOTAL_ENTRIES="$(tar -tzf "${ARCHIVE_PATH}" | wc -l | tr -d ' ')"
echo "Total entries: ${TOTAL_ENTRIES}"
tar -tzf "${ARCHIVE_PATH}" | head -n 40
if [ "${TOTAL_ENTRIES}" -gt 40 ]; then
  echo "... ($((TOTAL_ENTRIES - 40)) more entries)"
fi
