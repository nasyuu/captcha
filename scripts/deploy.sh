#!/usr/bin/env bash
set -euo pipefail

# Repeatable Linux deployment script with automatic rollback for Captcha OCR Service.
# Run on the target Linux host as root after extracting captcha-<version>.tar.gz:
#   sudo bash scripts/deploy.sh

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DEFAULT_SOURCE_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"

INSTALL_ROOT="${INSTALL_ROOT:-/opt/captcha}"
SERVICE_NAME="${SERVICE_NAME:-captcha}"
SERVICE_PATH_EXPLICIT="${SERVICE_PATH:-}"
RUN_USER="${RUN_USER:-captcha}"
RUN_GROUP="${RUN_GROUP:-captcha}"
MIN_DISK_MB="${MIN_DISK_MB:-5120}"
HEALTH_RETRIES="${HEALTH_RETRIES:-30}"
HEALTH_INTERVAL_SEC="${HEALTH_INTERVAL_SEC:-1}"
SOURCE_DIR="${SOURCE_DIR:-${DEFAULT_SOURCE_DIR}}"
DEPLOY_TEST_MODE="${DEPLOY_TEST_MODE:-0}"

usage() {
  cat <<EOF
Usage: sudo bash scripts/deploy.sh [options]

Options:
  --source <dir>        Extracted release directory (default: ${DEFAULT_SOURCE_DIR})
  --install-root <dir>  Installation root (default: ${INSTALL_ROOT})
  --user <user>         Non-root runtime user (default: ${RUN_USER})
  --group <group>       Runtime group (default: ${RUN_GROUP})
  --service-name <name> systemd service name (default: ${SERVICE_NAME})
  --service-path <path> systemd unit path (default: /etc/systemd/system/<service-name>.service)
  -h, --help            Show this help message
EOF
}

log() {
  echo "[deploy] $(date -u '+%Y-%m-%dT%H:%M:%SZ') $*"
}

die() {
  echo "[deploy] ERROR: $*" >&2
  exit 1
}

require_value() {
  local opt="$1"
  if [ "$#" -lt 2 ] || [ -z "$2" ]; then
    die "Option ${opt} requires a non-empty value."
  fi
}

while [ "$#" -gt 0 ]; do
  case "$1" in
    --source)
      require_value "$1" "${2:-}"
      SOURCE_DIR="$2"
      shift 2
      ;;
    --install-root)
      require_value "$1" "${2:-}"
      INSTALL_ROOT="$2"
      shift 2
      ;;
    --user)
      require_value "$1" "${2:-}"
      RUN_USER="$2"
      shift 2
      ;;
    --group)
      require_value "$1" "${2:-}"
      RUN_GROUP="$2"
      shift 2
      ;;
    --service-name)
      require_value "$1" "${2:-}"
      SERVICE_NAME="$2"
      shift 2
      ;;
    --service-path)
      require_value "$1" "${2:-}"
      SERVICE_PATH_EXPLICIT="$2"
      shift 2
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "Error: unknown argument: $1" >&2
      usage >&2
      exit 1
      ;;
  esac
done

validate_absolute_path() {
  local label="$1"
  local value="$2"
  local reject_root="${3:-false}"
  python3 - "${label}" "${value}" "${reject_root}" <<'PY'
import re, sys

label, value, reject_root = sys.argv[1], sys.argv[2], sys.argv[3] == "true"
if not value:
    print(f"Error: {label} must not be empty.", file=sys.stderr)
    sys.exit(1)
if any(ord(ch) < 32 or ord(ch) == 127 for ch in value) or any(ch.isspace() for ch in value):
    print(f"Error: {label} contains invalid whitespace or control characters: {value!r}", file=sys.stderr)
    sys.exit(1)
if not value.startswith("/"):
    print(f"Error: {label} must be an absolute path: {value!r}", file=sys.stderr)
    sys.exit(1)
if re.search(r"(^|/)\.\.(/|$)", value):
    print(f"Error: {label} must not contain path traversal ('..'): {value!r}", file=sys.stderr)
    sys.exit(1)
if reject_root and value.rstrip("/") == "":
    print(f"Error: {label} must not be '/'.", file=sys.stderr)
    sys.exit(1)
PY
}

validate_identifier() {
  local label="$1"
  local value="$2"
  local pattern="$3"
  local forbid_root="${4:-false}"
  python3 - "${label}" "${value}" "${pattern}" "${forbid_root}" <<'PY'
import re, sys

label, value, pattern, forbid_root = sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4] == "true"
if not value or not re.fullmatch(pattern, value):
    print(f"Error: invalid {label}: {value!r}", file=sys.stderr)
    sys.exit(1)
if ".." in value:
    print(f"Error: invalid {label} (must not contain '..'): {value!r}", file=sys.stderr)
    sys.exit(1)
if forbid_root and value == "root":
    print(f"Error: {label} must not be 'root'.", file=sys.stderr)
    sys.exit(1)
PY
}

# Normalize trailing slash on INSTALL_ROOT (after validating it isn't "/")
validate_absolute_path "--install-root" "${INSTALL_ROOT}" "true" || exit 1
INSTALL_ROOT="${INSTALL_ROOT%/}"
validate_identifier "--user" "${RUN_USER}" '^[a-z_][a-z0-9_-]*$' "true" || exit 1
validate_identifier "--group" "${RUN_GROUP}" '^[a-z_][a-z0-9_-]*$' "false" || exit 1
validate_identifier "--service-name" "${SERVICE_NAME}" '^[A-Za-z0-9][A-Za-z0-9_.@-]*$' "false" || exit 1

if [ -n "${SERVICE_PATH_EXPLICIT}" ]; then
  SERVICE_PATH="${SERVICE_PATH_EXPLICIT}"
else
  SERVICE_PATH="/etc/systemd/system/${SERVICE_NAME}.service"
fi
validate_absolute_path "--service-path" "${SERVICE_PATH}" "true" || exit 1

RELEASES_DIR="${INSTALL_ROOT}/releases"
SHARED_DIR="${INSTALL_ROOT}/shared"
ADMIN_DIR="${INSTALL_ROOT}/admin"
ADMIN_BACKUPS_DIR="${ADMIN_DIR}/backups"
STATE_DIR="${INSTALL_ROOT}/state"
CURRENT_LINK="${INSTALL_ROOT}/current"
ENV_FILE="${SHARED_DIR}/.env"
VERIFIED_STATE_FILE="${STATE_DIR}/verified-version"
VERIFIED_MARKER_NAME=".deploy-verified"

resolve_realpath() {
  python3 - "$1" <<'PY'
import os, sys
print(os.path.realpath(sys.argv[1]), end="")
PY
}

