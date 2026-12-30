"""Isolated end-to-end tests for scripts/deploy.sh and scripts/captcha.service.

Runs without root or modifying host systemd services by injecting fake CLI
binaries (id, uname, chown, getent, groupadd, useradd, df, ldconfig, uv, curl,
systemctl, journalctl) into PATH and targeting tmp_path directories.
"""

from __future__ import annotations

import os
import re
import stat
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
DEPLOY_SCRIPT = REPO_ROOT / "scripts" / "deploy.sh"
SERVICE_TEMPLATE = REPO_ROOT / "scripts" / "captcha.service"


def _write_executable(path: Path, content: str) -> None:
    path.write_text(content, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def _create_source_release(source_dir: Path, version: str, env_example: str | None = None) -> Path:
    source_dir.mkdir(parents=True, exist_ok=True)
    (source_dir / "app").mkdir(parents=True, exist_ok=True)
    (source_dir / "scripts").mkdir(parents=True, exist_ok=True)
    (source_dir / "pyproject.toml").write_text(
        f'[project]\nname = "captcha"\nversion = "{version}"\n',
        encoding="utf-8",
    )
    (source_dir / "uv.lock").write_text("version = 1\n", encoding="utf-8")
    (source_dir / "app" / "__init__.py").write_text("", encoding="utf-8")
    (source_dir / "app" / "main.py").write_text("app = object()\n", encoding="utf-8")
    (source_dir / "scripts" / "deploy.sh").write_text(
        DEPLOY_SCRIPT.read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    (source_dir / "scripts" / "deploy.sh").chmod(0o755)
    (source_dir / "scripts" / "captcha.service").write_text(
        SERVICE_TEMPLATE.read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    if env_example is not None:
        (source_dir / ".env.example").write_text(env_example, encoding="utf-8")
    return source_dir


def _setup_fake_bin(
    tmp_path: Path,
    *,
    systemctl_script: str | None = None,
    curl_script: str | None = None,
    uv_script: str | None = None,
) -> tuple[Path, Path]:
    fake_bin = tmp_path / "fake_bin"
    fake_bin.mkdir(parents=True, exist_ok=True)
    call_log = tmp_path / "calls.log"
    call_log.touch()

    _write_executable(
        fake_bin / "id",
        """#!/usr/bin/env bash
if [ "${1:-}" = "-u" ] && [ "$#" -eq 1 ]; then
  echo 0
  exit 0
fi
if [ "${1:-}" = "-u" ]; then
  echo 999
  exit 0
fi
exit 0
""",
    )
    _write_executable(
        fake_bin / "uname",
        """#!/usr/bin/env bash
if [ "${1:-}" = "-s" ]; then
  echo Linux
elif [ "${1:-}" = "-m" ]; then
  echo x86_64
else
  echo Linux
fi
""",
    )
    _write_executable(
        fake_bin / "chown",
        f"""#!/usr/bin/env bash
echo "chown $*" >> "{call_log}"
exit 0
""",
    )
    _write_executable(
        fake_bin / "getent",
        """#!/usr/bin/env bash
exit 0
""",
    )
    _write_executable(
        fake_bin / "groupadd",
        f"""#!/usr/bin/env bash
echo "groupadd $*" >> "{call_log}"
exit 0
""",
    )
    _write_executable(
        fake_bin / "useradd",
        f"""#!/usr/bin/env bash
echo "useradd $*" >> "{call_log}"
exit 0
""",
    )
    _write_executable(
        fake_bin / "df",
        """#!/usr/bin/env bash
echo "Filesystem 1048576-blocks Used Available Capacity Mounted on"
echo "/dev/sda1 20000 5000 15000 25% /"
""",
    )
    _write_executable(
        fake_bin / "ldconfig",
        """#!/usr/bin/env bash
echo "libGL.so.1 (libc6,x86-64) => /lib/x86_64-linux-gnu/libGL.so.1"
echo "libglib-2.0.so.0 (libc6,x86-64) => /lib/x86_64-linux-gnu/libglib-2.0.so.0"
""",
    )
    _write_executable(
        fake_bin / "journalctl",
        f"""#!/usr/bin/env bash
echo "journalctl $*" >> "{call_log}"
echo "-- fake journal log --"
exit 0
""",
    )
    _write_executable(
        fake_bin / "uv",
        uv_script
        or f"""#!/usr/bin/env bash
echo "uv $*" >> "{call_log}"
if [ "${{1:-}}" = "--version" ]; then
  echo "uv 0.14.0"
  exit 0
fi
mkdir -p .venv/bin
touch .venv/bin/uvicorn
chmod 755 .venv/bin/uvicorn
exit 0
""",
    )
    _write_executable(
        fake_bin / "systemctl",
        systemctl_script
        or f"""#!/usr/bin/env bash
echo "systemctl $*" >> "{call_log}"
exit 0
""",
    )
    _write_executable(
        fake_bin / "curl",
        curl_script
        or """#!/usr/bin/env bash
url="${*: -1}"
if [[ "$url" == */health ]]; then
  echo '{"code":0,"message":"success","data":{"status":"healthy"}}'
  exit 0
fi
if [[ "$url" == */version ]]; then
  echo '{"code":0,"message":"success","data":{"version":"0.1.0"}}'
  exit 0
fi
exit 1
""",
    )
    return fake_bin, call_log


def _run_deploy(
    fake_bin: Path,
    args: list[str],
    extra_env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env["PATH"] = f"{fake_bin}:{env.get('PATH', '')}"
    env["HEALTH_RETRIES"] = "2"
    env["HEALTH_INTERVAL_SEC"] = "0"
    if extra_env:
        env.update(extra_env)
    return subprocess.run(
        ["bash", str(DEPLOY_SCRIPT), *args],
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )


def _read_calls(call_log: Path) -> list[str]:
    return [line for line in call_log.read_text(encoding="utf-8").splitlines() if line]


def test_systemd_template_contains_expected_placeholders() -> None:
    text = SERVICE_TEMPLATE.read_text(encoding="utf-8")
    for placeholder in ("__SERVICE_NAME__", "__RUN_USER__", "__RUN_GROUP__", "__INSTALL_ROOT__"):
        assert placeholder in text
    assert "/opt/captcha" not in text
    assert "StartLimitIntervalSec=60" in text
    assert "StartLimitBurst=5" in text


def test_deploy_script_has_no_chmod_777() -> None:
    text = DEPLOY_SCRIPT.read_text(encoding="utf-8")
    assert "chmod 777" not in text
    assert "chmod 0777" not in text
    assert "chmod a+w" not in text


def test_default_and_custom_paths_render_systemd_unit_without_leftover_placeholders(
    tmp_path: Path,
) -> None:
    # Default user/group/service-name with isolated install root
    source_dir = _create_source_release(tmp_path / "src-1", "0.1.0")
    install_root = tmp_path / "opt-captcha"
    service_path = tmp_path / "systemd" / "captcha.service"
    fake_bin, _ = _setup_fake_bin(tmp_path)

    res = _run_deploy(
        fake_bin,
        [
            "--source",
            str(source_dir),
            "--install-root",
            str(install_root),
            "--service-path",
            str(service_path),
        ],
    )
    assert res.returncode == 0, res.stderr + res.stdout

    unit_text = service_path.read_text(encoding="utf-8")
    assert not re.findall(r"__[A-Z0-9_]+__", unit_text)
    assert "User=captcha" in unit_text
    assert "Group=captcha" in unit_text
    assert f"WorkingDirectory={install_root}/current" in unit_text
    assert f"EnvironmentFile={install_root}/shared/.env" in unit_text
    assert f"ExecStart={install_root}/current/.venv/bin/uvicorn app.main:app" in unit_text
    assert "SyslogIdentifier=captcha" in unit_text
    assert "StartLimitIntervalSec=60" in unit_text
    assert "StartLimitBurst=5" in unit_text

    # Custom install root, user, group, service name
    custom_root = tmp_path / "srv" / "ocr-custom"
    custom_service = tmp_path / "systemd" / "ocr-custom.service"
    res_custom = _run_deploy(
        fake_bin,
        [
            "--source",
            str(source_dir),
            "--install-root",
            str(custom_root),
            "--user",
            "ocrsvc",
            "--group",
            "ocrgrp",
            "--service-name",
            "ocr-custom",
            "--service-path",
            str(custom_service),
        ],
    )
    assert res_custom.returncode == 0, res_custom.stderr + res_custom.stdout

    custom_text = custom_service.read_text(encoding="utf-8")
    assert not re.findall(r"__[A-Z0-9_]+__", custom_text)
    assert "User=ocrsvc" in custom_text
    assert "Group=ocrgrp" in custom_text
    assert f"WorkingDirectory={custom_root}/current" in custom_text
    assert f"EnvironmentFile={custom_root}/shared/.env" in custom_text
    assert f"ExecStart={custom_root}/current/.venv/bin/uvicorn app.main:app" in custom_text
    assert "SyslogIdentifier=ocr-custom" in custom_text


def test_parameter_validation_rejects_invalid_values(tmp_path: Path) -> None:
    fake_bin, _ = _setup_fake_bin(tmp_path)
    cases = [
        ["--install-root", "relative/path"],
        ["--install-root", "/opt/../etc"],
        ["--install-root", "/"],
        ["--user", "root"],
        ["--user", "bad;user"],
        ["--group", "../grp"],
        ["--service-name", "bad/service"],
        ["--service-name", "svc name"],
        ["--service-path", "relative.service"],
    ]
    for args in cases:
        res = _run_deploy(fake_bin, args)
        assert res.returncode != 0, f"Expected failure for args={args}, got 0"


def test_fix002_rollback_resets_failed_restores_unit_and_verifies_old_version(
    tmp_path: Path,
) -> None:
    src_v1 = _create_source_release(tmp_path / "src-v1", "0.1.0")
    src_v2 = _create_source_release(tmp_path / "src-v2", "0.2.0")
    install_root = tmp_path / "opt-captcha"
    service_path = tmp_path / "systemd" / "captcha.service"
    state_file = tmp_path / "service_state"

    fake_bin, call_log = _setup_fake_bin(tmp_path)

    # First deploy v0.1.0 succeeds
    res1 = _run_deploy(
        fake_bin,
        [
            "--source",
            str(src_v1),
            "--install-root",
            str(install_root),
            "--service-path",
            str(service_path),
        ],
    )
    assert res1.returncode == 0, res1.stderr + res1.stdout
    v1_target = os.path.realpath(install_root / "current")
    old_unit_content = service_path.read_text(encoding="utf-8")

    # Customize old unit slightly to prove rollback restores the exact backed-up unit
    sentinel = "# old-unit-backup-sentinel"
    service_path.write_text(old_unit_content + f"\n{sentinel}\n", encoding="utf-8")

    # Clear call log and simulate v0.2.0 crashing and exhausting StartLimitBurst
    call_log.write_text("", encoding="utf-8")
    _write_executable(
        fake_bin / "systemctl",
        f"""#!/usr/bin/env bash
echo "systemctl $*" >> "{call_log}"
cmd="${{1:-}}"
if [ "$cmd" = "restart" ]; then
  target="$(readlink "{install_root}/current")"
  if [[ "$target" == */0.2.0 ]]; then
    echo "hit_limit" > "{state_file}"
    echo "Job for captcha.service failed because start of the service was attempted too often." >&2
    exit 1
  fi
  # Old version only succeeds if reset-failed was run after hit_limit
  if [ -f "{state_file}" ] && [ "$(cat "{state_file}")" = "hit_limit" ]; then
    echo "start limit still active" >&2
    exit 1
  fi
fi
if [ "$cmd" = "reset-failed" ]; then
  rm -f "{state_file}"
fi
exit 0
""",
    )

    res2 = _run_deploy(
        fake_bin,
        [
            "--source",
            str(src_v2),
            "--install-root",
            str(install_root),
            "--service-path",
            str(service_path),
        ],
    )
    assert res2.returncode != 0
    assert "新版部署失败，已成功回滚至旧版本 0.1.0" in (res2.stderr + res2.stdout)
    assert os.path.realpath(install_root / "current") == v1_target
    assert sentinel in service_path.read_text(encoding="utf-8")

    calls = _read_calls(call_log)
    systemctl_calls = [c for c in calls if c.startswith("systemctl ")]
    reset_idx = systemctl_calls.index("systemctl reset-failed captcha")
    last_restart_idx = max(
        i for i, c in enumerate(systemctl_calls) if c == "systemctl restart captcha"
    )
    assert reset_idx < last_restart_idx
    assert systemctl_calls.count("systemctl daemon-reload") >= 2


def test_fix002_rollback_reports_failure_when_old_version_cannot_recover(tmp_path: Path) -> None:
    src_v1 = _create_source_release(tmp_path / "src-v1", "0.1.0")
    src_v2 = _create_source_release(tmp_path / "src-v2", "0.2.0")
    install_root = tmp_path / "opt-captcha"
    service_path = tmp_path / "systemd" / "captcha.service"

    fake_bin, _ = _setup_fake_bin(tmp_path)
    res1 = _run_deploy(
        fake_bin,
        [
            "--source",
            str(src_v1),
            "--install-root",
            str(install_root),
            "--service-path",
            str(service_path),
        ],
    )
    assert res1.returncode == 0, res1.stderr + res1.stdout

    # Now make curl return wrong version during rollback verification
    _write_executable(
        fake_bin / "curl",
        """#!/usr/bin/env bash
url="${*: -1}"
if [[ "$url" == */health ]]; then
  echo '{"code":0,"message":"success","data":{"status":"healthy"}}'
  exit 0
fi
if [[ "$url" == */version ]]; then
  echo '{"code":0,"message":"success","data":{"version":"9.9.9"}}'
  exit 0
fi
exit 1
""",
    )

    res2 = _run_deploy(
        fake_bin,
        [
            "--source",
            str(src_v2),
            "--install-root",
            str(install_root),
            "--service-path",
            str(service_path),
        ],
    )
    assert res2.returncode != 0
    combined = res2.stderr + res2.stdout
    assert "新版部署失败，且回滚至旧版本 0.1.0 失败！" in combined
    assert "health_or_version_check_failed" in combined


def test_fix003_first_install_failure_removes_current_disables_service_and_never_reuses(
    tmp_path: Path,
) -> None:
    src_v1 = _create_source_release(
        tmp_path / "src-v1",
        "0.1.0",
        env_example="APP_HOST=127.0.0.1\nAPP_PORT=8000\n",
    )
    src_v2 = _create_source_release(tmp_path / "src-v2", "0.2.0")
    install_root = tmp_path / "opt-captcha"
    service_path = tmp_path / "systemd" / "captcha.service"

    fake_bin, call_log = _setup_fake_bin(
        tmp_path,
        curl_script="""#!/usr/bin/env bash
exit 1
""",
    )

    # First deploy fails health check
    res1 = _run_deploy(
        fake_bin,
        [
            "--source",
            str(src_v1),
            "--install-root",
            str(install_root),
            "--service-path",
            str(service_path),
        ],
    )
    assert res1.returncode != 0
    assert not (install_root / "current").exists()
    assert not (install_root / "current").is_symlink()
    assert (install_root / "shared" / ".env").is_file()
    assert not (install_root / "releases" / "0.1.0" / ".deploy-verified").exists()
    assert not (install_root / "state" / "verified-version").exists()

    calls1 = _read_calls(call_log)
    assert "systemctl stop captcha" in calls1
    assert "systemctl disable captcha" in calls1

    # Second deploy also fails; must NOT pick failed 0.1.0 as rollback target
    call_log.write_text("", encoding="utf-8")
    res2 = _run_deploy(
        fake_bin,
        [
            "--source",
            str(src_v2),
            "--install-root",
            str(install_root),
            "--service-path",
            str(service_path),
        ],
    )
    assert res2.returncode != 0
    combined2 = res2.stderr + res2.stdout
    assert "首次部署失败" in combined2
    assert "已成功回滚至旧版本" not in combined2
    assert not (install_root / "current").exists()
    assert not (install_root / "current").is_symlink()


def test_fix004_admin_artifacts_and_release_permissions_are_root_owned_readonly(
    tmp_path: Path,
) -> None:
    src_v1 = _create_source_release(tmp_path / "src-v1", "0.1.0")
    install_root = tmp_path / "opt-captcha"
    service_path = tmp_path / "systemd" / "captcha.service"
    fake_bin, call_log = _setup_fake_bin(tmp_path)

    res = _run_deploy(
        fake_bin,
        [
            "--source",
            str(src_v1),
            "--install-root",
            str(install_root),
            "--service-path",
            str(service_path),
        ],
    )
    assert res.returncode == 0, res.stderr + res.stdout

    trusted_deploy = install_root / "admin" / "deploy.sh"
    trusted_unit = install_root / "admin" / "captcha.service"
    verified_marker = install_root / "releases" / "0.1.0" / ".deploy-verified"
    global_state = install_root / "state" / "verified-version"
    env_file = install_root / "shared" / ".env"

    assert trusted_deploy.is_file()
    assert trusted_unit.is_file()
    assert verified_marker.is_file()
    assert global_state.is_file()
    assert env_file.is_file()

    # Check modes (group/other cannot write)
    assert stat.S_IMODE(trusted_deploy.stat().st_mode) == 0o755
    assert stat.S_IMODE(trusted_unit.stat().st_mode) == 0o644
    assert stat.S_IMODE(verified_marker.stat().st_mode) == 0o644
    assert stat.S_IMODE(global_state.stat().st_mode) == 0o644
    assert stat.S_IMODE(env_file.stat().st_mode) == 0o640
    assert stat.S_IMODE((install_root / "admin").stat().st_mode) == 0o755
    assert stat.S_IMODE((install_root / "admin" / "backups").stat().st_mode) == 0o700

    # Ensure no files in release dir are group/other writable
    release_dir = install_root / "releases" / "0.1.0"
    for item in release_dir.rglob("*"):
        mode = stat.S_IMODE(item.stat().st_mode)
        assert (mode & 0o022) == 0, f"Writable by group/other: {item} ({oct(mode)})"

    # Ensure chown never assigned ownership of release dir to runtime user 'captcha'
    calls = _read_calls(call_log)
    chown_calls = [c for c in calls if c.startswith("chown ")]
    assert any(f"chown root:root {trusted_deploy}" == c for c in chown_calls)
    assert any(f"chown root:root {trusted_unit}" == c for c in chown_calls)
    assert any(f"chown root:captcha {env_file}" == c for c in chown_calls)
    assert all("captcha:captcha" not in c for c in chown_calls)


def _strip_verification_markers_as_legacy(install_root: Path, version: str = "0.1.0") -> None:
    """Simulate a pre-FIX-002 deployment that had no verification markers or state/admin dirs."""
    marker = install_root / "releases" / version / ".deploy-verified"
    if marker.exists() or marker.is_symlink():
        marker.unlink()
    state_file = install_root / "state" / "verified-version"
    if state_file.exists() or state_file.is_symlink():
        state_file.unlink()
    state_dir = install_root / "state"
    if state_dir.is_dir():
        state_dir.rmdir()


def _make_current_aware_curl_script(
    install_root: Path,
    *,
    call_log: Path | None = None,
    fail_target_pattern: str | None = None,
    fail_mode: str = "wrong_version",
) -> str:
    """Build a fake curl script that serves /health and /version based on install_root/current."""
    log_line = f'echo "curl $*" >> "{call_log}"' if call_log is not None else ":"
    pattern_check = ""
    if fail_target_pattern is not None:
        if fail_mode == "wrong_version":
            pattern_check = f"""
if [[ "$resolved_target" == *{fail_target_pattern}* ]] && [[ "$url" == */version ]]; then
  echo '{{"code":0,"message":"success","data":{{"version":"9.9.9"}}}}'
  exit 0
fi
"""
        elif fail_mode == "unhealthy_json":
            pattern_check = f"""
if [[ "$resolved_target" == *{fail_target_pattern}* ]] && [[ "$url" == */health ]]; then
  echo '{{"code":2002,"message":"Model unavailable","data":{{"status":"unhealthy","model_loaded":false}}}}'
  exit 0
fi
"""
        elif fail_mode == "http_error":
            pattern_check = f"""
if [[ "$resolved_target" == *{fail_target_pattern}* ]]; then
  exit 22
fi
"""

    return f"""#!/usr/bin/env bash
{log_line}
url="${{*: -1}}"
resolved_target="$(python3 -c 'import os, sys; p = sys.argv[1]; print(os.path.realpath(p) if os.path.exists(p) else "")' "{install_root}/current")"
{pattern_check}
active_ver="$(python3 - "{install_root}/current/pyproject.toml" <<'PY'
import pathlib, re, sys
p = pathlib.Path(sys.argv[1])
if not p.is_file():
    sys.exit(1)
m = re.search(r'(?m)^version\\s*=\\s*"([^"]+)"', p.read_text(encoding="utf-8"))
print(m.group(1) if m else "", end="")
PY
)" || active_ver=""

if [[ "$url" == */health ]]; then
  if [ -z "$active_ver" ]; then
    exit 1
  fi
  echo '{{"code":0,"message":"success","data":{{"status":"healthy","model_loaded":true}}}}'
  exit 0
fi
if [[ "$url" == */version ]]; then
  if [ -z "$active_ver" ]; then
    exit 1
  fi
  printf '{{"code":0,"message":"success","data":{{"version":"%s"}}}}\\n' "$active_ver"
  exit 0
fi
exit 1
"""


def test_legacy_unmarked_healthy_release_upgrades_successfully(tmp_path: Path) -> None:
    """Test 1: Healthy unmarked 0.1.0 upgrades to 0.2.0, migrates markers, preserves shared/.env."""
    src_v1 = _create_source_release(tmp_path / "src-v1", "0.1.0")
    src_v2 = _create_source_release(tmp_path / "src-v2", "0.2.0")
    install_root = tmp_path / "opt-captcha"
    service_path = tmp_path / "systemd" / "captcha.service"

    fake_bin, call_log = _setup_fake_bin(tmp_path)
    _write_executable(
        fake_bin / "curl",
        _make_current_aware_curl_script(install_root, call_log=call_log),
    )

    res1 = _run_deploy(
        fake_bin,
        [
            "--source",
            str(src_v1),
            "--install-root",
            str(install_root),
            "--service-path",
            str(service_path),
        ],
    )
    assert res1.returncode == 0, res1.stderr + res1.stdout

    _strip_verification_markers_as_legacy(install_root, "0.1.0")
    env_file = install_root / "shared" / ".env"
    custom_env = "APP_HOST=127.0.0.1\nAPP_PORT=8000\nLOG_LEVEL=WARNING\n"
    env_file.write_text(custom_env, encoding="utf-8")

    res2 = _run_deploy(
        fake_bin,
        [
            "--source",
            str(src_v2),
            "--install-root",
            str(install_root),
            "--service-path",
            str(service_path),
        ],
    )
    assert res2.returncode == 0, res2.stderr + res2.stdout

    v1_marker = install_root / "releases" / "0.1.0" / ".deploy-verified"
    v2_marker = install_root / "releases" / "0.2.0" / ".deploy-verified"
    state_file = install_root / "state" / "verified-version"

    assert v1_marker.is_file()
    assert "version=0.1.0" in v1_marker.read_text(encoding="utf-8")
    assert v2_marker.is_file()
    assert "version=0.2.0" in v2_marker.read_text(encoding="utf-8")
    assert state_file.is_file()
    assert "version=0.2.0" in state_file.read_text(encoding="utf-8")
    assert os.path.realpath(install_root / "current") == os.path.realpath(
        install_root / "releases" / "0.2.0"
    )
    assert env_file.read_text(encoding="utf-8") == custom_env


def test_legacy_unmarked_healthy_release_failed_upgrade_rolls_back_safely(
    tmp_path: Path,
) -> None:
    """Test 2: Healthy unmarked 0.1.0 failing upgrade to 0.2.0 rolls back without stop/disable."""
    src_v1 = _create_source_release(tmp_path / "src-v1", "0.1.0")
    src_v2 = _create_source_release(tmp_path / "src-v2", "0.2.0")
    install_root = tmp_path / "opt-captcha"
    service_path = tmp_path / "systemd" / "captcha.service"

    fake_bin, call_log = _setup_fake_bin(tmp_path)
    _write_executable(
        fake_bin / "curl",
        _make_current_aware_curl_script(
            install_root,
            call_log=call_log,
            fail_target_pattern="/0.2.0",
            fail_mode="wrong_version",
        ),
    )

    res1 = _run_deploy(
        fake_bin,
        [
            "--source",
            str(src_v1),
            "--install-root",
            str(install_root),
            "--service-path",
            str(service_path),
        ],
    )
    assert res1.returncode == 0, res1.stderr + res1.stdout
    v1_target = os.path.realpath(install_root / "current")

    _strip_verification_markers_as_legacy(install_root, "0.1.0")
    sentinel = "# legacy-0.1.0-unit-sentinel"
    service_path.write_text(
        service_path.read_text(encoding="utf-8") + f"\n{sentinel}\n",
        encoding="utf-8",
    )

    call_log.write_text("", encoding="utf-8")
    res2 = _run_deploy(
        fake_bin,
        [
            "--source",
            str(src_v2),
            "--install-root",
            str(install_root),
            "--service-path",
            str(service_path),
        ],
    )
    assert res2.returncode != 0
    combined = res2.stderr + res2.stdout
    assert "新版部署失败，已成功回滚至旧版本 0.1.0" in combined
    assert "首次部署失败" not in combined

    assert (install_root / "current").is_symlink()
    assert os.path.realpath(install_root / "current") == v1_target
    assert sentinel in service_path.read_text(encoding="utf-8")
    assert (install_root / "releases" / "0.1.0" / ".deploy-verified").is_file()

    calls = _read_calls(call_log)
    assert not any(c.startswith("systemctl stop ") for c in calls)
    assert not any(c.startswith("systemctl disable ") for c in calls)
    assert "systemctl reset-failed captcha" in calls
    assert "systemctl enable captcha" in calls


def test_legacy_unmarked_unverifiable_release_aborts_without_modifying_state(
    tmp_path: Path,
) -> None:
    """Test 3: Unmarked legacy release failing runtime checks aborts cleanly without mutation."""
    for idx, scenario in enumerate(
        ("inactive_service", "unhealthy_json", "model_not_loaded", "version_mismatch", "wrong_unit")
    ):
        case_dir = tmp_path / f"case-{idx}-{scenario}"
        src_v1 = _create_source_release(case_dir / "src-v1", "0.1.0")
        src_v2 = _create_source_release(case_dir / "src-v2", "0.2.0")
        install_root = case_dir / "opt-captcha"
        service_path = case_dir / "systemd" / "captcha.service"

        fake_bin, call_log = _setup_fake_bin(case_dir)
        res1 = _run_deploy(
            fake_bin,
            [
                "--source",
                str(src_v1),
                "--install-root",
                str(install_root),
                "--service-path",
                str(service_path),
            ],
        )
        assert res1.returncode == 0, res1.stderr + res1.stdout
        v1_target = os.path.realpath(install_root / "current")
        _strip_verification_markers_as_legacy(install_root, "0.1.0")

        env_file = install_root / "shared" / ".env"
        original_env = "APP_HOST=127.0.0.1\nAPP_PORT=8000\n# untouched-sentinel\n"
        env_file.write_text(original_env, encoding="utf-8")

        if scenario == "inactive_service":
            _write_executable(
                fake_bin / "systemctl",
                f"""#!/usr/bin/env bash
echo "systemctl $*" >> "{call_log}"
if [ "${{1:-}}" = "is-active" ]; then
  exit 3
fi
exit 0
""",
            )
        elif scenario == "unhealthy_json":
            _write_executable(
                fake_bin / "curl",
                """#!/usr/bin/env bash
url="${*: -1}"
if [[ "$url" == */health ]]; then
  echo 'plain-text-200-from-wrong-process'
  exit 0
fi
echo '{"code":0,"message":"success","data":{"version":"0.1.0"}}'
exit 0
""",
            )
        elif scenario == "model_not_loaded":
            _write_executable(
                fake_bin / "curl",
                """#!/usr/bin/env bash
url="${*: -1}"
if [[ "$url" == */health ]]; then
  echo '{"code":0,"message":"success","data":{"status":"healthy","model_loaded":false}}'
  exit 0
fi
echo '{"code":0,"message":"success","data":{"version":"0.1.0"}}'
exit 0
""",
            )
        elif scenario == "version_mismatch":
            _write_executable(
                fake_bin / "curl",
                """#!/usr/bin/env bash
url="${*: -1}"
if [[ "$url" == */health ]]; then
  echo '{"code":0,"message":"success","data":{"status":"healthy","model_loaded":true}}'
  exit 0
fi
echo '{"code":0,"message":"success","data":{"version":"0.9.9"}}'
exit 0
""",
            )
        elif scenario == "wrong_unit":
            service_path.write_text(
                service_path.read_text(encoding="utf-8").replace(
                    f"WorkingDirectory={install_root}/current",
                    "WorkingDirectory=/opt/other-instance/current",
                ),
                encoding="utf-8",
            )

        original_unit = service_path.read_text(encoding="utf-8")
        call_log.write_text("", encoding="utf-8")

        res2 = _run_deploy(
            fake_bin,
            [
                "--source",
                str(src_v2),
                "--install-root",
                str(install_root),
                "--service-path",
                str(service_path),
            ],
        )
        assert res2.returncode != 0, f"Scenario {scenario} unexpectedly succeeded"
        assert (install_root / "current").is_symlink()
        assert os.path.realpath(install_root / "current") == v1_target
        assert env_file.read_text(encoding="utf-8") == original_env
        assert service_path.read_text(encoding="utf-8") == original_unit
        assert not (install_root / "releases" / "0.2.0").exists()
        assert not (install_root / "releases" / "0.1.0" / ".deploy-verified").exists()

        calls = _read_calls(call_log)
        assert not any(c.startswith("systemctl stop ") for c in calls)
        assert not any(c.startswith("systemctl disable ") for c in calls)
        assert not any(c.startswith("systemctl restart ") for c in calls)


def test_abnormal_current_paths_and_corrupted_state_are_rejected(tmp_path: Path) -> None:
    """Test 4: Path escapes (even with forged .deploy-verified), dangling/non-symlink current,
    missing current with state/verified-version, or file symlink escapes are safely rejected.
    """
    src_v2 = _create_source_release(tmp_path / "src-v2", "0.2.0")

    # Subcase A: current points outside releases/ WITH forged .deploy-verified
    case_a = tmp_path / "case-outside"
    outside_dir = tmp_path / "outside-evil-release"
    _create_source_release(outside_dir, "0.1.0")
    (outside_dir / ".venv" / "bin").mkdir(parents=True)
    _write_executable(outside_dir / ".venv" / "bin" / "uvicorn", "#!/usr/bin/env bash\n")
    install_a = case_a / "opt-captcha"
    (install_a / "releases").mkdir(parents=True)
    (outside_dir / ".deploy-verified").write_text(
        f"version=0.1.0\nservice_name=captcha\ninstall_root={install_a}\n",
        encoding="utf-8",
    )
    (install_a / "current").symlink_to(outside_dir)
    fake_bin_a, log_a = _setup_fake_bin(case_a)
    res_a = _run_deploy(
        fake_bin_a,
        [
            "--source",
            str(src_v2),
            "--install-root",
            str(install_a),
            "--service-path",
            str(case_a / "captcha.service"),
        ],
    )
    assert res_a.returncode != 0
    assert (install_a / "current").is_symlink()
    assert os.path.realpath(install_a / "current") == os.path.realpath(outside_dir)
    assert not any(c.startswith("systemctl ") for c in _read_calls(log_a))

    # Subcase B: dangling current symlink
    case_b = tmp_path / "case-dangling"
    install_b = case_b / "opt-captcha"
    (install_b / "releases").mkdir(parents=True)
    (install_b / "current").symlink_to(install_b / "releases" / "missing-0.1.0")
    fake_bin_b, log_b = _setup_fake_bin(case_b)
    res_b = _run_deploy(
        fake_bin_b,
        [
            "--source",
            str(src_v2),
            "--install-root",
            str(install_b),
            "--service-path",
            str(case_b / "captcha.service"),
        ],
    )
    assert res_b.returncode != 0
    assert (install_b / "current").is_symlink()
    assert not any(c.startswith("systemctl ") for c in _read_calls(log_b))

    # Subcase C: current is a regular directory instead of symlink
    case_c = tmp_path / "case-dir-current"
    install_c = case_c / "opt-captcha"
    (install_c / "current").mkdir(parents=True)
    fake_bin_c, log_c = _setup_fake_bin(case_c)
    res_c = _run_deploy(
        fake_bin_c,
        [
            "--source",
            str(src_v2),
            "--install-root",
            str(install_c),
            "--service-path",
            str(case_c / "captcha.service"),
        ],
    )
    assert res_c.returncode != 0
    assert (install_c / "current").is_dir() and not (install_c / "current").is_symlink()
    assert not any(c.startswith("systemctl ") for c in _read_calls(log_c))

    # Subcase D: current missing while state/verified-version exists
    case_d = tmp_path / "case-orphan-state"
    install_d = case_d / "opt-captcha"
    (install_d / "state").mkdir(parents=True)
    (install_d / "state" / "verified-version").write_text("version=0.1.0\n", encoding="utf-8")
    fake_bin_d, log_d = _setup_fake_bin(case_d)
    res_d = _run_deploy(
        fake_bin_d,
        [
            "--source",
            str(src_v2),
            "--install-root",
            str(install_d),
            "--service-path",
            str(case_d / "captcha.service"),
        ],
    )
    assert res_d.returncode != 0
    assert not (install_d / "current").exists()
    assert not any(c.startswith("systemctl ") for c in _read_calls(log_d))

    # Subcase E: symlink escape on app/main.py inside releases/0.1.0
    case_e = tmp_path / "case-file-escape"
    src_v1 = _create_source_release(case_e / "src-v1", "0.1.0")
    install_e = case_e / "opt-captcha"
    service_e = case_e / "systemd" / "captcha.service"
    fake_bin_e, log_e = _setup_fake_bin(case_e)
    assert (
        _run_deploy(
            fake_bin_e,
            [
                "--source",
                str(src_v1),
                "--install-root",
                str(install_e),
                "--service-path",
                str(service_e),
            ],
        ).returncode
        == 0
    )
    external_py = tmp_path / "external_main.py"
    external_py.write_text("app = None\n", encoding="utf-8")
    escaped_main = install_e / "releases" / "0.1.0" / "app" / "main.py"
    escaped_main.unlink()
    escaped_main.symlink_to(external_py)
    log_e.write_text("", encoding="utf-8")
    res_e = _run_deploy(
        fake_bin_e,
        [
            "--source",
            str(src_v2),
            "--install-root",
            str(install_e),
            "--service-path",
            str(service_e),
        ],
    )
    assert res_e.returncode != 0
    assert not (install_e / "releases" / "0.2.0").exists()
    assert not any(c.startswith("systemctl ") for c in _read_calls(log_e))

    # Subcase F: corrupted .deploy-verified (version mismatch with pyproject.toml)
    escaped_main.unlink()
    (install_e / "releases" / "0.1.0" / "app" / "main.py").write_text(
        "app = object()\n",
        encoding="utf-8",
    )
    (install_e / "releases" / "0.1.0" / ".deploy-verified").write_text(
        f"version=9.9.9\nservice_name=captcha\ninstall_root={install_e}\n",
        encoding="utf-8",
    )
    log_e.write_text("", encoding="utf-8")
    res_f = _run_deploy(
        fake_bin_e,
        [
            "--source",
            str(src_v2),
            "--install-root",
            str(install_e),
            "--service-path",
            str(service_e),
        ],
    )
    assert res_f.returncode != 0
    assert not (install_e / "releases" / "0.2.0").exists()
    assert not any(c.startswith("systemctl ") for c in _read_calls(log_e))

    # Subcase G: world-writable (0o777) previous release directory is rejected
    (install_e / "releases" / "0.1.0" / ".deploy-verified").write_text(
        f"version=0.1.0\nservice_name=captcha\ninstall_root={install_e}\n",
        encoding="utf-8",
    )
    (install_e / "releases" / "0.1.0").chmod(0o777)
    log_e.write_text("", encoding="utf-8")
    res_g = _run_deploy(
        fake_bin_e,
        [
            "--source",
            str(src_v2),
            "--install-root",
            str(install_e),
            "--service-path",
            str(service_e),
        ],
    )
    (install_e / "releases" / "0.1.0").chmod(0o755)
    assert res_g.returncode != 0
    assert not (install_e / "releases" / "0.2.0").exists()
    assert not any(c.startswith("systemctl ") for c in _read_calls(log_e))


def test_failed_first_install_residual_release_never_migrated_or_rolled_back_to(
    tmp_path: Path,
) -> None:
    """Test 5: Residual unverified release after failed first_install is still treated as
    first_install even if curl later responds, and is cleaned up once a later install succeeds.
    """
    src_v1 = _create_source_release(tmp_path / "src-v1", "0.1.0")
    src_v2 = _create_source_release(tmp_path / "src-v2", "0.2.0")
    install_root = tmp_path / "opt-captcha"
    service_path = tmp_path / "systemd" / "captcha.service"

    fake_bin, call_log = _setup_fake_bin(
        tmp_path,
        curl_script="""#!/usr/bin/env bash
exit 1
""",
    )
    res1 = _run_deploy(
        fake_bin,
        [
            "--source",
            str(src_v1),
            "--install-root",
            str(install_root),
            "--service-path",
            str(service_path),
        ],
    )
    assert res1.returncode != 0
    assert (install_root / "releases" / "0.1.0").is_dir()
    assert not (install_root / "current").exists()
    assert not (install_root / "current").is_symlink()

    # Second deploy (0.2.0) also fails while curl pretends 0.1.0 is alive: must NOT roll back to 0.1.0
    _write_executable(
        fake_bin / "curl",
        _make_current_aware_curl_script(
            install_root,
            fail_target_pattern="/0.2.0",
            fail_mode="wrong_version",
        ),
    )
    call_log.write_text("", encoding="utf-8")
    res2 = _run_deploy(
        fake_bin,
        [
            "--source",
            str(src_v2),
            "--install-root",
            str(install_root),
            "--service-path",
            str(service_path),
        ],
    )
    assert res2.returncode != 0
    assert "首次部署失败" in (res2.stderr + res2.stdout)
    assert not (install_root / "current").exists()
    assert not (install_root / "current").is_symlink()
    assert not (install_root / "releases" / "0.1.0" / ".deploy-verified").exists()

    # Third deploy (0.2.0) succeeds and cleans up residual unverified 0.1.0
    _write_executable(fake_bin / "curl", _make_current_aware_curl_script(install_root))
    res3 = _run_deploy(
        fake_bin,
        [
            "--source",
            str(src_v2),
            "--install-root",
            str(install_root),
            "--service-path",
            str(service_path),
        ],
    )
    assert res3.returncode == 0, res3.stderr + res3.stdout
    assert os.path.realpath(install_root / "current") == os.path.realpath(
        install_root / "releases" / "0.2.0"
    )
    assert not (install_root / "releases" / "0.1.0").exists()


def test_verified_release_upgrade_and_rollback_with_strict_health_json(tmp_path: Path) -> None:
    """Test 6: Verified 0.1.0 rejects HTTP 200 unhealthy JSON on 0.2.0, rolls back, then upgrades."""
    src_v1 = _create_source_release(tmp_path / "src-v1", "0.1.0")
    src_v2 = _create_source_release(tmp_path / "src-v2", "0.2.0")
    install_root = tmp_path / "opt-captcha"
    service_path = tmp_path / "systemd" / "captcha.service"

    fake_bin, call_log = _setup_fake_bin(tmp_path)
    _write_executable(
        fake_bin / "curl",
        _make_current_aware_curl_script(
            install_root,
            fail_target_pattern="/0.2.0",
            fail_mode="unhealthy_json",
        ),
    )

    res1 = _run_deploy(
        fake_bin,
        [
            "--source",
            str(src_v1),
            "--install-root",
            str(install_root),
            "--service-path",
            str(service_path),
        ],
    )
    assert res1.returncode == 0, res1.stderr + res1.stdout
    v1_target = os.path.realpath(install_root / "current")

    call_log.write_text("", encoding="utf-8")
    res2 = _run_deploy(
        fake_bin,
        [
            "--source",
            str(src_v2),
            "--install-root",
            str(install_root),
            "--service-path",
            str(service_path),
        ],
    )
    assert res2.returncode != 0
    assert "新版部署失败，已成功回滚至旧版本 0.1.0" in (res2.stderr + res2.stdout)
    assert os.path.realpath(install_root / "current") == v1_target
    calls = _read_calls(call_log)
    assert not any(c.startswith("systemctl stop ") for c in calls)
    assert not any(c.startswith("systemctl disable ") for c in calls)

    # Fix 0.2.0 health and verify normal upgrade succeeds
    _write_executable(fake_bin / "curl", _make_current_aware_curl_script(install_root))
    res3 = _run_deploy(
        fake_bin,
        [
            "--source",
            str(src_v2),
            "--install-root",
            str(install_root),
            "--service-path",
            str(service_path),
        ],
    )
    assert res3.returncode == 0, res3.stderr + res3.stdout
    assert os.path.realpath(install_root / "current") == os.path.realpath(
        install_root / "releases" / "0.2.0"
    )
    assert (install_root / "releases" / "0.1.0").is_dir()


def test_same_version_redeploy_including_unmarked_legacy_rolls_back_on_failure(
    tmp_path: Path,
) -> None:
    """Test 7: Same-version redeploy (both unmarked legacy and verified) restores original on failure."""
    src_v1 = _create_source_release(tmp_path / "src-v1", "0.1.0")
    install_root = tmp_path / "opt-captcha"
    service_path = tmp_path / "systemd" / "captcha.service"

    fake_bin, call_log = _setup_fake_bin(tmp_path)
    _write_executable(
        fake_bin / "curl",
        _make_current_aware_curl_script(
            install_root,
            fail_target_pattern="/0.1.0-",
            fail_mode="unhealthy_json",
        ),
    )

    res1 = _run_deploy(
        fake_bin,
        [
            "--source",
            str(src_v1),
            "--install-root",
            str(install_root),
            "--service-path",
            str(service_path),
        ],
    )
    assert res1.returncode == 0, res1.stderr + res1.stdout
    v1_target = os.path.realpath(install_root / "current")

    # Strip markers to test unmarked legacy same-version redeploy failing
    _strip_verification_markers_as_legacy(install_root, "0.1.0")
    call_log.write_text("", encoding="utf-8")
    res2 = _run_deploy(
        fake_bin,
        [
            "--source",
            str(src_v1),
            "--install-root",
            str(install_root),
            "--service-path",
            str(service_path),
        ],
    )
    assert res2.returncode != 0
    assert "新版部署失败，已成功回滚至旧版本 0.1.0" in (res2.stderr + res2.stdout)
    assert os.path.realpath(install_root / "current") == v1_target
    assert (install_root / "releases" / "0.1.0" / ".deploy-verified").is_file()
    calls2 = _read_calls(call_log)
    assert not any(c.startswith("systemctl stop ") for c in calls2)
    assert not any(c.startswith("systemctl disable ") for c in calls2)

    # Repeat same-version redeploy failure now that 0.1.0 has verified markers (and possibly in same second!)
    call_log.write_text("", encoding="utf-8")
    res3 = _run_deploy(
        fake_bin,
        [
            "--source",
            str(src_v1),
            "--install-root",
            str(install_root),
            "--service-path",
            str(service_path),
        ],
    )
    assert res3.returncode != 0
    assert "新版部署失败，已成功回滚至旧版本 0.1.0" in (res3.stderr + res3.stdout)
    assert os.path.realpath(install_root / "current") == v1_target


def test_custom_install_root_service_user_group_legacy_migration_and_rollback(
    tmp_path: Path,
) -> None:
    """Test 8: Custom --install-root/--service-name/--user/--group unmarked legacy migration & rollback."""
    src_v1 = _create_source_release(
        tmp_path / "src-v1",
        "0.1.0",
        env_example="APP_HOST=127.0.0.1\nAPP_PORT=18080\n",
    )
    src_v2 = _create_source_release(tmp_path / "src-v2", "0.2.0")
    custom_root = tmp_path / "srv" / "ocr-custom"
    custom_service = tmp_path / "systemd" / "ocr-custom.service"

    fake_bin, call_log = _setup_fake_bin(tmp_path)
    _write_executable(
        fake_bin / "curl",
        _make_current_aware_curl_script(
            custom_root,
            call_log=call_log,
            fail_target_pattern="/0.2.0",
            fail_mode="wrong_version",
        ),
    )

    custom_args = [
        "--install-root",
        str(custom_root),
        "--user",
        "ocrsvc",
        "--group",
        "ocrgrp",
        "--service-name",
        "ocr-custom",
        "--service-path",
        str(custom_service),
    ]

    res1 = _run_deploy(fake_bin, ["--source", str(src_v1), *custom_args])
    assert res1.returncode == 0, res1.stderr + res1.stdout
    v1_target = os.path.realpath(custom_root / "current")

    _strip_verification_markers_as_legacy(custom_root, "0.1.0")
    call_log.write_text("", encoding="utf-8")

    # Failing upgrade migrates markers with custom metadata, probes port 18080, and rolls back
    res2 = _run_deploy(fake_bin, ["--source", str(src_v2), *custom_args])
    assert res2.returncode != 0
    assert "新版部署失败，已成功回滚至旧版本 0.1.0" in (res2.stderr + res2.stdout)
    assert os.path.realpath(custom_root / "current") == v1_target

    migrated_marker = (custom_root / "releases" / "0.1.0" / ".deploy-verified").read_text(
        encoding="utf-8"
    )
    assert "version=0.1.0" in migrated_marker
    assert "service_name=ocr-custom" in migrated_marker
    assert f"install_root={custom_root}" in migrated_marker

    calls = _read_calls(call_log)
    assert any("http://127.0.0.1:18080/health" in c for c in calls if c.startswith("curl "))
    assert any("http://127.0.0.1:18080/version" in c for c in calls if c.startswith("curl "))
    assert "systemctl reset-failed ocr-custom" in calls
    assert not any(c.startswith("systemctl stop ") for c in calls)
    assert not any(c.startswith("systemctl disable ") for c in calls)

    # Subsequent healthy upgrade succeeds under custom root
    _write_executable(
        fake_bin / "curl",
        _make_current_aware_curl_script(custom_root, call_log=call_log),
    )
    res3 = _run_deploy(fake_bin, ["--source", str(src_v2), *custom_args])
    assert res3.returncode == 0, res3.stderr + res3.stdout
    assert os.path.realpath(custom_root / "current") == os.path.realpath(
        custom_root / "releases" / "0.2.0"
    )
    assert "APP_PORT=18080" in (custom_root / "shared" / ".env").read_text(encoding="utf-8")


@pytest.mark.parametrize("autostart", [True, False])
def test_shared_env_and_systemd_autostart_preserved_after_failed_upgrade_rollback(
    tmp_path: Path,
    autostart: bool,
) -> None:
    """Test 9: Existing shared/.env and systemd enabled state are preserved after rollback."""
    src_v1 = _create_source_release(tmp_path / "src-v1", "0.1.0")
    src_v2 = _create_source_release(tmp_path / "src-v2", "0.2.0")
    install_root = tmp_path / "opt-captcha"
    service_path = tmp_path / "systemd" / "captcha.service"
    enabled_flag = tmp_path / "systemd" / "captcha.enabled"
    active_flag = tmp_path / "systemd" / "captcha.active"

    fake_bin, call_log = _setup_fake_bin(tmp_path)
    _write_executable(
        fake_bin / "systemctl",
        f"""#!/usr/bin/env bash
echo "systemctl $*" >> "{call_log}"
cmd="${{1:-}}"
case "$cmd" in
  enable)
    cp "{service_path}" "{enabled_flag}"
    exit 0
    ;;
  disable)
    rm -f "{enabled_flag}"
    exit 0
    ;;
  is-enabled)
    [ -f "{enabled_flag}" ] && cmp -s "{service_path}" "{enabled_flag}"
    exit $?
    ;;
  restart)
    touch "{active_flag}"
    exit 0
    ;;
  stop)
    rm -f "{active_flag}"
    exit 0
    ;;
  is-active)
    [ -f "{active_flag}" ]
    exit $?
    ;;
esac
exit 0
""",
    )
    _write_executable(
        fake_bin / "curl",
        _make_current_aware_curl_script(
            install_root,
            fail_target_pattern="/0.2.0",
            fail_mode="wrong_version",
        ),
    )

    res1 = _run_deploy(
        fake_bin,
        [
            "--source",
            str(src_v1),
            "--install-root",
            str(install_root),
            "--service-path",
            str(service_path),
        ],
    )
    assert res1.returncode == 0, res1.stderr + res1.stdout
    assert enabled_flag.is_file()
    assert active_flag.is_file()

    _strip_verification_markers_as_legacy(install_root, "0.1.0")
    sentinel = "# preserve-autostart-with-restored-unit"
    service_path.write_text(
        service_path.read_text(encoding="utf-8") + f"\n{sentinel}\n",
        encoding="utf-8",
    )
    if autostart:
        enabled_flag.write_text(service_path.read_text(encoding="utf-8"), encoding="utf-8")
    else:
        enabled_flag.unlink()

    env_file = install_root / "shared" / ".env"
    custom_env = (
        "APP_HOST=0.0.0.0\n"
        "APP_PORT=18090\n"
        "LOG_LEVEL=WARNING\n"
        "MAX_PENDING_REQUESTS=7\n"
        "ENABLE_DOCS=false\n"
    )
    env_file.write_text(custom_env, encoding="utf-8")

    res2 = _run_deploy(
        fake_bin,
        [
            "--source",
            str(src_v2),
            "--install-root",
            str(install_root),
            "--service-path",
            str(service_path),
        ],
    )
    assert res2.returncode != 0
    assert "新版部署失败，已成功回滚至旧版本 0.1.0" in (res2.stderr + res2.stdout)

    # Both shared/.env and enabled link matching restored unit must still be intact and active
    assert env_file.read_text(encoding="utf-8") == custom_env
    assert active_flag.is_file()
    assert enabled_flag.is_file() is autostart
    if autostart:
        assert enabled_flag.read_bytes() == service_path.read_bytes()
    assert sentinel in service_path.read_text(encoding="utf-8")


def test_migrate_service_owned_release_without_adopting_its_files(tmp_path: Path) -> None:
    """仅迁移已核验的运行账户旧版，从可信发布包重建并保留旧环境。"""
    old = _create_source_release(tmp_path / "old", "0.1.0")
    new = _create_source_release(tmp_path / "new", "0.2.0")
    root = tmp_path / "opt"
    unit = tmp_path / "systemd" / "captcha.service"
    args = ["--install-root", str(root), "--service-path", str(unit)]
    fake, log = _setup_fake_bin(tmp_path)
    assert _run_deploy(fake, ["--source", str(old), *args]).returncode == 0
    _strip_verification_markers_as_legacy(root)
    previous = (root / "current").resolve()
    migrate = ["--migrate-legacy", "--source", str(new), *args]

    def set_runtime_uid(uid: int) -> None:
        _write_executable(
            fake / "id", f'#!/bin/sh\nif [ "$#" = 1 ]; then echo 0; else echo {uid}; fi\n'
        )

    # 现有目录不属于指定的运行用户，拒绝升级。
    set_runtime_uid(os.getuid() + 1)
    result = _run_deploy(fake, migrate)
    assert result.returncode != 0
    assert "owner" in result.stderr
    assert (root / "current").resolve() == previous

    set_runtime_uid(os.getuid())
    log.write_text("")
    _write_executable(
        fake / "curl", _make_current_aware_curl_script(root, fail_target_pattern="/0.2.0")
    )
    failed = _run_deploy(fake, migrate)
    assert failed.returncode != 0
    assert "已成功回滚" in failed.stderr
    assert (root / "current").resolve() == previous
    _write_executable(fake / "curl", _make_current_aware_curl_script(root))
    success = _run_deploy(fake, migrate)
    assert success.returncode == 0, success.stderr
    assert (root / "current/.deploy-verified").is_file()
    assert (previous / ".venv/bin/uvicorn").is_file()
    assert not (previous / ".deploy-verified").exists()
    assert not any(str(previous) in c for c in _read_calls(log) if c.startswith("chown "))
