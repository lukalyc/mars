"""Shared version inspection, semver comparison, and detached OTA deploy helpers."""

from __future__ import annotations

import base64
import importlib.metadata
import json
import logging
import os
import platform
import re
import subprocess
import tempfile
import tomllib
import zipfile
from collections.abc import Callable
from pathlib import Path
from typing import Literal

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from pydantic import BaseModel

from .storage import UnsafePathError, compute_file_sha256, safe_join

logger = logging.getLogger(__name__)

_SEMVER_RE = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)(?:[-.]([0-9A-Za-z._-]+))?$")

# Maintainer Ed25519 public key (raw 32 bytes, base64) paired with CI secret RELEASE_SIGNING_PRIVATE_KEY.
RELEASE_SIGNING_PUBLIC_KEY_B64 = "PTWd0L7v9LuVYewFEJ70GUZjwUYGUDx5L4UQNW0EcvM="


def release_signing_message(version: str, sha256: str) -> bytes:
    """Canonical message signed for an official Team 118 release archive."""
    clean_ver = normalize_version(version)
    clean_sha = sha256.strip().split()[0].lower()
    return f"team118-release-v1:{clean_ver}:{clean_sha}".encode("ascii")


def sign_release_digest(version: str, sha256: str, private_key_b64: str) -> str:
    """Sign ``(version, sha256)`` with a raw 32-byte base64 Ed25519 private key."""
    raw_priv = base64.b64decode(private_key_b64.strip())
    if len(raw_priv) != 32:
        raise ValueError("Ed25519 private key must be 32 raw bytes (base64-encoded).")
    key = Ed25519PrivateKey.from_private_bytes(raw_priv)
    sig = key.sign(release_signing_message(version, sha256))
    return base64.b64encode(sig).decode("ascii")


def verify_release_signature(
    version: str,
    sha256: str,
    signature_b64: str | None,
    *,
    public_key_b64: str | None = None,
) -> bool:
    """Verify an Ed25519 release signature over ``(version, sha256)``."""
    if not signature_b64 or not signature_b64.strip():
        return False
    pub_b64 = (public_key_b64 or RELEASE_SIGNING_PUBLIC_KEY_B64).strip()
    try:
        raw_pub = base64.b64decode(pub_b64)
        raw_sig = base64.b64decode(signature_b64.strip())
        if len(raw_pub) != 32 or len(raw_sig) != 64:
            return False
        pub = Ed25519PublicKey.from_public_bytes(raw_pub)
        pub.verify(raw_sig, release_signing_message(version, sha256))
        return True
    except (InvalidSignature, ValueError):
        return False


def require_valid_release_signature(
    version: str,
    sha256: str,
    signature_b64: str | None,
    *,
    public_key_b64: str | None = None,
) -> None:
    """Raise ``ValueError`` unless ``signature_b64`` is a valid Ed25519 signature for ``(version, sha256)``."""
    if not verify_release_signature(version, sha256, signature_b64, public_key_b64=public_key_b64):
        raise ValueError(
            f"Release v{normalize_version(version)} failed Ed25519 signature verification."
        )


def normalize_version(raw: str | None) -> str:
    """Strip whitespace and leading 'v' prefix from a version string."""
    if not raw:
        return "0.0.0"
    return raw.strip().lstrip("vV")


def parse_semver(raw: str | None) -> tuple[int, int, int, int, str] | None:
    """Parse a semantic version string into a comparable tuple.

    Final releases sort higher than pre-releases of the same base version
    (e.g. ``1.0.0`` > ``1.0.0-rc.1``).
    """
    cleaned = normalize_version(raw)
    match = _SEMVER_RE.match(cleaned)
    if not match:
        return None
    major, minor, patch = int(match.group(1)), int(match.group(2)), int(match.group(3))
    prerelease = match.group(4) or ""
    is_final = 1 if not prerelease else 0
    return (major, minor, patch, is_final, prerelease)


def is_newer_version(candidate: str | None, current: str | None) -> bool:
    """Return True iff ``candidate`` is strictly newer than ``current``."""
    cand_t = parse_semver(candidate)
    curr_t = parse_semver(current)
    if cand_t is None:
        return False
    if curr_t is None:
        return True
    return cand_t > curr_t