read_env_value() {
  local key="$1"
  local default_value="$2"
  if [ ! -f "${ENV_FILE}" ]; then
    printf '%s' "${default_value}"
    return 0
  fi
  python3 - "${ENV_FILE}" "${key}" "${default_value}" <<'PY'
import pathlib, sys

env_path, key, default_value = pathlib.Path(sys.argv[1]), sys.argv[2], sys.argv[3]
result = default_value

for raw_line in env_path.read_text(encoding="utf-8").splitlines():
    line = raw_line.strip()
    if not line or line.startswith("#") or "=" not in line:
        continue
    k, v = line.split("=", 1)
    if k.strip() != key:
        continue
    val = v.strip()
    if len(val) >= 2 and val[0] == val[-1] and val[0] in ('"', "'"):
        val = val[1:-1].strip()
    else:
        if "#" in val:
            val = val.split("#", 1)[0].strip()
    result = val if val else default_value

print(result, end="")
PY
}

compute_probe_url() {
  local app_host=""
  local app_port=""
  local probe_host=""
  app_host="$(read_env_value "APP_HOST" "127.0.0.1")"
  app_port="$(read_env_value "APP_PORT" "8000")"
  probe_host="${app_host}"
  if [ "${probe_host}" = "0.0.0.0" ] || [ "${probe_host}" = "::" ]; then
    probe_host="127.0.0.1"
  elif [ "${probe_host}" = "::1" ]; then
    probe_host="[::1]"
  fi
  printf 'http://%s:%s' "${probe_host}" "${app_port}"
}

render_systemd_unit() {
  local template_path="$1"
  local output_path="$2"
  local service_name="$3"
  local run_user="$4"
  local run_group="$5"
  local install_root="$6"

  python3 - "${template_path}" "${output_path}" "${service_name}" "${run_user}" "${run_group}" "${install_root}" <<'PY'
import pathlib, re, sys

template_path = pathlib.Path(sys.argv[1])
output_path = pathlib.Path(sys.argv[2])
replacements = {
    "__SERVICE_NAME__": sys.argv[3],
    "__RUN_USER__": sys.argv[4],
    "__RUN_GROUP__": sys.argv[5],
    "__INSTALL_ROOT__": sys.argv[6],
}

text = template_path.read_text(encoding="utf-8")
for placeholder, value in replacements.items():
    text = text.replace(placeholder, value)

leftover = sorted(set(re.findall(r"__[A-Z0-9_]+__", text)))
if leftover:
    print(f"Error: unresolved placeholders in systemd unit template: {', '.join(leftover)}", file=sys.stderr)
    sys.exit(1)

output_path.parent.mkdir(parents=True, exist_ok=True)
output_path.write_text(text, encoding="utf-8")
PY
}

validate_candidate_release_dir() {
  local current_link="$1"
  local releases_dir="$2"
  local test_mode="$3"
  python3 - "${current_link}" "${releases_dir}" "${test_mode}" <<'PY'
import os
import pathlib
import re
import stat
import sys

current_link = pathlib.Path(sys.argv[1])
releases_dir = pathlib.Path(sys.argv[2])
test_mode = sys.argv[3] == "1"

if not current_link.is_symlink():
    print(f"{current_link} is not a symbolic link", file=sys.stderr)
    sys.exit(1)

if not os.path.lexists(releases_dir) or releases_dir.is_symlink() or not releases_dir.is_dir():
    print(f"releases directory {releases_dir} is missing or is a symbolic link", file=sys.stderr)
    sys.exit(1)

if not os.path.exists(current_link):
    raw_target = os.readlink(current_link)
    print(f"{current_link} is a dangling symlink (-> {raw_target!r})", file=sys.stderr)
    sys.exit(1)

real_releases_dir = os.path.realpath(releases_dir)
candidate_prev = os.path.realpath(current_link)

if not os.path.isdir(candidate_prev):
    print(f"{current_link} target {candidate_prev!r} is not a directory", file=sys.stderr)
    sys.exit(1)

if candidate_prev == real_releases_dir or os.path.dirname(candidate_prev) != real_releases_dir:
    print(
        f"{current_link} resolves to {candidate_prev!r}, which is not a direct subdirectory of {real_releases_dir!r}",
        file=sys.stderr,
    )
    sys.exit(1)

cand_stat = os.lstat(candidate_prev)
if (cand_stat.st_mode & stat.S_IWOTH) != 0:
    print(
        f"release directory {candidate_prev} is world-writable (mode {oct(stat.S_IMODE(cand_stat.st_mode))})",
        file=sys.stderr,
    )
    sys.exit(1)
if not test_mode and cand_stat.st_uid != 0:
    print(
        f"release directory {candidate_prev} is owned by uid {cand_stat.st_uid} (expected root uid 0)",
        file=sys.stderr,
    )
    sys.exit(1)

cand_path = pathlib.Path(candidate_prev)
prefix = candidate_prev.rstrip("/") + "/"

for rel_dir in ("app", ".venv", ".venv/bin"):
    dpath = cand_path / rel_dir
    if not os.path.lexists(dpath) or dpath.is_symlink() or not dpath.is_dir():
        print(
            f"release {candidate_prev} is missing required directory {rel_dir} (or it is a symlink)",
            file=sys.stderr,
        )
        sys.exit(1)
    if not os.path.realpath(dpath).startswith(prefix):
        print(f"directory {dpath} escapes {candidate_prev}", file=sys.stderr)
        sys.exit(1)
    if (os.lstat(dpath).st_mode & stat.S_IWOTH) != 0:
        print(f"directory {dpath} is world-writable", file=sys.stderr)
        sys.exit(1)

for rel_file in ("pyproject.toml", "uv.lock", "app/main.py"):
    fpath = cand_path / rel_file
    if not os.path.lexists(fpath) or fpath.is_symlink() or not fpath.is_file():
        print(
            f"release {candidate_prev} is missing required regular file {rel_file} (or it is a symlink)",
            file=sys.stderr,
        )
        sys.exit(1)
    if not os.path.realpath(fpath).startswith(prefix):
        print(f"file {fpath} escapes {candidate_prev}", file=sys.stderr)
        sys.exit(1)
    if (os.lstat(fpath).st_mode & stat.S_IWOTH) != 0:
        print(f"file {fpath} is world-writable", file=sys.stderr)
        sys.exit(1)

uvicorn_bin = cand_path / ".venv" / "bin" / "uvicorn"
python_bin = cand_path / ".venv" / "bin" / "python"
if os.path.lexists(uvicorn_bin):
    if uvicorn_bin.is_symlink() or not uvicorn_bin.is_file() or not os.access(uvicorn_bin, os.X_OK):
        print(f"invalid or symlinked virtualenv executable: {uvicorn_bin}", file=sys.stderr)
        sys.exit(1)
    if not os.path.realpath(uvicorn_bin).startswith(prefix):
        print(f"virtualenv executable {uvicorn_bin} escapes {candidate_prev}", file=sys.stderr)
        sys.exit(1)
    if (os.lstat(uvicorn_bin).st_mode & stat.S_IWOTH) != 0:
        print(f"virtualenv executable {uvicorn_bin} is world-writable", file=sys.stderr)
        sys.exit(1)
elif os.path.lexists(python_bin):
    if not python_bin.is_file() or not os.access(python_bin, os.X_OK):
        print(f"invalid virtualenv executable: {python_bin}", file=sys.stderr)
        sys.exit(1)
    if not os.path.realpath(python_bin).startswith(prefix):
        print(f"virtualenv executable {python_bin} escapes {candidate_prev}", file=sys.stderr)
        sys.exit(1)
    if (os.lstat(python_bin).st_mode & stat.S_IWOTH) != 0:
        print(f"virtualenv executable {python_bin} is world-writable", file=sys.stderr)
        sys.exit(1)
else:
    print(
        f"release {candidate_prev} is missing virtualenv executable (.venv/bin/uvicorn or .venv/bin/python)",
        file=sys.stderr,
    )
    sys.exit(1)

pyproject_path = cand_path / "pyproject.toml"
try:
    import tomllib
    pdata = tomllib.loads(pyproject_path.read_text(encoding="utf-8"))
    cand_version = str(pdata["project"]["version"]).strip()
except Exception:
    text = pyproject_path.read_text(encoding="utf-8")
    m = re.search(r'(?m)^version\s*=\s*"([^"]+)"', text)
    if not m:
        print(f"unable to parse project.version from {pyproject_path}", file=sys.stderr)
        sys.exit(1)
    cand_version = m.group(1).strip()

if not cand_version or not re.fullmatch(r"^[0-9A-Za-z._+-]+$", cand_version):
    print(f"invalid project.version {cand_version!r} in {pyproject_path}", file=sys.stderr)
    sys.exit(1)

print(candidate_prev)
print(cand_version)
PY
}

