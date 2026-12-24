"""Read-only tools available to the Quality Agent.

The LLM is never handed a shell, a database connection, or an arbitrary file
path.  It gets this tiny class instead.  Every operation:

* resolves paths under the repository root (no ``..`` escape, no symlink escape);
* rejects dotfiles, secrets, binaries and files outside the typed allow-list;
* records a compact call trace that can be shown in the report/UI.

Only ``run_pytest_node`` executes a child process, and it accepts exactly one
pytest node id from ``tests/`` - never a shell command.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from app.quality_agent.constants import (
    ALLOWED_SUFFIXES,
    ALLOWED_TOOLS,
    BLOCKED_PATH_PARTS,
)

MAX_TEXT_BYTES = 2_000_000
NODE_ID_RE = re.compile(r"^tests/[A-Za-z0-9_./-]+\.py::[A-Za-z_][A-Za-z0-9_]*(?:\[[^\]]+\])?$")


class ToolAccessError(ValueError):
    """A requested file or operation is outside the typed allow-list."""


class WorkspaceTools:
    """A whitelist-only, read-only view over the repository."""

    def __init__(self, repo: str | os.PathLike[str]) -> None:
        self.root = Path(repo).resolve()
        if not self.root.is_dir():
            raise ToolAccessError(f"repo is not a directory: {self.root}")
        self.calls: list[dict[str, Any]] = []

    # ------------------------------------------------------------------ paths
    def _record(self, name: str, args: dict[str, Any]) -> None:
        if name not in ALLOWED_TOOLS:
            raise ToolAccessError(f"tool not allowed: {name}")
        safe = {k: (v[:300] if isinstance(v, str) else v) for k, v in args.items()}
        self.calls.append({"tool": name, "args": safe})

    def _resolve(self, relative: str | os.PathLike[str]) -> tuple[Path, str]:
        raw = str(relative)
        if not raw or "\x00" in raw:
            raise ToolAccessError("empty or NUL path")
        p = Path(raw)
        if p.is_absolute():
            target = p.resolve()
            # Absolute paths are accepted only when the operator supplies a path
            # that already lives inside the repo (the CLI does this for its args).
            try:
                rel = target.relative_to(self.root)
            except ValueError as exc:
                raise ToolAccessError("path escapes the repository") from exc
        else:
            if ".." in p.parts:
                # Resolving and re-checking below would catch it too, but reject
                # `..` outright so the error is unambiguous to an LLM caller.
                raise ToolAccessError("path traversal is not allowed")
            target = (self.root / p).resolve()
            try:
                rel = target.relative_to(self.root)
            except ValueError as exc:
                raise ToolAccessError("path escapes the repository") from exc
        if not target.is_file():
            raise ToolAccessError(f"not a regular file: {relative}")
        parts = set(rel.parts)
        if parts & BLOCKED_PATH_PARTS:
            raise ToolAccessError("blocked directory")
        name = target.name.lower()
        if name == ".env" or name.startswith(".env.") or name.endswith((".pem", ".key")):
            raise ToolAccessError("sensitive file blocked")
        if "credential" in name or name in {"id_rsa", "id_ed25519"}:
            raise ToolAccessError("sensitive file blocked")
        if target.suffix.lower() not in ALLOWED_SUFFIXES:
            raise ToolAccessError("file type is not on the text allow-list")
        if target.stat().st_size > MAX_TEXT_BYTES:
            raise ToolAccessError("file exceeds the read-only context limit")
        return target, rel.as_posix()

    def read_text(self, path: str, *, tool_name: str = "read_file") -> tuple[str, str]:
        """Read a UTF-8 text file inside the repo, returning ``(text, rel_path)``."""
        target, rel = self._resolve(path)
        self._record(tool_name, {"path": rel})
        raw = target.read_bytes()
        if b"\x00" in raw[:4096]:
            raise ToolAccessError("binary file blocked")
        return raw.decode("utf-8", errors="replace"), rel

    def read_file(self, path: str, start: int = 1, end: int = 200) -> dict[str, Any]:
        """Read a bounded line window.  Line numbers are 1-based and inclusive."""
        text, rel = self.read_text(path)
        lines = text.splitlines()
        start = max(1, int(start))
        end = min(len(lines), int(end))
        if end < start:
            end = start
        chunk = "\n".join(lines[start - 1:end])
        self.calls[-1] = {
            "tool": "read_file",
            "args": {"path": rel, "start": start, "end": end, "total_lines": len(lines)},
        }
        return {"path": rel, "start": start, "end": end, "total_lines": len(lines), "text": chunk}

    def search_repo(
        self,
        pattern: str,
        *,
        glob: str = "**/*.py",
        limit: int = 20,
        fixed: bool = False,
        max_results_text: int = 300,
    ) -> list[dict[str, Any]]:
        """Search text files with a bounded regex or fixed string."""
        g = Path(glob)
        if g.is_absolute() or ".." in g.parts:
            raise ToolAccessError("glob must stay inside the repository")
        self._record("search_repo", {"pattern": pattern, "glob": glob, "fixed": fixed})
        try:
            rx = re.compile(re.escape(pattern) if fixed else pattern, re.IGNORECASE)
        except re.error as exc:
            raise ToolAccessError(f"invalid regex: {exc}") from exc
        out: list[dict[str, Any]] = []
        for path in sorted(self.root.glob(glob)):
            if not path.is_file():
                continue
            try:
                _, rel = self._resolve(path)
            except ToolAccessError:
                continue
            try:
                raw = path.read_bytes()
                if b"\x00" in raw[:4096]:
                    continue
                text = raw.decode("utf-8", errors="replace")
            except OSError:
                continue
            for no, line in enumerate(text.splitlines(), 1):
                m = rx.search(line)
                if not m:
                    continue
                quote = line.strip()[:max_results_text]
                out.append({"source": rel, "line": no, "quote": quote,
                            "column": m.start() + 1})
                if len(out) >= limit:
                    return out
        return out

    def find_in_file(self, path: str, needle: str, *, limit: int = 3) -> list[dict[str, Any]]:
        target, rel = self._resolve(path)
        self._record("search_repo", {"path": rel, "needle": needle})
        text = target.read_text(encoding="utf-8", errors="replace")
        out = []
        for no, line in enumerate(text.splitlines(), 1):
            if needle.lower() in line.lower():
                out.append({"source": rel, "line": no, "quote": line.strip()})
                if len(out) >= limit:
                    break
        return out

    # -------------------------------------------------------------- verification
    def verify_evidence(self, item: Any) -> tuple[bool, str]:
        """A citation is valid iff the file+line exists and the quote occurs there."""
        if not isinstance(item, dict):
            return False, "evidence is not an object"
        source, line, quote = item.get("source"), item.get("line"), item.get("quote")
        if not isinstance(source, str) or not isinstance(quote, str) or not quote.strip():
            return False, "missing source/quote"
        if not isinstance(line, int) or line < 1:
            return False, "line must be a positive integer"
        try:
            target, _ = self._resolve(source)
        except ToolAccessError as exc:
            return False, str(exc)
        lines = target.read_text(encoding="utf-8", errors="replace").splitlines()
        if line > len(lines):
            return False, "line does not exist"
        norm = lambda s: " ".join(s.split())  # noqa: E731
        if norm(quote) not in norm(lines[line - 1]):
            return False, "quote does not match the cited line"
        return True, "ok"

    # -------------------------------------------------------- optional execution
    def run_pytest_node(self, node_id: str, timeout_seconds: int = 120) -> dict[str, Any]:
        """Run exactly one whitelisted pytest node (never a free-form command)."""
        node = str(node_id).strip()
        if not NODE_ID_RE.match(node) or ".." in node:
            raise ToolAccessError("only a single tests/**/test_*.py::name node id is allowed")
        file_part = node.split("::", 1)[0]
        self._resolve(file_part)  # existence + repo boundary check
        self._record("run_pytest_node", {"node_id": node})
        started = time.monotonic()
        try:
            proc = subprocess.run(
                [sys.executable, "-m", "pytest", "-q", "-x", "--tb=short", node],
                cwd=str(self.root),
                env={**os.environ, "PYTHONPATH": str(self.root) + os.pathsep + os.environ.get("PYTHONPATH", "")},
                capture_output=True,
                text=True,
                timeout=timeout_seconds,
                check=False,
            )
            return {
                "node_id": node,
                "exit_code": proc.returncode,
                "timed_out": False,
                "duration_ms": round((time.monotonic() - started) * 1000, 1),
                "stdout_tail": proc.stdout[-8000:],
                "stderr_tail": proc.stderr[-4000:],
            }
        except subprocess.TimeoutExpired as exc:
            return {
                "node_id": node,
                "exit_code": None,
                "timed_out": True,
                "duration_ms": round((time.monotonic() - started) * 1000, 1),
                "stdout_tail": (exc.stdout or "")[-8000:] if isinstance(exc.stdout, str) else "",
                "stderr_tail": (exc.stderr or "")[-4000:] if isinstance(exc.stderr, str) else "",
            }

    def read_runtime_status(self, component: str) -> dict[str, Any]:
        """Best-effort, read-only dependency ping.  Never mutates state."""
        if component not in {"mysql", "redis"}:
            raise ToolAccessError("runtime status is limited to mysql or redis")
        self._record("read_runtime_status", {"component": component})
        started = time.monotonic()
        try:
            if component == "redis":
                import redis

                from app.config import Config

                client = redis.Redis.from_url(
                    Config.REDIS_URL, socket_connect_timeout=2, socket_timeout=2
                )
                pong = client.ping()
                return {"component": "redis", "available": bool(pong),
                        "ms": round((time.monotonic() - started) * 1000, 1), "read_only": True}
            import sqlalchemy as sa

            from app.config import Config

            engine = sa.create_engine(Config.SQLALCHEMY_DATABASE_URI, pool_pre_ping=True)
            try:
                with engine.connect() as conn:
                    conn.execute(sa.text("SELECT 1"))
            finally:
                engine.dispose()
            return {"component": "mysql", "available": True,
                    "ms": round((time.monotonic() - started) * 1000, 1), "read_only": True}
        except Exception as exc:  # diagnostics only; do not leak DSNs
            return {"component": component, "available": False,
                    "error": type(exc).__name__,
                    "ms": round((time.monotonic() - started) * 1000, 1), "read_only": True}