def _read_source_pyproject_version() -> str | None:
    """Read the version from ``shared/pyproject.toml`` when running from a source checkout."""
    pyproject_path = Path(__file__).resolve().parents[1] / "pyproject.toml"
    if not pyproject_path.is_file():
        return None
    try:
        data = tomllib.loads(pyproject_path.read_text(encoding="utf-8-sig"))
        ver = normalize_version(str(data.get("project", {}).get("version", "")))
        if ver and ver != "0.0.0":
            return ver
    except Exception as exc:
        logger.debug("Could not read %s: %s", pyproject_path, exc)
    return None


def get_installed_version(install_root: Path | str | None = None) -> str:
    """Determine the currently running release version.

    Prefers ``<install_root>/current/release-manifest.json`` written by
    ``deploy/build-release.ps1``; next checks ``shared/pyproject.toml`` when
    running from a source checkout; falls back to installed package metadata.
    """
    if install_root:
        manifest_path = Path(install_root) / "current" / "release-manifest.json"
        if manifest_path.is_file():
            try:
                data = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
                ver = normalize_version(str(data.get("version", "")))
                if ver and ver != "0.0.0":
                    return ver
            except Exception as exc:
                logger.debug("Could not read %s: %s", manifest_path, exc)

    source_ver = _read_source_pyproject_version()
    if source_ver:
        return source_ver

    for pkg_name in ("frc-match-core", "pit-agent", "cart-hub"):
        try:
            ver = normalize_version(importlib.metadata.version(pkg_name))
            if ver and ver != "0.0.0":
                return ver
        except importlib.metadata.PackageNotFoundError:
            continue
    return "0.0.0"


def is_managed_install(install_root: Path | str | None) -> bool:
    """Return True if ``install_root/current/deploy/deploy.ps1`` is present."""
    if not install_root:
        return False
    deploy_ps1 = Path(install_root) / "current" / "deploy" / "deploy.ps1"
    return deploy_ps1.is_file()


UpdateWorkflowState = Literal[
    "idle",
    "checking",
    "available",
    "requested",
    "downloading",
    "transferring",
    "installing",
    "restarting",
    "up_to_date",
    "error",
]


class UpdateOfferPayload(BaseModel):
    """Lightweight update availability notice sent by Pit PC to a connected Cart Hub."""

    latest_version: str
    release_notes: str = ""
    asset_name: str = ""
    asset_size_mb: float | None = None
    pit_version: str = ""


class NodeVersionResponse(BaseModel):
    """Version and OTA status snapshot exposed by Cart Hub `/api/version`."""

    role: Literal["Cart", "Pit"]
    version: str
    install_managed: bool
    update_state: UpdateWorkflowState = "idle"
    update_available_version: str | None = None
    update_requested_version: str | None = None
    update_detail: str = ""
    update_error: str | None = None


def _spawn_detached_powershell(script_path: Path, cwd: Path) -> None:
    """Launch a hidden, detached PowerShell runner that survives parent process exit."""
    cmd = [
        "powershell.exe",
        "-NoProfile",
        "-WindowStyle",
        "Hidden",
        "-ExecutionPolicy",
        "Bypass",
        "-File",
        str(script_path),
    ]
    detached_flags = (
        getattr(subprocess, "DETACHED_PROCESS", 0x00000008)
        | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
    )
    breakaway_flag = getattr(subprocess, "CREATE_BREAKAWAY_FROM_JOB", 0x01000000)
    try:
        subprocess.Popen(
            cmd,
            cwd=str(cwd),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            close_fds=True,
            creationflags=detached_flags | breakaway_flag,
        )
    except OSError:
        # Fallback if current Windows Job Object does not allow JOB_OBJECT_LIMIT_BREAKAWAY_OK
        subprocess.Popen(
            cmd,
            cwd=str(cwd),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            close_fds=True,
            creationflags=detached_flags,
        )