is_verified_marker_valid() {
  local marker="$1"
  local expected_version="$2"
  local expected_root="$3"
  local expected_service="$4"
  local test_mode="$5"
  python3 - "${marker}" "${expected_version}" "${expected_root}" "${expected_service}" "${test_mode}" <<'PY'
import os
import pathlib
import stat
import sys

marker = pathlib.Path(sys.argv[1])
expected_version = sys.argv[2]
expected_root = sys.argv[3].rstrip("/")
expected_service = sys.argv[4]
test_mode = sys.argv[5] == "1"

if not os.path.lexists(marker) or marker.is_symlink() or not marker.is_file():
    print(f"marker {marker} is not a regular file", file=sys.stderr)
    sys.exit(1)

mstat = os.lstat(marker)
if (mstat.st_mode & stat.S_IWOTH) != 0:
    print(f"marker {marker} is world-writable", file=sys.stderr)
    sys.exit(1)
if not test_mode and mstat.st_uid != 0:
    print(f"marker {marker} is owned by uid {mstat.st_uid} (expected root uid 0)", file=sys.stderr)
    sys.exit(1)

fields: dict[str, str] = {}
for raw_line in marker.read_text(encoding="utf-8").splitlines():
    line = raw_line.strip()
    if not line or line.startswith("#"):
        continue
    if "=" not in line:
        print(f"malformed line in {marker}: {raw_line!r}", file=sys.stderr)
        sys.exit(1)
    k, v = line.split("=", 1)
    fields[k.strip()] = v.strip()

marker_version = fields.get("version", "")
if not marker_version or marker_version != expected_version:
    print(
        f"marker version {marker_version!r} does not match release version {expected_version!r}",
        file=sys.stderr,
    )
    sys.exit(1)

if "service_name" in fields and fields["service_name"] != expected_service:
    print(
        f"marker service_name {fields['service_name']!r} does not match {expected_service!r}",
        file=sys.stderr,
    )
    sys.exit(1)

if "install_root" in fields:
    marker_root = fields["install_root"].rstrip("/")
    real_expected = os.path.realpath(expected_root)
    real_marker = os.path.realpath(marker_root) if os.path.exists(marker_root) else ""
    if not marker_root or (marker_root != expected_root and real_marker != real_expected):
        print(
            f"marker install_root {fields['install_root']!r} does not match {expected_root!r}",
            file=sys.stderr,
        )
        sys.exit(1)
PY
}

validate_legacy_systemd_unit() {
  local service_path="$1"
  local install_root="$2"
  python3 - "${service_path}" "${install_root}" <<'PY'
import os
import pathlib
import shlex
import sys

service_path = pathlib.Path(sys.argv[1])
install_root = sys.argv[2].rstrip("/")

if not os.path.lexists(service_path) or service_path.is_symlink() or not service_path.is_file():
    print(f"systemd unit {service_path} is missing or not a regular file", file=sys.stderr)
    sys.exit(1)

acceptable_roots = {install_root, os.path.realpath(install_root).rstrip("/")}
expected_workdirs = {f"{r}/current" for r in acceptable_roots}
expected_envfiles = {f"{r}/shared/.env" for r in acceptable_roots}
expected_exec_prefixes = tuple(f"{r}/current/.venv/" for r in acceptable_roots)

workdirs: list[str] = []
envfiles: list[str] = []
execstarts: list[str] = []

in_service = False
for raw_line in service_path.read_text(encoding="utf-8").splitlines():
    line = raw_line.strip()
    if not line or line.startswith("#") or line.startswith(";"):
        continue
    if line.startswith("[") and line.endswith("]"):
        in_service = line.lower() == "[service]"
        continue
    if not in_service or "=" not in line:
        continue
    key, val = line.split("=", 1)
    key = key.strip()
    val = val.strip()
    if key == "WorkingDirectory":
        workdirs.append(val.strip("\"'").rstrip("/"))
    elif key == "EnvironmentFile":
        if val.startswith("-"):
            val = val[1:].strip()
        envfiles.append(val.strip("\"'"))
    elif key == "ExecStart":
        if val:
            execstarts.append(val)

if not workdirs or any(w not in expected_workdirs for w in workdirs):
    print(
        f"systemd unit {service_path} WorkingDirectory {workdirs!r} does not point to {install_root}/current",
        file=sys.stderr,
    )
    sys.exit(1)

if not envfiles or any(e not in expected_envfiles for e in envfiles):
    print(
        f"systemd unit {service_path} EnvironmentFile {envfiles!r} does not point to {install_root}/shared/.env",
        file=sys.stderr,
    )
    sys.exit(1)

if not execstarts:
    print(f"systemd unit {service_path} is missing ExecStart", file=sys.stderr)
    sys.exit(1)

for raw_exec in execstarts:
    cleaned = raw_exec.lstrip("@-+!:")
    try:
        tokens = shlex.split(cleaned)
    except ValueError:
        tokens = cleaned.split()
    exe = tokens[0] if tokens else ""
    if not exe.startswith(expected_exec_prefixes):
        print(
            f"systemd unit {service_path} ExecStart executable {exe!r} does not point under {install_root}/current/.venv/",
            file=sys.stderr,
        )
        sys.exit(1)
PY
}

