"""Safe Python wrapper for JLCEDA Pro (`lceda-pro`) desktop CLI with automatic project staging."""

from __future__ import annotations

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
from typing import Any, Iterator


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