def launch_detached_deploy(
    *,
    role: Literal["Cart", "Pit"],
    package_path: Path,
    expected_sha256: str | None,
    install_root: Path,
    data_root: Path,
) -> Path:
    """Verify a release zip and spawn a detached Windows PowerShell deploy runner.

    Extracts ``deploy/deploy.ps1`` from inside the new release zip so the update
    never depends on scripts inside ``C:\\Team118\\current`` while swapping the
    directory junction. Returns the path to the generated OTA update log file.
    """
    pkg = package_path.resolve()
    if not pkg.is_file():
        raise FileNotFoundError(f"Release package not found: {pkg}")

    actual_sha = compute_file_sha256(pkg).lower()
    if expected_sha256:
        cleaned_expected = expected_sha256.strip().split()[0].lower()
        if actual_sha != cleaned_expected:
            raise ValueError(
                f"SHA-256 mismatch for {pkg.name}: expected {cleaned_expected}, got {actual_sha}"
            )

    # Write matching .sha256 sidecar next to zip for deploy.ps1 verification
    sidecar = Path(str(pkg) + ".sha256")
    sidecar.write_text(f"{actual_sha}  {pkg.name}\n", encoding="ascii")

    staging_dir = data_root / "updates" / "staging"
    staging_dir.mkdir(parents=True, exist_ok=True)
    log_dir = data_root / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    log_file = log_dir / f"ota-update-{role.lower()}.log"

    # Extract deploy/deploy.ps1 from the release zip
    extracted_deploy = staging_dir / "deploy" / "deploy.ps1"
    with zipfile.ZipFile(pkg, "r") as zf:
        # Entry names are "/"-separated per APPNOTE, but archives produced by .NET
        # Framework's ZipFile::CreateFromDirectory on Windows use "\" instead (this is how
        # v1.1.0 shipped). Normalize both layouts before matching.
        deploy_members = [(m, m.replace("\\", "/")) for m in zf.namelist()]
        deploy_members = [(m, n) for m, n in deploy_members if n.startswith("deploy/") and not n.endswith("/")]
        if not any(normalized == "deploy/deploy.ps1" for _, normalized in deploy_members):
            raise ValueError(f"Release archive {pkg.name} is missing deploy/deploy.ps1")
        for member, normalized in deploy_members:
            try:
                target = safe_join(staging_dir, normalized)
            except UnsafePathError:
                logger.warning("Skipping unsafe archive member %r in %s", member, pkg.name)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(member) as src, open(target, "wb") as dst:
                dst.write(src.read())

    if role not in ("Cart", "Pit"):
        raise ValueError(f"Unknown role: {role!r}")

    def ps_quote(value: object) -> str:
        """Single-quoted PowerShell literal: a ' inside a path must not end the string."""
        return "'" + str(value).replace("'", "''") + "'"

    runner_ps1 = staging_dir / f"run-ota-{role.lower()}.ps1"
    runner_body = (
        "$ErrorActionPreference = 'Continue'\n"
        "Start-Sleep -Seconds 2\n"
        f"$logFile = {ps_quote(log_file)}\n"
        f"$pkgPath = {ps_quote(pkg)}\n"
        f"('[' + (Get-Date).ToString('s') + '] Starting OTA deploy for {role} from ' + $pkgPath)"
        " | Out-File -FilePath $logFile -Append -Encoding ascii\n"
        f"& powershell.exe -NoProfile -ExecutionPolicy Bypass -File {ps_quote(extracted_deploy)} "
        f"-Role {role} -Package $pkgPath -InstallRoot {ps_quote(install_root)} "
        f"-DataRoot {ps_quote(data_root)} *>> $logFile\n"
        "$code = $LASTEXITCODE\n"
        "'[' + (Get-Date).ToString('s') + '] OTA deploy exited with code ' + $code | Out-File -FilePath $logFile -Append -Encoding ascii\n"
    )
    runner_ps1.write_text(runner_body, encoding="utf-8")

    if platform.system() != "Windows":
        raise RuntimeError("Detached Win11 OTA deploy is only supported on Windows.")

    _spawn_detached_powershell(runner_ps1, staging_dir)
    logger.info("Spawned detached OTA deploy runner for %s (log: %s)", role, log_file)
    return log_file


RestartExecutor = Callable[[str, str], None]