write_verified_markers() {
  local release_dir="$1"
  local version="$2"
  local marker="${release_dir}/${VERIFIED_MARKER_NAME}"
  local verified_at=""
  verified_at="$(date -u '+%Y-%m-%dT%H:%M:%SZ')"

  cat >"${marker}" <<EOF
version=${version}
verified_at=${verified_at}
service_name=${SERVICE_NAME}
install_root=${INSTALL_ROOT}
EOF
  chown root:root "${marker}"
  chmod 0644 "${marker}"

  mkdir -p "${STATE_DIR}"
  chown root:root "${STATE_DIR}"
  chmod 0755 "${STATE_DIR}"

  local tmp_state="${STATE_DIR}/.verified-version.tmp.$$"
  cat >"${tmp_state}" <<EOF
version=${version}
target=${release_dir}
verified_at=${verified_at}
service_name=${SERVICE_NAME}
install_root=${INSTALL_ROOT}
EOF
  chown root:root "${tmp_state}"
  chmod 0644 "${tmp_state}"
  mv -f "${tmp_state}" "${VERIFIED_STATE_FILE}"
}

lock_down_release_permissions() {
  local target_dir="$1"
  chown -R "root:${RUN_GROUP}" "${target_dir}"
  find "${target_dir}" -type d -exec chmod 0755 {} +
  find "${target_dir}" -type f -perm -0100 -exec chmod 0755 {} +
  find "${target_dir}" -type f ! -perm -0100 -exec chmod 0644 {} +
  if [ -d "${target_dir}/.venv/bin" ]; then
    find "${target_dir}/.venv/bin" -type f -exec chmod 0755 {} +
  fi
  if [ -d "${target_dir}/scripts" ]; then
    find "${target_dir}/scripts" -type f -name "*.sh" -exec chmod 0755 {} +
  fi
}

probe_service_once() {
  local base_url="$1"
  local expected_version="${2:-}"
  local check_version="${3:-true}"

  if command -v curl >/dev/null 2>&1; then
    local health_json=""
    if ! health_json="$(curl -fsS --max-time 3 "${base_url}/health" 2>/dev/null)"; then
      echo "HTTP request to ${base_url}/health failed" >&2
      return 1
    fi
    if ! python3 - "${health_json}" <<'PY'; then
import json, sys
try:
    payload = json.loads(sys.argv[1])
except Exception as exc:
    print(f"/health response is not valid JSON: {exc}", file=sys.stderr)
    sys.exit(1)
if not isinstance(payload, dict):
    print("/health JSON root is not an object", file=sys.stderr)
    sys.exit(1)
code = payload.get("code")
if type(code) is not int or code != 0:
    print(f"/health business code is {code!r} (expected 0)", file=sys.stderr)
    sys.exit(1)
data = payload.get("data")
if not isinstance(data, dict) or data.get("status") != "healthy":
    status_val = data.get("status") if isinstance(data, dict) else None
    print(f"/health data.status is {status_val!r} (expected 'healthy')", file=sys.stderr)
    sys.exit(1)
if "model_loaded" in data and data.get("model_loaded") is not True:
    print(f"/health data.model_loaded is {data.get('model_loaded')!r} (expected True)", file=sys.stderr)
    sys.exit(1)
PY
      return 1
    fi

    if [ "${check_version}" != "true" ]; then
      return 0
    fi

    local version_json=""
    if ! version_json="$(curl -fsS --max-time 3 "${base_url}/version" 2>/dev/null)"; then
      echo "HTTP request to ${base_url}/version failed" >&2
      return 1
    fi
    if ! python3 - "${version_json}" "${expected_version}" <<'PY'; then
import json, sys
expected = sys.argv[2]
try:
    payload = json.loads(sys.argv[1])
except Exception as exc:
    print(f"/version response is not valid JSON: {exc}", file=sys.stderr)
    sys.exit(1)
if not isinstance(payload, dict):
    print("/version JSON root is not an object", file=sys.stderr)
    sys.exit(1)
code = payload.get("code")
if type(code) is not int or code != 0:
    print(f"/version business code is {code!r} (expected 0)", file=sys.stderr)
    sys.exit(1)
data = payload.get("data")
if not isinstance(data, dict):
    print("/version data field is not an object", file=sys.stderr)
    sys.exit(1)
actual = data.get("version")
if not isinstance(actual, str) or actual != expected:
    print(f"/version reported {actual!r} (expected {expected!r})", file=sys.stderr)
    sys.exit(1)
PY
      return 1
    fi
    return 0
  else
    python3 - "${base_url}" "${expected_version}" "${check_version}" <<'PY'
import json, sys, urllib.request

base_url, expected, check_version = sys.argv[1], sys.argv[2], sys.argv[3]
try:
    with urllib.request.urlopen(f"{base_url}/health", timeout=3) as resp:
        if resp.status != 200:
            print(f"/health returned HTTP {resp.status}", file=sys.stderr)
            sys.exit(1)
        hpayload = json.loads(resp.read().decode("utf-8"))
except Exception as exc:
    print(f"/health request or JSON parse failed: {exc}", file=sys.stderr)
    sys.exit(1)

if not isinstance(hpayload, dict) or type(hpayload.get("code")) is not int or hpayload.get("code") != 0:
    print("/health JSON code != 0", file=sys.stderr)
    sys.exit(1)
hdata = hpayload.get("data")
if not isinstance(hdata, dict) or hdata.get("status") != "healthy":
    print("/health data.status != 'healthy'", file=sys.stderr)
    sys.exit(1)
if "model_loaded" in hdata and hdata.get("model_loaded") is not True:
    print("/health data.model_loaded is not True", file=sys.stderr)
    sys.exit(1)

if check_version != "true":
    sys.exit(0)

try:
    with urllib.request.urlopen(f"{base_url}/version", timeout=3) as resp:
        if resp.status != 200:
            print(f"/version returned HTTP {resp.status}", file=sys.stderr)
            sys.exit(1)
        vpayload = json.loads(resp.read().decode("utf-8"))
except Exception as exc:
    print(f"/version request or JSON parse failed: {exc}", file=sys.stderr)
    sys.exit(1)

if not isinstance(vpayload, dict) or type(vpayload.get("code")) is not int or vpayload.get("code") != 0:
    print("/version JSON code != 0", file=sys.stderr)
    sys.exit(1)
vdata = vpayload.get("data")
actual = vdata.get("version") if isinstance(vdata, dict) else None
if not isinstance(actual, str) or actual != expected:
    print(f"/version reported {actual!r} (expected {expected!r})", file=sys.stderr)
    sys.exit(1)
PY
    return $?
  fi
}

