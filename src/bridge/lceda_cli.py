"""Safe Python wrapper for JLCEDA Pro (`lceda-pro`) desktop CLI with automatic project staging."""

from __future__ import annotations

import base64
import errno
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator, Literal


class EdaCliError(RuntimeError):
    """Raised when `lceda-pro` returns ok:false or non-JSON / non-zero output."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "CLI_ERROR",
        command: list[str] | None = None,
        raw: Any = None,
    ) -> None:
        super().__init__(f"[{code}] {message}")
        self.code = code
        self.message = message
        self.command = command or []
        self.raw = raw


@dataclass(frozen=True)
class SessionInfo:
    session_id: str
    render_id: str | None
    path: str | None
    headless: bool


@dataclass(frozen=True)
class StagedSession:
    session: SessionInfo
    staged_eprj3_file: Path
    staged_project_dir: Path
    was_staged: bool


@dataclass(frozen=True)
class ProjectRef:
    kind: Literal["cloud", "epro", "eprj3"]
    cloud_uuid: str | None = None
    path: Path | None = None


@dataclass(frozen=True)
class CloudTeamInfo:
    uuid: str
    name: str
    identity: int | None = None


@dataclass(frozen=True)
class CloudProjectInfo:
    uuid: str
    friendly_name: str
    team_uuid: str
    folder_uuid: str | None = None
    item_type: str = "Project"


@dataclass(frozen=True)
class CloudSession:
    session: SessionInfo
    project_uuid: str
    friendly_name: str
    team_uuid: str
    created_new: bool = False


def is_cloud_project_ref(project_ref: str | Path) -> bool:
    """Return True when `project_ref` uses the `cloud:<uuid>` URI scheme."""
    return isinstance(project_ref, str) and project_ref.strip().lower().startswith("cloud:")


def extract_cloud_uuid(project_ref: str | Path) -> str | None:
    """Extract the JLCEDA Cloud project UUID from a `cloud:<uuid>` reference."""
    if not is_cloud_project_ref(project_ref):
        return None
    raw = str(project_ref).strip()
    uuid_part = raw.split(":", 1)[1].strip()
    return uuid_part or None


def sanitize_cloud_project_slug(name: str, *, default_prefix: str = "zhibu-board") -> str:
    """Sanitize a friendly name into a JLCEDA Cloud-legal `projectName` (`[a-zA-Z0-9-]`)."""
    ascii_only = re.sub(r"[^A-Za-z0-9-]+", "-", name or "").strip("-")
    ascii_only = re.sub(r"-{2,}", "-", ascii_only)
    if len(ascii_only) < 4:
        ascii_only = f"{default_prefix}-{ascii_only}" if ascii_only else default_prefix
    return ascii_only[:48].strip("-") or default_prefix


def parse_project_ref(project_ref: str | Path) -> ProjectRef:
    """Classify a user-supplied project reference as `cloud:<uuid>`, `.epro`/`.epro2`, or `.eprj3`."""
    cloud_uuid = extract_cloud_uuid(project_ref)
    if cloud_uuid is not None:
        return ProjectRef(kind="cloud", cloud_uuid=cloud_uuid, path=None)
    p = Path(project_ref).resolve()
    if p.is_file() and p.suffix.lower() in {".epro", ".epro2"}:
        return ProjectRef(kind="epro", cloud_uuid=None, path=p)
    _, eprj3_file = resolve_eprj3_entry(project_ref)
    return ProjectRef(kind="eprj3", cloud_uuid=None, path=eprj3_file.resolve())


def normalize_eda_path(path: str | Path) -> str:
    """Always use forward slashes when passing paths to `lceda-pro` or editor JS."""
    return str(Path(path).resolve()).replace("\\", "/")


def resolve_eprj3_entry(project_path: str | Path) -> tuple[Path, Path]:
    """Resolve a user-supplied `.eprj3` file or its containing project directory.

    Returns `(project_dir, eprj3_file)`.
    """
    p = Path(project_path).resolve()
    if p.is_file() and p.suffix.lower() == ".eprj3":
        return p.parent, p
    if p.is_dir():
        candidates = sorted(p.glob("*.eprj3"))
        if len(candidates) == 1:
            return p, candidates[0]
        if len(candidates) > 1:
            preferred = p / f"{p.name}.eprj3"
            if preferred.exists():
                return p, preferred
            return p, candidates[0]
    raise FileNotFoundError(
        f"Could not find a valid `.eprj3` project manifest at: {project_path}"
    )


@dataclass(frozen=True)
class EdaDetectionResult:
    found: bool
    executable: str | None
    distribution: str | None  # "lceda-pro" | "easyeda-pro"
    edition: str | None       # "mainland" | "international"
    product: str | None       # "JLCEDA Pro" | "EasyEDA Pro"
    on_path: bool
    source: str               # "explicit" | "env" | "path" | "default_install" | "missing"


def parse_version_tuple(version_str: str) -> tuple[int, int, int] | None:
    """Extract (major, minor, patch) semver tuple from a JLCEDA/EasyEDA version string."""
    if not version_str:
        return None
    m = re.search(r"(\d+)\.(\d+)\.(\d+)", version_str)
    if not m:
        return None
    return (int(m.group(1)), int(m.group(2)), int(m.group(3)))


def _infer_distribution(executable: str) -> tuple[str, str, str]:
    low = Path(executable).name.lower()
    if "easyeda" in low:
        return ("easyeda-pro", "international", "EasyEDA Pro")
    return ("lceda-pro", "mainland", "JLCEDA Pro")


def _default_eda_candidate_paths() -> list[Path]:
    """Known standard installation paths for lceda-pro (mainland) and easyeda-pro (international)."""
    candidates: list[Path] = []
    if os.name == "nt":
        prog_files = [
            Path(os.environ.get("ProgramFiles", "C:/Program Files")),
            Path(os.environ.get("ProgramFiles(x86)", "C:/Program Files (x86)")),
            Path(os.environ.get("LOCALAPPDATA", str(Path.home() / "AppData/Local"))) / "Programs",
        ]
        for base in prog_files:
            candidates.append(base / "lceda-pro" / "lceda-pro.exe")
            candidates.append(base / "easyeda-pro" / "easyeda-pro.exe")
            candidates.append(base / "JLCEDA Pro" / "lceda-pro.exe")
            candidates.append(base / "EasyEDA Pro" / "easyeda-pro.exe")
    else:
        # macOS & Linux standard locations
        candidates.extend(
            [
                Path("/Applications/JLCEDA Pro.app/Contents/MacOS/lceda-pro"),
                Path("/Applications/EasyEDA Pro.app/Contents/MacOS/easyeda-pro"),
                Path("/opt/lceda-pro/lceda-pro"),
                Path("/opt/easyeda-pro/easyeda-pro"),
                Path("/usr/local/bin/lceda-pro"),
                Path("/usr/local/bin/easyeda-pro"),
            ]
        )
    return candidates


def detect_eda_executable(
    explicit: str | None = None,
    *,
    candidate_paths: list[Path] | None = None,
) -> EdaDetectionResult:
    """Auto-detect JLCEDA Pro (`lceda-pro`) or EasyEDA Pro (`easyeda-pro`) desktop CLI."""
    if explicit:
        resolved = shutil.which(explicit) or explicit
        dist, edition, product = _infer_distribution(resolved)
        on_path = shutil.which(explicit) is not None
        exists = on_path or Path(resolved).is_file()
        return EdaDetectionResult(
            found=exists,
            executable=resolved if exists else explicit,
            distribution=dist,
            edition=edition,
            product=product,
            on_path=on_path,
            source="explicit" if exists else "missing",
        )

    for env_key in ("LCEDA_PRO_BIN", "EASYEDA_PRO_BIN"):
        env_val = os.environ.get(env_key, "").strip()
        if not env_val:
            continue
        resolved = shutil.which(env_val) or env_val
        if Path(resolved).is_file() or shutil.which(env_val):
            dist, edition, product = _infer_distribution(resolved)
            return EdaDetectionResult(
                found=True,
                executable=resolved,
                distribution=dist,
                edition=edition,
                product=product,
                on_path=shutil.which(env_val) is not None,
                source="env",
            )

    for cmd_name in ("lceda-pro", "easyeda-pro"):
        which_path = shutil.which(cmd_name)
        if which_path:
            dist, edition, product = _infer_distribution(which_path)
            return EdaDetectionResult(
                found=True,
                executable=which_path,
                distribution=dist,
                edition=edition,
                product=product,
                on_path=True,
                source="path",
            )

    paths_to_check = _default_eda_candidate_paths() if candidate_paths is None else candidate_paths
    for cand in paths_to_check:
        if cand.is_file():
            dist, edition, product = _infer_distribution(str(cand))
            return EdaDetectionResult(
                found=True,
                executable=str(cand),
                distribution=dist,
                edition=edition,
                product=product,
                on_path=False,
                source="default_install",
            )

    return EdaDetectionResult(
        found=False,
        executable=None,
        distribution=None,
        edition=None,
        product=None,
        on_path=False,
        source="missing",
    )


def discover_allowed_project_roots(edition: str | None = None) -> list[Path]:
    """Read JLCEDA Pro / EasyEDA Pro `APP_PROJECT_DIR` roots from local config.json."""
    roots: list[Path] = []
    mainland_cfg = Path.home() / "Documents" / "LCEDA-Pro" / "config.json"
    intl_cfg = Path.home() / "Documents" / "EasyEDA-Pro" / "config.json"
    config_candidates = (
        [intl_cfg, mainland_cfg] if edition == "international" else [mainland_cfg, intl_cfg]
    )
    for cfg_path in config_candidates:
        if cfg_path.exists():
            try:
                cfg = json.loads(cfg_path.read_text(encoding="utf-8", errors="replace"))
                for raw_dir in cfg.get("APP_PROJECT_DIR", []) or []:
                    d = Path(raw_dir)
                    if d.exists() and d.resolve() not in roots:
                        roots.append(d.resolve())
            except Exception:
                pass
    default_dirs = (
        [
            (Path.home() / "Documents" / "EasyEDA-Pro" / "projects").resolve(),
            (Path.home() / "Documents" / "LCEDA-Pro" / "projects").resolve(),
        ]
        if edition == "international"
        else [
            (Path.home() / "Documents" / "LCEDA-Pro" / "projects").resolve(),
            (Path.home() / "Documents" / "EasyEDA-Pro" / "projects").resolve(),
        ]
    )
    for d in default_dirs:
        if d.exists() and d not in roots:
            roots.append(d)
    return roots


def is_under_any_root(path: Path, roots: list[Path]) -> bool:
    resolved = path.resolve()
    for root in roots:
        try:
            resolved.relative_to(root.resolve())
            return True
        except ValueError:
            continue
    return False


class LcedaCli:
    """Drives `lceda-pro` or `easyeda-pro` over subprocess with strict JSON envelope checking."""

    def __init__(self, executable: str | None = None) -> None:
        self.detection = detect_eda_executable(explicit=executable)
        self.executable = self.detection.executable or executable or "lceda-pro"
        self._cached_version: str | None = None

    def _run_raw(self, args: list[str], timeout_sec: float = 60.0) -> subprocess.CompletedProcess[str]:
        cmd = [self.executable, *args]
        try:
            return subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout_sec,
            )
        except FileNotFoundError as exc:
            if getattr(exc, "winerror", None) == 206 or getattr(exc, "errno", None) == errno.ENAMETOOLONG:
                raise EdaCliError(
                    "OS command-line length limit exceeded while invoking EDA CLI (WinError 206 / ENAMETOOLONG).",
                    code="COMMAND_TOO_LONG",
                    command=cmd[:6],
                ) from exc
            raise EdaCliError(
                f"Cannot find executable '{self.executable}'. Ensure JLCEDA Pro V4.1.70+ is installed and on PATH.",
                code="CLI_NOT_FOUND",
                command=cmd,
            ) from exc
        except OSError as exc:
            if getattr(exc, "winerror", None) == 206 or getattr(exc, "errno", None) == errno.ENAMETOOLONG:
                raise EdaCliError(
                    "OS command-line length limit exceeded while invoking EDA CLI (WinError 206 / ENAMETOOLONG).",
                    code="COMMAND_TOO_LONG",
                    command=cmd[:6],
                ) from exc
            raise
        except subprocess.TimeoutExpired as exc:
            raise EdaCliError(
                f"Command timed out after {timeout_sec}s: {' '.join(cmd)}",
                code="SUBPROCESS_TIMEOUT",
                command=cmd,
            ) from exc

    def _run_json(self, args: list[str], timeout_sec: float = 60.0) -> dict[str, Any]:
        proc = self._run_raw(args, timeout_sec=timeout_sec)
        stdout = (proc.stdout or "").strip()
        if not stdout:
            raise EdaCliError(
                f"Empty stdout (rc={proc.returncode}): {(proc.stderr or '').strip()}",
                code="EMPTY_OUTPUT",
                command=[self.executable, *args],
            )
        try:
            payload = json.loads(stdout)
        except json.JSONDecodeError as exc:
            raise EdaCliError(
                f"Invalid JSON from lceda-pro (rc={proc.returncode}): {stdout[:400]}",
                code="INVALID_JSON",
                command=[self.executable, *args],
                raw=stdout,
            ) from exc
        if not isinstance(payload, dict) or not payload.get("ok"):
            err = payload.get("error", {}) if isinstance(payload, dict) else {}
            raise EdaCliError(
                str(err.get("message") or payload),
                code=str(err.get("code") or "CLI_FAILED"),
                command=[self.executable, *args],
                raw=payload,
            )
        return payload

    def get_version(self) -> str:
        """Read JLCEDA Pro version from `--help` header or doctor bridgeVersion."""
        if self._cached_version:
            return self._cached_version
        proc = self._run_raw(["--help"], timeout_sec=20.0)
        head = "\n".join((proc.stdout or "").splitlines()[:5])
        match = re.search(r"(\d+\.\d+\.\d+(?:\.[0-9a-fA-F]+)?)", head)
        if match:
            self._cached_version = match.group(1)
            return self._cached_version
        try:
            doc = self.doctor()
            if doc.get("bridgeVersion"):
                self._cached_version = str(doc["bridgeVersion"])
                return self._cached_version
        except EdaCliError:
            pass
        self._cached_version = "unknown"
        return self._cached_version

    def doctor(self) -> dict[str, Any]:
        return self._run_json(["doctor"], timeout_sec=20.0)["value"]

    def mode_query(self) -> str:
        return str(self._run_json(["mode", "query"], timeout_sec=20.0)["value"]["mode"])

    def session_list(self) -> list[dict[str, Any]]:
        return list(self._run_json(["session", "list"], timeout_sec=20.0)["value"])

    def open_session(
        self,
        project_path: str | Path | None = None,
        *,
        headless: bool = True,
        timeout_sec: float = 90.0,
    ) -> SessionInfo:
        args = ["open", "--headless", "true" if headless else "false"]
        if project_path is not None:
            args += ["--path", normalize_eda_path(project_path)]
        val = self._run_json(args, timeout_sec=timeout_sec)["value"]
        return SessionInfo(
            session_id=str(val["sessionId"]),
            render_id=str(val["renderId"]) if val.get("renderId") is not None else None,
            path=val.get("path"),
            headless=bool(val.get("headless", headless)),
        )

    def close_session(self, session_id: str, *, destroy: bool = True) -> dict[str, Any]:
        args = ["session", "close", "--session", str(session_id)]
        if destroy:
            args.append("--destroy")
        return self._run_json(args, timeout_sec=30.0)["value"]

    @contextmanager
    def session(
        self,
        project_path: str | Path | None = None,
        *,
        headless: bool = True,
        destroy_on_exit: bool = True,
    ) -> Iterator[SessionInfo]:
        """Context manager guaranteeing CLI-opened sessions are destroyed on exit."""
        info = self.open_session(project_path, headless=headless)
        try:
            yield info
        finally:
            try:
                self.close_session(info.session_id, destroy=destroy_on_exit)
            except EdaCliError:
                pass

    @contextmanager
    def open_eprj3(
        self,
        project_path: str | Path,
        *,
        write_back_dir: str | Path | None = None,
        headless: bool = True,
        force_stage_copy: bool = True,
        keep_open: bool = False,
        persist_in_eda_projects: bool = False,
        live_project_name: str | None = None,
    ) -> Iterator[StagedSession]:
        """Open any `.eprj3` project safely even if it lives outside `APP_PROJECT_DIR`.

        When `persist_in_eda_projects=True` or `keep_open=True`, creates/updates a named review
        project directly inside `<APP_PROJECT_DIR>/<live_project_name>/` so the user can open and
        inspect the finished board directly inside JLCEDA Pro Desktop (while still syncing a copy
        to `write_back_dir` for build artifacts/reports).
        """
        src_dir, src_eprj3 = resolve_eprj3_entry(project_path)
        roots = discover_allowed_project_roots(edition=self.detection.edition)
        persist_named = bool(persist_in_eda_projects or keep_open)
        need_stage = force_stage_copy or persist_named or not is_under_any_root(src_eprj3, roots)

        stage_parent: Path | None = None
        if need_stage:
            if not roots:
                raise EdaCliError(
                    "Could not locate JLCEDA Pro APP_PROJECT_DIR root for project staging.",
                    code="NO_PROJECT_ROOT",
                )
            stage_root = roots[0]
            if persist_named:
                safe_name = re.sub(r"[^A-Za-z0-9_-]", "-", live_project_name or f"zhibu-{src_dir.name}")
                staged_dir = stage_root / safe_name
                if staged_dir.exists():
                    try:
                        shutil.rmtree(staged_dir)
                    except OSError:
                        # Existing folder may be held open in a live JLCEDA Pro window; pick a clean suffixed name
                        suffix = datetime.now(timezone.utc).strftime("%H%M%S")
                        staged_dir = stage_root / f"{safe_name}-{suffix}"
                staged_dir.parent.mkdir(parents=True, exist_ok=True)
                shutil.copytree(src_dir, staged_dir)
                target_eprj3 = staged_dir / src_eprj3.name
                stage_parent = None  # Persistent JLCEDA review project: keep on disk after exit!
            else:
                stage_parent = stage_root / f"_zhibu_stage_{uuid.uuid4().hex[:10]}"
                staged_dir = stage_parent / src_dir.name
                staged_dir.parent.mkdir(parents=True, exist_ok=True)
                shutil.copytree(src_dir, staged_dir)
                target_eprj3 = staged_dir / src_eprj3.name
        else:
            staged_dir = src_dir
            target_eprj3 = src_eprj3

        session_info: SessionInfo | None = None
        last_mount_err: Exception | None = None
        for attempt in range(1, 4):
            cand = self.open_session(target_eprj3, headless=headless)
            try:
                mounted = self.invoke_code(
                    cand.session_id,
                    """