def launch_detached_service_restart(role: Literal["Cart", "Pit"], install_root: str) -> None:
    """Spawn a detached hidden PowerShell runner to restart the Cart Hub or Pit Agent service."""
    if role not in ("Cart", "Pit"):
        raise ValueError(f"Unknown role: {role!r}")
    if platform.system() != "Windows":
        raise RuntimeError("Service restart is only supported on Windows.")

    target_name = "Team118-CartHub" if role == "Cart" else "Team118-PitAgent"
    probe_cmd = (
        f"if (Get-Service -Name '{target_name}' -ErrorAction SilentlyContinue) {{ 'service' }} "
        f"elseif (Get-ScheduledTask -TaskName '{target_name}' -ErrorAction SilentlyContinue) {{ 'task' }} "
        f"else {{ 'none' }}"
    )
    proc = subprocess.run(
        ["powershell.exe", "-NoProfile", "-Command", probe_cmd],
        capture_output=True,
        text=True,
        timeout=8,
        check=False,
    )
    kind = proc.stdout.strip().splitlines()[-1].strip() if proc.returncode == 0 and proc.stdout.strip() else "none"
    if kind not in ("service", "task"):
        raise RuntimeError(
            f"Neither Windows service nor scheduled task '{target_name}' is installed."
        )

    runner_dir = Path(tempfile.gettempdir())
    runner_ps1 = runner_dir / f"team118-restart-{role.lower()}.ps1"
    runner_body = (
        "$ErrorActionPreference = 'Continue'\n"
        "Start-Sleep -Milliseconds 800\n"
        f"$svc = Get-Service -Name '{target_name}' -ErrorAction SilentlyContinue\n"
        "if ($svc) {\n"
        f"    Restart-Service -Name '{target_name}' -Force\n"
        "} else {\n"
        f"    $task = Get-ScheduledTask -TaskName '{target_name}' -ErrorAction SilentlyContinue\n"
        "    if ($task) {\n"
        f"        Stop-ScheduledTask -TaskName '{target_name}' -ErrorAction SilentlyContinue\n"
        "        Start-Sleep -Milliseconds 300\n"
        f"        Start-ScheduledTask -TaskName '{target_name}'\n"
        "    }\n"
        "}\n"
    )
    runner_ps1.write_text(runner_body, encoding="utf-8")
    _spawn_detached_powershell(runner_ps1, runner_dir)
    logger.info("Spawned detached service restart for %s (%s, install_root=%s)", role, target_name, install_root)


_DPAPI_TOKEN_CACHE: dict[Path, tuple[int, int, str]] = {}


def read_local_github_token(
    explicit_token_file: str | Path | None = None,
    *,
    allow_gh_cli: bool = False,
) -> str:
    """Resolve a GitHub token for private-repo OTA downloads.

    Resolution order:
    1. ``GITHUB_TOKEN`` / ``GH_TOKEN`` environment variables
    2. Explicit ``github_token_file`` (or ``C:\\ProgramData\\Team118\\github-token.txt``)
    3. User Windows DPAPI encrypted token at ``%LOCALAPPDATA%\\Team118\\github-token.dat``
    4. Optional ``gh auth token`` fallback ONLY when ``allow_gh_cli=True`` (disabled by default
       for background services so a developer's broad personal CLI token isn't handed to a daemon)
    """
    for env_key in ("GITHUB_TOKEN", "GH_TOKEN"):
        val = os.environ.get(env_key, "").strip()
        if val:
            return val

    candidate_files: list[Path] = []
    if explicit_token_file:
        candidate_files.append(Path(explicit_token_file))
    if platform.system() == "Windows":
        candidate_files.append(Path(r"C:\ProgramData\Team118\github-token.txt"))

    for token_file in candidate_files:
        if token_file.is_file():
            try:
                tok = token_file.read_text(encoding="utf-8-sig").strip()
                if tok:
                    return tok
            except OSError:
                continue

    # Try per-user Windows DPAPI encrypted token written by install.ps1
    if platform.system() == "Windows":
        local_app = os.environ.get("LOCALAPPDATA", "")
        if local_app:
            dat_path = Path(local_app) / "Team118" / "github-token.dat"
            if dat_path.is_file():
                try:
                    st = dat_path.stat()
                    cached = _DPAPI_TOKEN_CACHE.get(dat_path)
                    if cached is not None and cached[0] == st.st_mtime_ns and cached[1] == st.st_size:
                        return cached[2]
                    ps_cmd = (
                        f"$enc = (Get-Content -Path '{str(dat_path)}' -Raw).Trim(); "
                        "$sec = ConvertTo-SecureString $enc; "
                        "$b = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($sec); "
                        "[Runtime.InteropServices.Marshal]::PtrToStringAuto($b)"
                    )
                    proc = subprocess.run(
                        ["powershell.exe", "-NoProfile", "-Command", ps_cmd],
                        capture_output=True,
                        text=True,
                        timeout=8,
                        check=False,
                    )
                    if proc.returncode == 0 and proc.stdout.strip():
                        tok = proc.stdout.strip()
                        _DPAPI_TOKEN_CACHE[dat_path] = (st.st_mtime_ns, st.st_size, tok)
                        return tok
                except Exception:
                    pass

    # Explicit opt-in only (never enabled automatically for the background Pit Agent service)
    if allow_gh_cli:
        try:
            proc = subprocess.run(
                ["gh", "auth", "token"],
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
            if proc.returncode == 0 and proc.stdout.strip():
                return proc.stdout.strip().splitlines()[0].strip()
        except Exception:
            pass

    return ""