check_health() {
  local base_url="$1"
  local expected_version="${2:-}"
  local check_version="${3:-true}"
  local attempt=1

  while [ "${attempt}" -le "${HEALTH_RETRIES}" ]; do
    if probe_service_once "${base_url}" "${expected_version}" "${check_version}" >/dev/null 2>&1; then
      return 0
    fi

    if [ "${HEALTH_INTERVAL_SEC}" != "0" ]; then
      sleep "${HEALTH_INTERVAL_SEC}"
    fi
    attempt=$((attempt + 1))
  done
  return 1
}

probe_legacy_runtime() {
  local base_url="$1"
  local expected_version="$2"
  local diag=""
  if diag="$(probe_service_once "${base_url}" "${expected_version}" "true" 2>&1)"; then
    return 0
  fi
  if [ "${HEALTH_INTERVAL_SEC}" != "0" ]; then
    sleep 1
  fi
  if diag="$(probe_service_once "${base_url}" "${expected_version}" "true" 2>&1)"; then
    return 0
  fi
  printf '%s' "${diag}" >&2
  return 1
}

switch_current() {
  local target="$1"
  local tmp_link="${INSTALL_ROOT}/.current.tmp.$$"
  ln -sfn "${target}" "${tmp_link}"
  if mv --version >/dev/null 2>&1 && mv --version 2>&1 | grep -qi "GNU"; then
    mv -Tf "${tmp_link}" "${CURRENT_LINK}"
  else
    # Fallback for BSD mv (e.g. macOS isolated test environment)
    ln -sfn "${target}" "${CURRENT_LINK}"
    rm -f "${tmp_link}"
  fi
}