for (let i = 0; i < 30; i++) {
  await eda.dmt_Project.waitForReady(undefined, 2000);
  const p = await eda.dmt_Project.getCurrentProjectInfo();
  if (p && p.uuid) return true;
  await new Promise((r) => setTimeout(r, 60));
}
return false;
""",
                    timeout_ms=20000,
                )
                if mounted:
                    session_info = cand
                    break
                last_mount_err = EdaCliError(
                    f"Project did not mount in session (attempt {attempt}/3): {target_eprj3}",
                    code="PROJECT_NOT_MOUNTED",
                )
            except Exception as exc:
                last_mount_err = exc
            try:
                self.close_session(cand.session_id, destroy=True)
            except EdaCliError:
                pass
            time.sleep(0.8)

        if session_info is None:
            if stage_parent is not None:
                shutil.rmtree(stage_parent, ignore_errors=True)
            raise last_mount_err or EdaCliError("Failed to mount .eprj3 session after 3 attempts.", code="PROJECT_NOT_MOUNTED")

        try:
            yield StagedSession(
                session=session_info,
                staged_eprj3_file=target_eprj3,
                staged_project_dir=staged_dir,
                was_staged=need_stage,
            )
        finally:
            if not keep_open:
                try:
                    self.close_session(session_info.session_id, destroy=True)
                except EdaCliError:
                    pass
                time.sleep(0.15)
            else:
                time.sleep(0.25)
            if write_back_dir is not None:
                dest = Path(write_back_dir).resolve()
                if dest.exists():
                    shutil.rmtree(dest)
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copytree(staged_dir, dest)
            if stage_parent is not None:
                shutil.rmtree(stage_parent, ignore_errors=True)

    def invoke_file(
        self,
        session_id: str,
        script_path: str | Path,
        *,
        args: dict[str, Any] | None = None,
        timeout_ms: int = 60000,
    ) -> Any:
        target_script = Path(script_path)
        tmp_wrapper: Path | None = None
        args_json: str | None = None

        if args is not None:
            if not isinstance(args, dict):
                raise ValueError("lceda-pro invoke --args requires a JSON object (dict).")
            args_json = json.dumps(args, ensure_ascii=False, separators=(",", ":"))

        # Guard against Windows 32,767-char CreateProcess limit (WinError 206 / ENAMETOOLONG):
        # inline large args payloads into a temporary wrapper --code-file instead of CLI --args.
        if args_json is not None and len(args_json) > 12000:
            safe_json = args_json.replace("\u2028", "\\u2028").replace("\u2029", "\\u2029")
            orig_src = target_script.read_text(encoding="utf-8")
            wrapped = (
                "return await (async (__CLI__) => {\n"
                f"{orig_src}\n"
                f"}})({{ ...(typeof __CLI__ !== 'undefined' ? __CLI__ : {{}}), args: {safe_json} }});\n"
            )
            with tempfile.NamedTemporaryFile(
                mode="w", suffix=".js", encoding="utf-8", delete=False
            ) as tmp:
                tmp.write(wrapped)
                tmp_wrapper = Path(tmp.name)
            effective_script = tmp_wrapper
            pass_cli_args = False
        else:
            effective_script = target_script
            pass_cli_args = args_json is not None

        cmd_args = [
            "invoke",
            "--session",
            str(session_id),
            "--code-file",
            normalize_eda_path(effective_script),
            "--timeout",
            str(int(timeout_ms)),
        ]
        if pass_cli_args and args_json is not None:
            cmd_args += ["--args", args_json]

        timeout_sec = max(30.0, timeout_ms / 1000.0 + 20.0)
        try:
            payload = self._run_json(cmd_args, timeout_sec=timeout_sec)
            return payload.get("value")
        finally:
            if tmp_wrapper is not None:
                tmp_wrapper.unlink(missing_ok=True)

    def invoke_code(
        self,
        session_id: str,
        code: str,
        *,
        args: dict[str, Any] | None = None,
        timeout_ms: int = 60000,
    ) -> Any:
        """Always pass JS code via a temporary `--code-file` to avoid Windows 32KB CLI limit."""
        with tempfile.NamedTemporaryFile(
            mode="w", suffix=".js", encoding="utf-8", delete=False
        ) as tmp:
            tmp.write(code)
            tmp_path = Path(tmp.name)
        try:
            return self.invoke_file(session_id, tmp_path, args=args, timeout_ms=timeout_ms)
        finally:
            tmp_path.unlink(missing_ok=True)

    def format_validate(self, file_path: str | Path) -> dict[str, Any]:
        return self._run_json(
            ["format", "validate", "--file", normalize_eda_path(file_path)],
            timeout_sec=30.0,
        )["value"]

    # ------------------------------------------------------------------
    # JLCEDA Cloud (ONLINE mode) project primitives
    # ------------------------------------------------------------------
    @staticmethod
    def _wait_online_teams_js(team_hint: str | None = None) -> str:
        hint_json = json.dumps(team_hint or "")
        return f"""