cleanup_old_releases() {
  local keep_current="$1"
  local keep_previous="$2"
  local entry=""

  for entry in "${RELEASES_DIR}"/*; do
    [ -e "${entry}" ] || [ -L "${entry}" ] || continue
    if [ -L "${entry}" ]; then
      log "Removing unexpected symlink in releases directory: ${entry}"
      rm -f "${entry}"
      continue
    fi
    [ -d "${entry}" ] || continue
    local resolved=""
    resolved="$(resolve_realpath "${entry}")"
    if [ "${resolved}" = "${keep_current}" ]; then
      continue
    fi
    if [ -n "${keep_previous}" ] && [ "${resolved}" = "${keep_previous}" ]; then
      continue
    fi
    log "Removing old release directory: ${entry}"
    rm -rf "${entry}"
  done
}

rollback() {
  local has_verified_prev="$1"
  local prev_target="$2"
  local prev_version="$3"
  local prev_service_backup="$4"
  local probe_url="$5"
  local prev_was_enabled="${6:-0}"

  echo "[deploy] ERROR: Deployment failed, starting recovery..." >&2

  if [ "${has_verified_prev}" = "1" ] && [ -n "${prev_target}" ] && [ -d "${prev_target}" ]; then
    local rollback_ok=1
    local rollback_errors=""

    log "Rolling back ${CURRENT_LINK} -> ${prev_target} (expected version: ${prev_version})"
    if ! switch_current "${prev_target}"; then
      rollback_ok=0
      rollback_errors="${rollback_errors} failed_to_restore_current_symlink;"
    fi

    if [ -n "${prev_service_backup}" ] && [ -f "${prev_service_backup}" ]; then
      if ! cp "${prev_service_backup}" "${SERVICE_PATH}" || ! chmod 0644 "${SERVICE_PATH}" || ! chown root:root "${SERVICE_PATH}"; then
        rollback_ok=0
        rollback_errors="${rollback_errors} failed_to_restore_systemd_unit;"
      fi
    fi

    if ! systemctl daemon-reload; then
      rollback_ok=0
      rollback_errors="${rollback_errors} daemon_reload_failed;"
    fi

    if [ "${prev_was_enabled}" = "1" ]; then
      if ! systemctl enable "${SERVICE_NAME}"; then
        rollback_ok=0
        rollback_errors="${rollback_errors} enable_failed;"
      fi
    fi

    if ! systemctl reset-failed "${SERVICE_NAME}"; then
      rollback_ok=0
      rollback_errors="${rollback_errors} reset_failed_error;"
    fi

    if ! systemctl restart "${SERVICE_NAME}"; then
      rollback_ok=0
      rollback_errors="${rollback_errors} restart_failed;"
    fi

    if [ "${rollback_ok}" = "1" ]; then
      if ! check_health "${probe_url}" "${prev_version}" "true"; then
        rollback_ok=0
        rollback_errors="${rollback_errors} health_or_version_check_failed(expected=${prev_version});"
      fi
    fi

    if [ "${rollback_ok}" = "1" ]; then
      die "新版部署失败，已成功回滚至旧版本 ${prev_version} (${prev_target})."
    else
      echo "[deploy] ERROR: 新版部署失败，且回滚至旧版本 ${prev_version} 失败！诊断信息:${rollback_errors}" >&2
      journalctl -u "${SERVICE_NAME}" -n 50 --no-pager >&2 || true
      die "新版部署失败，且回滚至旧版本 ${prev_version} 失败！请立即人工介入检查 (${SERVICE_NAME})."
    fi
  else
    echo "[deploy] ERROR: 首次部署失败（无已验证的旧版本可回滚）。正在清理错误 current 链接并停用服务..." >&2
    systemctl stop "${SERVICE_NAME}" || true
    systemctl disable "${SERVICE_NAME}" || true
    if [ -L "${CURRENT_LINK}" ]; then
      rm -f "${CURRENT_LINK}"
      log "Removed invalid current symlink: ${CURRENT_LINK}"
    fi
    echo "[deploy] Diagnostics: run 'journalctl -u ${SERVICE_NAME} -n 50 --no-pager' to inspect failure logs." >&2
    journalctl -u "${SERVICE_NAME}" -n 50 --no-pager >&2 || true
    die "首次部署失败：已停止并 disable 服务 ${SERVICE_NAME}，已移除错误的 ${CURRENT_LINK}，已保留 ${ENV_FILE} 与诊断日志。"
  fi
}

# 1. Environment & prerequisite checks
[ "$(id -u)" -eq 0 ] || die "deploy.sh must be run as root (use sudo)."
[ "$(uname -s)" = "Linux" ] || die "deploy.sh only supports Linux targets."

ARCH="$(uname -m)"
case "${ARCH}" in
  x86_64)
    log "Detected supported architecture: ${ARCH}"
    ;;
  aarch64|arm64)
    log "Warning: detected ${ARCH}; primary target architecture is x86_64."
    ;;
  *)
    log "Warning: unverified architecture: ${ARCH}"
    ;;
esac

DISK_CHECK_DIR="${INSTALL_ROOT}"
while [ ! -d "${DISK_CHECK_DIR}" ]; do
  DISK_CHECK_DIR="$(dirname "${DISK_CHECK_DIR}")"
done
AVAIL_MB="$(df -Pm "${DISK_CHECK_DIR}" | awk 'NR==2 {print $4}')"
if [ "${AVAIL_MB}" -lt "${MIN_DISK_MB}" ]; then
  log "Warning: available disk under ${DISK_CHECK_DIR} is ${AVAIL_MB} MiB (recommended >= ${MIN_DISK_MB} MiB)."
else
  log "Disk space check OK: ${AVAIL_MB} MiB available."
fi

# Check system libraries required by opencv-python (non-fatal warnings with install hints)
if command -v ldconfig >/dev/null 2>&1; then
  MISSING_LIBS=""
  ldconfig -p | grep -q "libGL.so.1" || MISSING_LIBS="${MISSING_LIBS} libGL.so.1"
  ldconfig -p | grep -q "libglib-2.0.so.0" || MISSING_LIBS="${MISSING_LIBS} libglib-2.0.so.0"
  if [ -n "${MISSING_LIBS}" ]; then
    log "Warning: missing shared libraries:${MISSING_LIBS}"
    log "Hint (Ubuntu/Debian): sudo apt-get update && sudo apt-get install -y libgl1 libglib2.0-0t64 || sudo apt-get install -y libgl1 libglib2.0-0"
  else
    log "System shared library check OK (libGL, libglib-2.0)."
  fi
fi

# 2. Validate source directory and read version
[ -d "${SOURCE_DIR}" ] || die "Source directory not found: ${SOURCE_DIR}"
[ -f "${SOURCE_DIR}/pyproject.toml" ] || die "Missing pyproject.toml in ${SOURCE_DIR}"
[ -f "${SOURCE_DIR}/uv.lock" ] || die "Missing uv.lock in ${SOURCE_DIR}"
[ -f "${SOURCE_DIR}/app/main.py" ] || die "Missing app/main.py in ${SOURCE_DIR}"
[ -f "${SOURCE_DIR}/scripts/captcha.service" ] || die "Missing scripts/captcha.service in ${SOURCE_DIR}"

command -v python3 >/dev/null 2>&1 || die "python3 is required on target host."

VERSION="$(python3 - "${SOURCE_DIR}/pyproject.toml" <<'PY'
import pathlib, re, sys
path = pathlib.Path(sys.argv[1])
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
    print(f"Error: invalid version: {version!r}", file=sys.stderr)
    sys.exit(1)
print(version)
PY
)"
log "Target release version: ${VERSION}"

# 3. Classify existing installation state BEFORE modifying any existing service, config, user, or directory
PREV_TARGET=""
PREV_VERSION=""
HAS_VERIFIED_PREV=0
NEEDS_LEGACY_MIGRATION=0
DEPLOY_TYPE="first_install"
PREV_WAS_ENABLED=0

if [ -L "${VERIFIED_STATE_FILE}" ]; then
  die "Corrupted deployment state: ${VERIFIED_STATE_FILE} is a symbolic link. Aborting without modifying existing service."
fi
if [ -L "${ENV_FILE}" ]; then
  die "Invalid shared configuration: ${ENV_FILE} is a symbolic link. Aborting without modifying existing service."
fi
if [ -e "${CURRENT_LINK}" ] && [ ! -L "${CURRENT_LINK}" ]; then
  die "Abnormal historical installation: ${CURRENT_LINK} exists and is not a symbolic link. Aborting without modifying existing service."
fi

if [ ! -L "${CURRENT_LINK}" ]; then
  if [ -e "${VERIFIED_STATE_FILE}" ]; then
    die "Corrupted deployment state: ${VERIFIED_STATE_FILE} exists while ${CURRENT_LINK} symlink is missing. Aborting without modifying existing service."
  fi
  log "No previous active release detected (deploy_type=first_install)."
else
  CANDIDATE_INFO=""
  if ! CANDIDATE_INFO="$(validate_candidate_release_dir "${CURRENT_LINK}" "${RELEASES_DIR}" "${DEPLOY_TEST_MODE}" 2>&1)"; then
    die "Unsafe or corrupted existing installation at ${CURRENT_LINK}: ${CANDIDATE_INFO}. Aborting without modifying existing service."
  fi
  CANDIDATE_PREV="$(printf '%s\n' "${CANDIDATE_INFO}" | sed -n '1p')"
  CANDIDATE_VERSION="$(printf '%s\n' "${CANDIDATE_INFO}" | sed -n '2p')"
  CANDIDATE_MARKER="${CANDIDATE_PREV}/${VERIFIED_MARKER_NAME}"

  if [ -e "${CANDIDATE_MARKER}" ] || [ -L "${CANDIDATE_MARKER}" ]; then
    MARKER_ERR=""
    if ! MARKER_ERR="$(is_verified_marker_valid "${CANDIDATE_MARKER}" "${CANDIDATE_VERSION}" "${INSTALL_ROOT}" "${SERVICE_NAME}" "${DEPLOY_TEST_MODE}" 2>&1)"; then
      die "Invalid verification marker on active release ${CANDIDATE_PREV}: ${MARKER_ERR}. Aborting without modifying existing service."
    fi
    HAS_VERIFIED_PREV=1
    PREV_TARGET="${CANDIDATE_PREV}"
    PREV_VERSION="${CANDIDATE_VERSION}"
    if [ "${PREV_VERSION}" = "${VERSION}" ]; then
      DEPLOY_TYPE="redeploy"
    else
      DEPLOY_TYPE="upgrade"
    fi
    log "Verified previous active release: ${PREV_TARGET} (version=${PREV_VERSION}, deploy_type=${DEPLOY_TYPE})"
  else
    log "Existing release ${CANDIDATE_PREV} (version=${CANDIDATE_VERSION}) lacks ${VERIFIED_MARKER_NAME}; running legacy runtime verification..."
    UNIT_ERR=""
    if ! UNIT_ERR="$(validate_legacy_systemd_unit "${SERVICE_PATH}" "${INSTALL_ROOT}" 2>&1)"; then
      die "Unmarked legacy deployment at ${CANDIDATE_PREV} cannot be verified (${UNIT_ERR}). Aborting without modifying existing service."
    fi
    if ! systemctl is-active --quiet "${SERVICE_NAME}" >/dev/null 2>&1; then
      die "Unmarked legacy deployment at ${CANDIDATE_PREV} cannot be verified (service '${SERVICE_NAME}' is not active). Aborting without modifying existing service."
    fi
    LEGACY_PROBE_URL="$(compute_probe_url)"
    LEGACY_PROBE_ERR=""
    if ! LEGACY_PROBE_ERR="$(probe_legacy_runtime "${LEGACY_PROBE_URL}" "${CANDIDATE_VERSION}" 2>&1)"; then
      die "Unmarked legacy deployment at ${CANDIDATE_PREV} failed runtime check at ${LEGACY_PROBE_URL} (${LEGACY_PROBE_ERR}). Aborting without modifying existing service."
    fi

    HAS_VERIFIED_PREV=1
    NEEDS_LEGACY_MIGRATION=1
    PREV_TARGET="${CANDIDATE_PREV}"
    PREV_VERSION="${CANDIDATE_VERSION}"
    if [ "${PREV_VERSION}" = "${VERSION}" ]; then
      DEPLOY_TYPE="redeploy"
    else
      DEPLOY_TYPE="upgrade"
    fi
    log "Legacy runtime verification passed for ${PREV_TARGET} (version=${PREV_VERSION}, deploy_type=${DEPLOY_TYPE})."
  fi

  if [ -f "${SERVICE_PATH}" ] && systemctl is-enabled --quiet "${SERVICE_NAME}" >/dev/null 2>&1; then
    PREV_WAS_ENABLED=1
  fi
fi

# 4. Ensure non-login, non-sudo runtime user exists
if ! getent group "${RUN_GROUP}" >/dev/null 2>&1; then
  log "Creating group ${RUN_GROUP}"
  groupadd --system "${RUN_GROUP}"
fi
if ! id -u "${RUN_USER}" >/dev/null 2>&1; then
  log "Creating system user ${RUN_USER} (nologin, no sudo)"
  NOLOGIN_BIN="/usr/sbin/nologin"
  [ -x "${NOLOGIN_BIN}" ] || NOLOGIN_BIN="/sbin/nologin"
  [ -x "${NOLOGIN_BIN}" ] || NOLOGIN_BIN="/bin/false"
  useradd --system --gid "${RUN_GROUP}" --home-dir "${INSTALL_ROOT}" --shell "${NOLOGIN_BIN}" --no-create-home "${RUN_USER}"
fi

# 5. Check uv and Python 3.12 availability (run by root during deployment only)
UV_BIN="$(command -v uv || true)"
if [ -z "${UV_BIN}" ] && [ -x /usr/local/bin/uv ]; then
  UV_BIN="/usr/local/bin/uv"
fi
if [ -z "${UV_BIN}" ] && [ -x /root/.local/bin/uv ]; then
  UV_BIN="/root/.local/bin/uv"
fi
if [ -z "${UV_BIN}" ]; then
  log "uv not found. Installing uv to /usr/local/bin..."
  if command -v curl >/dev/null 2>&1; then
    env UV_INSTALL_DIR=/usr/local/bin sh -c 'curl -LsSf https://astral.sh/uv/install.sh | sh'
    UV_BIN="/usr/local/bin/uv"
  else
    die "uv is not installed and curl is unavailable. Install uv manually and re-run."
  fi
fi
log "Using uv: ${UV_BIN} ($("${UV_BIN}" --version))"

if command -v python3.12 >/dev/null 2>&1; then
  log "System Python 3.12 found: $(python3.12 --version)"
else
  log "Python 3.12 not found in PATH; uv will manage/fetch Python 3.12 during sync (requires network)."
fi

# 6. Prepare trusted root-owned admin/state dirs, migrate verified legacy state if needed, and init shared config once
mkdir -p "${RELEASES_DIR}" "${SHARED_DIR}" "${ADMIN_DIR}" "${ADMIN_BACKUPS_DIR}" "${STATE_DIR}"
chown "root:${RUN_GROUP}" "${INSTALL_ROOT}" "${RELEASES_DIR}" "${SHARED_DIR}"
chown root:root "${ADMIN_DIR}" "${ADMIN_BACKUPS_DIR}" "${STATE_DIR}"
chmod 0755 "${INSTALL_ROOT}" "${RELEASES_DIR}" "${ADMIN_DIR}" "${STATE_DIR}"
chmod 0700 "${ADMIN_BACKUPS_DIR}"
chmod 0750 "${SHARED_DIR}"

if [ "${NEEDS_LEGACY_MIGRATION}" = "1" ]; then
  lock_down_release_permissions "${PREV_TARGET}"
  write_verified_markers "${PREV_TARGET}" "${PREV_VERSION}"
  log "Migrated verified state markers and permissions for legacy release: ${PREV_TARGET} (version=${PREV_VERSION})"
fi

if [ ! -f "${ENV_FILE}" ]; then
  if [ -f "${SOURCE_DIR}/.env.example" ]; then
    cp "${SOURCE_DIR}/.env.example" "${ENV_FILE}"
  else
    cat >"${ENV_FILE}" <<'EOF'
APP_HOST=127.0.0.1
APP_PORT=8000
LOG_LEVEL=INFO
MAX_IMAGE_SIZE=4194304
MAX_IMAGE_PIXELS=4000000
REQUEST_TIMEOUT=3
MAX_PENDING_REQUESTS=10
ENABLE_WEB_UI=true
ENABLE_DOCS=true
EOF
  fi
  chown "root:${RUN_GROUP}" "${ENV_FILE}"
  chmod 0640 "${ENV_FILE}"
  log "Initialized shared config: ${ENV_FILE}"
else
  chown "root:${RUN_GROUP}" "${ENV_FILE}"
  chmod 0640 "${ENV_FILE}"
  log "Preserving existing shared config: ${ENV_FILE}"
fi

# 7. Prepare new release in an isolated directory owned by root (read-only for runtime user)
TARGET_RELEASE_DIR="${RELEASES_DIR}/${VERSION}"
STAGE_RELEASE_DIR="${RELEASES_DIR}/.${VERSION}.staging.$$"
OLD_SAME_VERSION_BACKUP=""

cleanup_stage() {
  if [ -d "${STAGE_RELEASE_DIR}" ]; then
    rm -rf "${STAGE_RELEASE_DIR}"
  fi
}
trap cleanup_stage EXIT

if [ -d "${TARGET_RELEASE_DIR}" ] && [ "${HAS_VERIFIED_PREV}" = "1" ] && [ "$(resolve_realpath "${TARGET_RELEASE_DIR}")" = "${PREV_TARGET}" ]; then
  # Redeploying the currently active verified version: build in a fresh timestamped dir so rollback still works.
  STAMP="$(date -u '+%Y%m%d%H%M%S')"
  TARGET_RELEASE_DIR="${RELEASES_DIR}/${VERSION}-${STAMP}"
  STAMP_SEQ=1
  while [ -e "${TARGET_RELEASE_DIR}" ] || [ -L "${TARGET_RELEASE_DIR}" ]; do
    TARGET_RELEASE_DIR="${RELEASES_DIR}/${VERSION}-${STAMP}-${STAMP_SEQ}"
    STAMP_SEQ=$((STAMP_SEQ + 1))
  done
  log "Active release already uses ${VERSION}; deploying new copy to ${TARGET_RELEASE_DIR}"
elif [ -d "${TARGET_RELEASE_DIR}" ]; then
  OLD_SAME_VERSION_BACKUP="${RELEASES_DIR}/.${VERSION}.old.$$"
  mv "${TARGET_RELEASE_DIR}" "${OLD_SAME_VERSION_BACKUP}"
fi

mkdir -p "${STAGE_RELEASE_DIR}"
cp -R "${SOURCE_DIR}/." "${STAGE_RELEASE_DIR}/"
# Ensure any stale verification marker from source is removed before verification passes
rm -f "${STAGE_RELEASE_DIR}/${VERIFIED_MARKER_NAME}"
chown -R "root:${RUN_GROUP}" "${STAGE_RELEASE_DIR}"

mv "${STAGE_RELEASE_DIR}" "${TARGET_RELEASE_DIR}"
log "Syncing dependencies in ${TARGET_RELEASE_DIR} as root (uv sync --frozen --no-dev)"
if ! (cd "${TARGET_RELEASE_DIR}" && UV_PYTHON_INSTALL_DIR="${TARGET_RELEASE_DIR}/.uv-python" UV_CACHE_DIR="${TARGET_RELEASE_DIR}/.uv-cache" "${UV_BIN}" sync --frozen --no-dev); then
  rm -rf "${TARGET_RELEASE_DIR}"
  if [ -n "${OLD_SAME_VERSION_BACKUP}" ] && [ -d "${OLD_SAME_VERSION_BACKUP}" ]; then
    mv "${OLD_SAME_VERSION_BACKUP}" "${RELEASES_DIR}/${VERSION}"
  fi
  die "Dependency sync failed in new release directory; existing service left untouched."
fi

# Clean temporary uv cache after sync and lock down permissions (read-only for runtime user)
rm -rf "${TARGET_RELEASE_DIR}/.uv-cache"
lock_down_release_permissions "${TARGET_RELEASE_DIR}"

if [ -n "${OLD_SAME_VERSION_BACKUP}" ] && [ -d "${OLD_SAME_VERSION_BACKUP}" ]; then
  rm -rf "${OLD_SAME_VERSION_BACKUP}"
fi

# Store trusted root-owned deploy script & rendered systemd unit under ${ADMIN_DIR}
TRUSTED_DEPLOY_SCRIPT="${ADMIN_DIR}/deploy.sh"
if [ -f "${SOURCE_DIR}/scripts/deploy.sh" ]; then
  cp "${SOURCE_DIR}/scripts/deploy.sh" "${TRUSTED_DEPLOY_SCRIPT}"
elif [ -f "${BASH_SOURCE[0]}" ]; then
  cp "${BASH_SOURCE[0]}" "${TRUSTED_DEPLOY_SCRIPT}"
fi
chown root:root "${TRUSTED_DEPLOY_SCRIPT}"
chmod 0755 "${TRUSTED_DEPLOY_SCRIPT}"

TRUSTED_UNIT_FILE="${ADMIN_DIR}/${SERVICE_NAME}.service"
render_systemd_unit "${SOURCE_DIR}/scripts/captcha.service" "${TRUSTED_UNIT_FILE}" "${SERVICE_NAME}" "${RUN_USER}" "${RUN_GROUP}" "${INSTALL_ROOT}"
chown root:root "${TRUSTED_UNIT_FILE}"
chmod 0644 "${TRUSTED_UNIT_FILE}"

# Backup previous systemd unit file inside root-only admin backup directory if present
SERVICE_BACKUP=""
if [ -f "${SERVICE_PATH}" ]; then
  SERVICE_BACKUP="${ADMIN_BACKUPS_DIR}/${SERVICE_NAME}.service.backup.$$"
  cp "${SERVICE_PATH}" "${SERVICE_BACKUP}"
  chown root:root "${SERVICE_BACKUP}"
  chmod 0600 "${SERVICE_BACKUP}"
fi

# 8. Install systemd unit, switch current symlink, restart and verify health + version
PROBE_URL="$(compute_probe_url)"

log "Installing systemd unit from trusted source ${TRUSTED_UNIT_FILE} -> ${SERVICE_PATH}"
mkdir -p "$(dirname "${SERVICE_PATH}")"
cp "${TRUSTED_UNIT_FILE}" "${SERVICE_PATH}"
chown root:root "${SERVICE_PATH}"
chmod 0644 "${SERVICE_PATH}"

log "Switching ${CURRENT_LINK} -> ${TARGET_RELEASE_DIR} (deploy_type=${DEPLOY_TYPE})"
switch_current "${TARGET_RELEASE_DIR}"

if ! systemctl daemon-reload || ! systemctl enable "${SERVICE_NAME}" || ! systemctl restart "${SERVICE_NAME}"; then
  rollback "${HAS_VERIFIED_PREV}" "${PREV_TARGET}" "${PREV_VERSION}" "${SERVICE_BACKUP}" "${PROBE_URL}" "${PREV_WAS_ENABLED}"
fi

log "Probing ${PROBE_URL}/health and ${PROBE_URL}/version (expect ${VERSION})"
if ! check_health "${PROBE_URL}" "${VERSION}" "true"; then
  rollback "${HAS_VERIFIED_PREV}" "${PREV_TARGET}" "${PREV_VERSION}" "${SERVICE_BACKUP}" "${PROBE_URL}" "${PREV_WAS_ENABLED}"
fi

# Mark release as verified ONLY after both /health and /version checks pass
write_verified_markers "${TARGET_RELEASE_DIR}" "${VERSION}"

if [ -n "${SERVICE_BACKUP}" ] && [ -f "${SERVICE_BACKUP}" ]; then
  rm -f "${SERVICE_BACKUP}"
fi

# 9. Keep only current and previous usable release directories
cleanup_old_releases "$(resolve_realpath "${TARGET_RELEASE_DIR}")" "${PREV_TARGET}"

log "Deployment succeeded: deploy_type=${DEPLOY_TYPE}, version=${VERSION}, current=${TARGET_RELEASE_DIR}, probe=${PROBE_URL}"