const __isOnline = Boolean(
  eda.sys_Environment &&
  typeof eda.sys_Environment.isOnlineMode === 'function' &&
  eda.sys_Environment.isOnlineMode()
);
if (!__isOnline) {{
  throw new Error('Session is NOT in JLCEDA ONLINE mode (isOnlineMode=false). Restart JLCEDA Pro in ONLINE mode and avoid opening local .eprj3 paths.');
}}
let __teams = null;
for (let __i = 0; __i < 45; __i++) {{
  try {{
    const __t = await eda.dmt_Team.getAllTeamsInfo();
    if (Array.isArray(__t) && __t.length > 0) {{
      const __cloudOnly = __t.filter((x) => x && x.uuid && !/^[A-Za-z]:[\\\\/]|^\\//.test(String(x.uuid)));
      if (__cloudOnly.length > 0) {{ __teams = __cloudOnly; break; }}
    }}
  }} catch (e) {{}}
  await new Promise((r) => setTimeout(r, 250));
}}
if (!__teams || __teams.length === 0) {{
  throw new Error('JLCEDA Cloud teams unavailable. Confirm desktop client is in ONLINE mode and signed in.');
}}
const __hint = {hint_json}.trim().toLowerCase();
let __selectedTeam = null;
if (__hint) {{
  __selectedTeam = __teams.find((t) => String(t.uuid || '').toLowerCase() === __hint)
    || __teams.find((t) => String(t.name || '').toLowerCase().includes(__hint));
}}
if (!__selectedTeam) {{
  __selectedTeam = __teams.find((t) => /personal|个人/i.test(String(t.name || ''))) || __teams[0];
}}
"""

    def list_cloud_teams(self, *, session_id: str | None = None) -> list[CloudTeamInfo]:
        code = self._wait_online_teams_js() + "\nreturn __teams;"
        raw = None
        if session_id is not None:
            raw = self.invoke_code(session_id, code, timeout_ms=60000)
        else:
            last_exc: Exception | None = None
            for attempt in range(2):
                try:
                    with self.session(None, headless=True) as sess:
                        raw = self.invoke_code(sess.session_id, code, timeout_ms=60000)
                    last_exc = None
                    break
                except EdaCliError as exc:
                    last_exc = exc
                    if exc.code != "REQUEST_TIMEOUT" or attempt == 1:
                        raise
                    time.sleep(1.0)
            if last_exc is not None:
                raise last_exc
        teams: list[CloudTeamInfo] = []
        for item in raw or []:
            if isinstance(item, dict) and item.get("uuid"):
                teams.append(
                    CloudTeamInfo(
                        uuid=str(item["uuid"]),
                        name=str(item.get("name") or "Personal"),
                        identity=int(item["identity"]) if isinstance(item.get("identity"), int) else None,
                    )
                )
        return teams

    def get_active_user_project(self) -> dict[str, Any] | None:
        """Read-only inspection of the active project open in the user's running JLCEDA Pro window.

        NEVER closes, navigates, or modifies `origin: "user"` sessions.
        """
        sessions = self.session_list()
        user_sessions = [
            s
            for s in sessions
            if isinstance(s, dict)
            and s.get("status") == "alive"
            and s.get("origin") == "user"
            and s.get("sessionId")
        ]
        if not user_sessions:
            return None

        probe_js = """
const isOnlineMode = Boolean(
  eda.sys_Environment &&
  typeof eda.sys_Environment.isOnlineMode === 'function' &&
  eda.sys_Environment.isOnlineMode()
);
const proj = await eda.dmt_Project.getCurrentProjectInfo();
if (!proj || !proj.uuid) return { isOnlineMode, uuid: null };
const pcbs = (await eda.dmt_Pcb.getAllPcbsInfo()) || [];
const schs = (await eda.dmt_Schematic.getAllSchematicsInfo()) || [];
const boardName = (pcbs[0] && (pcbs[0].parentBoardName || pcbs[0].name)) || 'Board1';
return {
  isOnlineMode,
  uuid: String(proj.uuid),
  friendlyName: String(proj.friendlyName || proj.name || proj.uuid),
  teamUuid: String(proj.teamUuid || ''),
  boardName: String(boardName),
  pcbCount: pcbs.length,
  schematicCount: schs.length,
};
"""
        for s in user_sessions:
            sid = str(s["sessionId"])
            try:
                info = self.invoke_code(sid, probe_js, timeout_ms=15000)
            except Exception:
                continue
            if not isinstance(info, dict) or not info.get("uuid"):
                continue
            is_online = bool(info.get("isOnlineMode"))
            raw_path = s.get("path")
            ref = f"cloud:{info['uuid']}" if is_online else (str(raw_path).replace("\\", "/") if raw_path else str(info["uuid"]))
            return {
                "session_id": sid,
                "is_online_mode": is_online,
                "uuid": str(info["uuid"]),
                "ref": ref,
                "friendly_name": str(info.get("friendlyName") or info["uuid"]),
                "team_uuid": str(info.get("teamUuid") or ""),
                "board_name": str(info.get("boardName") or "Board1"),
                "pcb_count": int(info.get("pcbCount") or 0),
                "schematic_count": int(info.get("schematicCount") or 0),
                "local_path": str(raw_path).replace("\\", "/") if raw_path else None,
            }
        return None

    def list_cloud_projects(
        self,
        *,
        team_hint: str | None = None,
        limit: int = 50,
        session_id: str | None = None,
    ) -> list[CloudProjectInfo]:
        code = (
            self._wait_online_teams_js(team_hint)
            + f"""
let uuids = [];
for (let attempt = 0; attempt < 6; attempt++) {{
  uuids = (await eda.dmt_Project.getAllProjectsUuid(__selectedTeam.uuid)) || [];
  if (uuids.length > 0) break;
  await new Promise((r) => setTimeout(r, 400));
}}
const cap = Math.max(1, Number({int(limit)}));
const out = [];
for (const u of uuids.slice(0, cap)) {{
  try {{
    const info = await eda.dmt_Project.getProjectInfo(u);
    if (info && info.uuid) out.push(info);
  }} catch (_) {{}}
}}
return {{ team: __selectedTeam, total: uuids.length, projects: out }};
"""
        )
        if session_id is not None:
            res = self.invoke_code(session_id, code, timeout_ms=60000)
        else:
            with self.session(None, headless=True) as sess:
                res = self.invoke_code(sess.session_id, code, timeout_ms=60000)
        projects: list[CloudProjectInfo] = []
        for p in (res or {}).get("projects") or []:
            if isinstance(p, dict) and p.get("uuid"):
                projects.append(
                    CloudProjectInfo(
                        uuid=str(p["uuid"]),
                        friendly_name=str(p.get("friendlyName") or p["uuid"]),
                        team_uuid=str(p.get("teamUuid") or ""),
                        folder_uuid=str(p["folderUuid"]) if p.get("folderUuid") else None,
                        item_type=str(p.get("itemType") or "Project"),
                    )
                )
        return projects

    def export_session_to_epro2(
        self,
        session_id: str,
        out_epro2: str | Path,
        *,
        export_name: str = "zhibu-export",
    ) -> Path:
        code = f"""
let info = null;
for (let i = 0; i < 30; i++) {{
  await eda.dmt_Project.waitForReady(undefined, 2000);
  info = await eda.dmt_Project.getCurrentProjectInfo();
  if (info && info.uuid) break;
  await new Promise((r) => setTimeout(r, 100));
}}
if (!info || !info.uuid) throw new Error('No active project mounted for .epro2 export.');
const name = {json.dumps(export_name)};
let f = null;
try {{
  f = await eda.sys_FileManager.getProjectFile(name);
}} catch (_) {{
  f = await eda.sys_FileManager.getProjectFileByProjectUuid(info.uuid, name);
}}
if (!f) throw new Error('getProjectFile returned empty.');
const b64 = await new Promise((resolve, reject) => {{
  const reader = new FileReader();
  reader.onload = () => resolve(String(reader.result || '').split(',')[1] || '');
  reader.onerror = () => reject(new Error('FileReader failed during .epro2 export.'));
  reader.readAsDataURL(f);
}});
return {{ fileName: f.name, size: f.size, b64 }};
"""
        res = self.invoke_code(session_id, code, timeout_ms=90000)
        if not isinstance(res, dict) or not res.get("b64"):
            raise EdaCliError("Failed to export .epro2 archive from EDA session.", code="EPRO2_EXPORT_FAILED")
        dest = Path(out_epro2).resolve()
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(base64.b64decode(res["b64"]))
        return dest

    def export_eprj3_to_epro2(
        self,
        project_path: str | Path,
        out_epro2: str | Path,
        *,
        export_name: str | None = None,
    ) -> Path:
        _, src_eprj3 = resolve_eprj3_entry(project_path)
        eff_name = export_name or src_eprj3.stem
        with self.open_eprj3(src_eprj3, headless=True, force_stage_copy=True) as staged:
            return self.export_session_to_epro2(
                staged.session.session_id,
                out_epro2,
                export_name=eff_name,
            )

    def import_epro2_to_cloud(
        self,
        epro2_path: str | Path,
        *,
        friendly_name: str,
        project_name: str | None = None,
        description: str = "",
        team_hint: str | None = None,
        folder_uuid: str | None = None,
        session_id: str | None = None,
    ) -> CloudProjectInfo:
        src = Path(epro2_path).resolve()
        if not src.is_file():
            raise FileNotFoundError(f".epro2 project file not found: {src}")
        b64 = base64.b64encode(src.read_bytes()).decode("ascii")
        slug = project_name or f"{sanitize_cloud_project_slug(friendly_name)}-{datetime.now(timezone.utc).strftime('%m%d%H%M%S')}"
        save_to_obj: dict[str, Any] = {
            "operation": "New Project",
            "newProjectName": slug,
            "newProjectFriendlyName": friendly_name,
            "newProjectDescription": description,
        }
        if folder_uuid:
            save_to_obj["newProjectOwnerFolderUuid"] = folder_uuid
        suffix = datetime.now(timezone.utc).strftime("%H%M%S")
        fallback_friendly = f"{friendly_name}-{suffix}"
        fallback_slug = f"{sanitize_cloud_project_slug(slug)}-{suffix}"
        code = (
            self._wait_online_teams_js(team_hint)
            + f"""
const b64 = {json.dumps(b64)};
const binaryStr = atob(b64);
const bytes = new Uint8Array(binaryStr.length);
for (let i = 0; i < binaryStr.length; i++) bytes[i] = binaryStr.charCodeAt(i);
const file = new File([bytes], {json.dumps(src.name)}, {{ type: 'application/octet-stream' }});
const saveTo = Object.assign({{ newProjectOwnerTeamUuid: __selectedTeam.uuid }}, {json.dumps(save_to_obj, ensure_ascii=False)});
let imported = await eda.sys_FileManager.importProjectByProjectFile(file, 'JLCEDA Pro', undefined, saveTo);
if (!imported || !imported.uuid) {{
  const fallbackFriendly = {json.dumps(fallback_friendly, ensure_ascii=False)};
  const retrySaveTo = Object.assign({{}}, saveTo, {{
    newProjectFriendlyName: fallbackFriendly,
    newProjectName: {json.dumps(fallback_slug)},
  }});
  imported = await eda.sys_FileManager.importProjectByProjectFile(file, 'JLCEDA Pro', undefined, retrySaveTo);
}}
if (!imported || !imported.uuid) {{
  throw new Error('importProjectByProjectFile returned empty: ' + JSON.stringify(imported));
}}
return imported;
"""
        )
        if session_id is not None:
            res = self.invoke_code(session_id, code, timeout_ms=120000)
        else:
            with self.session(None, headless=True) as sess:
                res = self.invoke_code(sess.session_id, code, timeout_ms=120000)
        if not isinstance(res, dict) or not res.get("uuid"):
            raise EdaCliError(f"Cloud import failed: {res}", code="CLOUD_IMPORT_FAILED")
        return CloudProjectInfo(
            uuid=str(res["uuid"]),
            friendly_name=str(res.get("friendlyName") or friendly_name),
            team_uuid=str(res.get("teamUuid") or ""),
            folder_uuid=str(res["folderUuid"]) if res.get("folderUuid") else folder_uuid,
            item_type=str(res.get("itemType") or "Project"),
        )

    def clone_cloud_project(
        self,
        source_uuid: str,
        *,
        friendly_name: str,
        project_name: str | None = None,
        team_hint: str | None = None,
        folder_uuid: str | None = None,
        session_id: str | None = None,
    ) -> CloudProjectInfo:
        suffix = datetime.now(timezone.utc).strftime("%H%M%S")
        slug = project_name or f"{sanitize_cloud_project_slug(friendly_name)}-{datetime.now(timezone.utc).strftime('%m%d%H%M%S')}"
        fallback_friendly = f"{friendly_name}-{suffix}"
        fallback_slug = f"{sanitize_cloud_project_slug(slug)}-{suffix}"
        save_to_base: dict[str, Any] = {
            "operation": "New Project",
            "newProjectName": slug,
            "newProjectFriendlyName": friendly_name,
            "newProjectDescription": f"Cloned by zhibu-layout from cloud:{source_uuid}",
        }
        if folder_uuid:
            save_to_base["newProjectOwnerFolderUuid"] = folder_uuid
        code = (
            self._wait_online_teams_js(team_hint)
            + f"""
let newUuid = null;
let finalFriendly = {json.dumps(friendly_name, ensure_ascii=False)};
let finalTeamUuid = __selectedTeam.uuid;
let finalFolderUuid = {json.dumps(folder_uuid) if folder_uuid else 'null'};

try {{
  const copied = await eda.dmt_Project.copyProject(
    {json.dumps(source_uuid)},
    __selectedTeam.uuid,
    {json.dumps(folder_uuid) if folder_uuid else 'undefined'},
    finalFriendly,
    {json.dumps(slug)}
  );
  if (copied) newUuid = String(copied);
}} catch (_) {{}}

// Reliable zero-disk fallback when dmt_Project.copyProject is unavailable / returns empty:
// download source cloud project into an in-memory File and import it as a brand-new Cloud project!
if (!newUuid) {{
  let projFile = await eda.sys_FileManager.getProjectFileByProjectUuid({json.dumps(source_uuid)}, {json.dumps(slug)});
  if (!projFile) {{
    await eda.dmt_Project.openProject({json.dumps(source_uuid)});
    await eda.dmt_Project.waitForReady({json.dumps(source_uuid)}, 20000);
    projFile = await eda.sys_FileManager.getProjectFile({json.dumps(slug)});
  }}
  if (!projFile) {{
    throw new Error('Could not export source cloud project for cloning: ' + {json.dumps(source_uuid)});
  }}
  const saveTo = Object.assign({{ newProjectOwnerTeamUuid: __selectedTeam.uuid }}, {json.dumps(save_to_base, ensure_ascii=False)});
  let imported = await eda.sys_FileManager.importProjectByProjectFile(projFile, 'JLCEDA Pro', undefined, saveTo);
  if (!imported || !imported.uuid) {{
    const retrySaveTo = Object.assign({{}}, saveTo, {{
      newProjectFriendlyName: {json.dumps(fallback_friendly, ensure_ascii=False)},
      newProjectName: {json.dumps(fallback_slug)},
    }});
    imported = await eda.sys_FileManager.importProjectByProjectFile(projFile, 'JLCEDA Pro', undefined, retrySaveTo);
  }}
  if (!imported || !imported.uuid) {{
    throw new Error('Cloud clone fallback importProjectByProjectFile returned empty for source ' + {json.dumps(source_uuid)});
  }}
  newUuid = String(imported.uuid);
  if (imported.friendlyName) finalFriendly = String(imported.friendlyName);
  if (imported.teamUuid) finalTeamUuid = String(imported.teamUuid);
  if (imported.folderUuid) finalFolderUuid = String(imported.folderUuid);
}} else {{
  await new Promise((r) => setTimeout(r, 1200));
  try {{
    const brief = await eda.dmt_Project.getProjectInfo(newUuid);
    if (brief && brief.friendlyName) finalFriendly = String(brief.friendlyName);
    if (brief && brief.teamUuid) finalTeamUuid = String(brief.teamUuid);
    if (brief && brief.folderUuid) finalFolderUuid = String(brief.folderUuid);
  }} catch (_) {{}}
}}
return {{
  uuid: newUuid,
  friendlyName: finalFriendly,
  teamUuid: finalTeamUuid,
  folderUuid: finalFolderUuid,
}};
"""
        )
        if session_id is not None:
            res = self.invoke_code(session_id, code, timeout_ms=120000)
        else:
            with self.session(None, headless=True) as sess:
                res = self.invoke_code(sess.session_id, code, timeout_ms=120000)
        if not isinstance(res, dict) or not res.get("uuid"):
            raise EdaCliError(f"Cloud clone failed: {res}", code="CLOUD_CLONE_FAILED")
        return CloudProjectInfo(
            uuid=str(res["uuid"]),
            friendly_name=str(res.get("friendlyName") or friendly_name),
            team_uuid=str(res.get("teamUuid") or ""),
            folder_uuid=str(res["folderUuid"]) if res.get("folderUuid") else folder_uuid,
        )

    def delete_cloud_project(self, project_uuid: str, *, session_id: str | None = None) -> bool:
        code = (
            self._wait_online_teams_js()
            + f"""
const ok = await eda.dmt_Project.deleteProject({json.dumps(project_uuid)});
return Boolean(ok);
"""
        )
        if session_id is not None:
            return bool(self.invoke_code(session_id, code, timeout_ms=30000))
        with self.session(None, headless=True) as sess:
            return bool(self.invoke_code(sess.session_id, code, timeout_ms=30000))

    @contextmanager
    def open_cloud_project(
        self,
        project_uuid: str | None = None,
        *,
        headless: bool = True,
        keep_open: bool = False,
        export_epro2_path: str | Path | None = None,
        clone_from_uuid: str | None = None,
        import_epro2_path: str | Path | None = None,
        friendly_name: str | None = None,
        project_name: str | None = None,
        description: str = "",
        team_hint: str | None = None,
        folder_uuid: str | None = None,
    ) -> Iterator[CloudSession]:
        """Open a JLCEDA Cloud project in a single ONLINE session.

        Optionally clones `clone_from_uuid` or imports `import_epro2_path` inside that SAME
        session before calling `openProject`, avoiding a redundant Electron cold-start (~5-8s).
        """
        created_new = False
        session_info = self.open_session(None, headless=headless)
        try:
            target_uuid = project_uuid
            if clone_from_uuid:
                cloned = self.clone_cloud_project(
                    clone_from_uuid,
                    friendly_name=friendly_name or f"智布-{clone_from_uuid[:8]}",
                    project_name=project_name,
                    team_hint=team_hint,
                    folder_uuid=folder_uuid,
                    session_id=session_info.session_id,
                )
                target_uuid = cloned.uuid
                created_new = True
            elif import_epro2_path is not None:
                imported = self.import_epro2_to_cloud(
                    import_epro2_path,
                    friendly_name=friendly_name or Path(import_epro2_path).stem,
                    project_name=project_name,
                    description=description,
                    team_hint=team_hint,
                    folder_uuid=folder_uuid,
                    session_id=session_info.session_id,
                )
                target_uuid = imported.uuid
                created_new = True

            if not target_uuid:
                raise ValueError(
                    "open_cloud_project requires project_uuid, clone_from_uuid, or import_epro2_path."
                )

            open_js = (
                self._wait_online_teams_js(team_hint)
                + f"""
const targetUuid = {json.dumps(target_uuid)};
const opened = await eda.dmt_Project.openProject(targetUuid);
if (!opened) throw new Error('dmt_Project.openProject returned false for ' + targetUuid);
let info = null;
for (let i = 0; i < 40; i++) {{
  await eda.dmt_Project.waitForReady(targetUuid, 2000);
  info = await eda.dmt_Project.getCurrentProjectInfo();
  if (info && info.uuid === targetUuid) break;
  await new Promise((r) => setTimeout(r, 150));
}}
if (!info || info.uuid !== targetUuid) {{
  throw new Error('Cloud project did not mount in session: ' + targetUuid);
}}
return {{
  uuid: info.uuid,
  friendlyName: info.friendlyName || info.name || targetUuid,
  teamUuid: info.teamUuid || __selectedTeam.uuid,
}};
"""
            )
            mounted = self.invoke_code(session_info.session_id, open_js, timeout_ms=60000)
            if not isinstance(mounted, dict) or not mounted.get("uuid"):
                raise EdaCliError(
                    f"Cloud project {target_uuid} did not mount in ONLINE session.",
                    code="CLOUD_PROJECT_NOT_MOUNTED",
                )
            cloud_sess = CloudSession(
                session=session_info,
                project_uuid=str(mounted["uuid"]),
                friendly_name=str(mounted.get("friendlyName") or friendly_name or target_uuid),
                team_uuid=str(mounted.get("teamUuid") or ""),
                created_new=created_new,
            )
            yield cloud_sess
            if export_epro2_path is not None:
                self.export_session_to_epro2(
                    session_info.session_id,
                    export_epro2_path,
                    export_name=Path(export_epro2_path).stem,
                )
        finally:
            if not keep_open:
                try:
                    self.close_session(session_info.session_id, destroy=True)
                except EdaCliError:
                    pass
                time.sleep(0.15)
            else:
                time.sleep(0.25)

    def reopen_cloud_project_visible(
        self,
        project_uuid: str,
        *,
        board_name: str | None = None,
    ) -> SessionInfo:
        """Open a verified JLCEDA Cloud project visibly, focus its PCB tab, and zoom to board outline."""
        with self.open_cloud_project(project_uuid, headless=False, keep_open=True) as cs:
            focus_js = f"""
const targetBoardName = {json.dumps(board_name or "")};
const pcbs = (await eda.dmt_Pcb.getAllPcbsInfo()) || [];
if (pcbs.length > 0) {{
  let targetPcb = pcbs[0];
  if (targetBoardName) {{
    const m = pcbs.find((p) => p.parentBoardName === targetBoardName || p.name === targetBoardName);
    if (m) targetPcb = m;
  }}
  const tab = await eda.dmt_EditorControl.openDocument(targetPcb.uuid);
  if (tab) {{
    await eda.dmt_EditorControl.waitForDocumentReady(tab, 30000);
    await eda.dmt_EditorControl.activateDocument(tab);
    try {{ await eda.pcb_Document.zoomToBoardOutline(); }} catch (_) {{}}
  }}
}}
return {{ opened: true }};
"""
            try:
                self.invoke_code(cs.session.session_id, focus_js, timeout_ms=45000)
            except Exception:
                pass
            return cs.session
