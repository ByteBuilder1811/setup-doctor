"""Inspect bounded, regular project files. Never import or run project code."""
from dataclasses import dataclass, field
import errno
import json
import os
from pathlib import Path
import re
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
import tomllib
from .versions import match, parse

MAX_BYTES = 512 * 1024
ENV_EXAMPLES = (".env.example", ".env.sample", ".env.template")
ENV_LOCAL = (".env", ".env.local")
LOCKS = {"npm": ("package-lock.json", "npm-shrinkwrap.json"), "pnpm": ("pnpm-lock.yaml",),
         "yarn": ("yarn.lock",), "bun": ("bun.lock", "bun.lockb")}
KEY = re.compile(rb"^[ \t]*(?:export[ \t]+)?([A-Za-z_][A-Za-z0-9_]*)[ \t]*=[ \t]*")
SCRIPT = re.compile(r"(?:^|[ \t])--port(?:=|[ \t]+)([0-9]{1,5})(?=$|[ \t;&|])")


@dataclass(frozen=True)
class Finding:
    id: str
    status: str
    message: str
    next_step: str | None = None


@dataclass
class Scan:
    root: Path
    findings: list[Finding] = field(default_factory=list)

    def add(self, id: str, status: str, message: str, step: str | None = None):
        self.findings.append(Finding(id, status, message, step))

    def exists(self, name: str) -> bool:
        p = self.root / name
        try:
            return stat.S_ISREG(p.lstat().st_mode)
        except OSError:
            return False

    def read(self, name: str, *, binary: bool = False) -> bytes | str | None:
        p = self.root / name
        try:
            st = p.lstat()
        except FileNotFoundError:
            return None
        except OSError:
            self.add("input." + name, "warn", f"{name} could not be inspected.")
            return None
        if not stat.S_ISREG(st.st_mode) or st.st_size > MAX_BYTES:
            self.add("input." + name, "warn", f"{name} is not a small regular file; skipped.")
            return None
        try:
            # O_NOFOLLOW avoids following a symlink substituted between lstat and open.
            fd = os.open(p, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
            with os.fdopen(fd, "rb") as f:
                if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):
                    self.add("input." + name, "warn", f"{name} changed during inspection; skipped.")
                    return None
                data = f.read(MAX_BYTES + 1)
            if len(data) > MAX_BYTES:
                raise ValueError
            return data if binary else data.decode("utf-8-sig")
        except (OSError, ValueError):
            self.add("input." + name, "warn", f"{name} could not be read safely; skipped.")
            return None

    def manifest(self, name: str, loader) -> dict:
        raw = self.read(name)
        if raw is None:
            return {}
        try:
            data = loader(raw)
            if isinstance(data, dict):
                return data
        except (ValueError, RecursionError):
            pass
        self.add("input." + name, "warn", f"{name} is not a valid manifest.",
                 f"Fix the syntax in {name}, then rerun.")
        return {}


def _advance_quote(value: bytes, quote: int) -> bool:
    escaped = False
    for b in value:
        if b == quote and not escaped:
            return False
        escaped = b == 92 and not escaped and quote == 34
    return True


def env_keys(raw: bytes) -> set[str]:
    """Recognise assignment names only; skip quoted continuation lines."""
    names = set()
    quote = None
    for line in raw.removeprefix(b"\xef\xbb\xbf").splitlines():
        if quote is not None:
            if not _advance_quote(line, quote):
                quote = None
            continue
        m = KEY.match(line)
        if m:
            names.add(m[1].decode("ascii"))
            start = m.end()
            if start < len(line) and line[start] in (34, 39) and _advance_quote(line[start + 1:], line[start]):
                quote = line[start]
    return names


def _names(keys: set[str]) -> str:
    names = sorted(keys)
    suffix = f" (+{len(names) - 8} more)" if len(names) > 8 else ""
    return ", ".join(names[:8]) + suffix


def check_env(s: Scan, env_names: set[str], cfg: dict):
    # Example files describe possible settings, not an app's validation contract.
    env_config = cfg.get("env", {})
    declared = env_config.get("required", []) if isinstance(env_config, dict) else None
    if (not isinstance(declared, list) or len(declared) > 200
            or any(not isinstance(key, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,127}", key)
                   for key in declared)):
        s.add("input.env", "warn", "Invalid env.required list in .setup-doctor.toml.",
              "Use a list of environment key names without any values.")
        declared = []
    required = set(declared)
    examples = set()
    for name in ENV_EXAMPLES:
        raw = s.read(name, binary=True)
        if raw is not None:
            examples |= env_keys(raw)
    if not required and not examples:
        s.add("env.keys", "info", "No environment key declarations found.")
        return
    provided = set(env_names)
    before = len(s.findings)
    for name in ENV_LOCAL:
        raw = s.read(name, binary=True)
        if raw is not None:
            provided |= env_keys(raw)
    missing = required - provided
    local_unknown = len(s.findings) != before
    if missing:
        label = "Unverified" if local_unknown else "Missing"
        s.add("env.keys", "warn" if local_unknown else "fail",
              f"{label} {len(missing)} required environment key(s): {_names(missing)}.",
              "Set the required keys in your shell or local environment file, then rerun.")
    elif required:
        s.add("env.keys", "pass", f"All {len(required)} explicitly required environment key name(s) found.")
    absent = examples - provided - required
    if absent:
        verb = "not verified" if local_unknown else "not set"
        s.add("env.example", "info",
              f"{len(absent)} example-only environment key(s) {verb}; not treated as blockers.",
              "Check the project docs before setting any example-only key.")
    elif examples - required:
        s.add("env.example", "info", "All example-only environment key names were found.")

def safe_path(root: Path) -> str:
    choices = []
    for candidate in os.get_exec_path():
        p = Path(candidate)
        if not p.is_absolute():
            continue
        try:
            # Reject project-controlled executable search paths.
            if p.resolve().is_relative_to(root):
                continue
        except (OSError, RuntimeError):
            continue
        choices.append(candidate)
    return os.pathsep.join(choices)


def runtime_node(root: Path) -> tuple[int, int, int] | None:
    path = safe_path(root)
    found = shutil.which("node", path=path) if path else None
    if found is None:
        return None
    try:
        p = Path(found).resolve(strict=True)
        # Skip project-local runtimes and Windows shell wrapper scripts.
        if p.is_relative_to(root) or (os.name == "nt" and p.suffix.lower() != ".exe"):
            return None
        env = {"PATH": path}
        if os.name == "nt":
            env.update({k: os.environ[k] for k in ("SYSTEMROOT", "WINDIR") if k in os.environ})
        result = subprocess.run([str(p), "--version"], stdin=subprocess.DEVNULL,
                                capture_output=True, timeout=3, cwd=tempfile.gettempdir(), env=env)
        line = result.stdout[:100].decode("ascii", errors="replace")
        value = parse(line)
        return value[0] if value and result.returncode == 0 else None
    except (OSError, RuntimeError, subprocess.SubprocessError):
        return None


def map_object(o) -> dict:
    return o if isinstance(o, dict) else {}


def version_checks(s: Scan, pkg: dict, pyproject: dict):
    node_pin = s.read(".nvmrc")
    python_pin = s.read(".python-version")
    node_spec = map_object(pkg.get("engines")).get("node")
    python_spec = map_object(pyproject.get("project")).get("requires-python")
    if s.exists("package.json") or node_pin is not None:
        actual = runtime_node(s.root)
        if actual is None:
            s.add("runtime.node", "fail", "Could not determine the Node version from PATH.",
                  "Install the project's required Node version or activate it in your shell.")
        else:
            runtime_match(s, "Node", actual, [(".nvmrc", node_pin, True), ("package.json engines.node", node_spec, False)])
    if s.exists("pyproject.toml") or python_pin is not None or s.exists("requirements.txt"):
        runtime_match(s, "Python", tuple(sys.version_info[:3]),
                      [(".python-version", python_pin, True), ("pyproject.toml requires-python", python_spec, False)])


def runtime_match(s: Scan, runtime: str, actual, rules):
    stem = "runtime." + runtime.lower()
    version = ".".join(map(str, actual))
    active = [(source, spec, pin) for source, spec, pin in rules if spec is not None]
    if not active:
        s.add(stem, "pass", f"{runtime} {version} detected; no version rule declared.")
    for source, spec, pin in active:
        verdict = None
        if runtime == "Python" and sys.version_info.releaselevel != "final":
            pass  # pre-release ordering is outside the supported subset
        elif isinstance(spec, str) and pin:
            target = parse(spec)
            if target:
                verdict = actual[:target[1]] == target[0][:target[1]]
        elif isinstance(spec, str):
            verdict = match(actual, spec, node=runtime == "Node")
        if verdict is None:
            s.add(stem, "warn", f"{runtime} {version}; could not interpret the version rule in {source}.",
                  f"Check {source} manually.")
        elif verdict:
            s.add(stem, "pass", f"{runtime} {version} satisfies {source}.")
        else:
            # Display only a bounded, validated version expression, not arbitrary manifest content.
            safe = spec.strip()
            hint = f" ({safe})" if re.fullmatch(r"[0-9vVxX \t<>=~^|.,!*+-]{1,100}", safe) else ""
            s.add(stem, "fail", f"{runtime} {version} does not satisfy {source}{hint}.",
                  f"Switch to the version declared in {source} and rerun Setup Doctor.")


def check_manager(s: Scan, pkg: dict):
    tag = pkg.get("packageManager")
    declared = re.fullmatch(r"(npm|pnpm|yarn|bun)@[0-9][A-Za-z0-9.+-]{0,95}", tag) if isinstance(tag, str) else None
    locked = sorted(name for name, files in LOCKS.items() if any(s.exists(f) for f in files))
    if len(locked) > 1:
        s.add("package.lock", "warn", "Multiple package managers have lockfiles: " + ", ".join(locked) + ".",
              "Confirm which lockfile belongs to this project before installing anything.")
    if declared and locked and declared[1] not in locked:
        s.add("package.lock", "warn", f"The {declared[1]} declaration does not match the detected lockfile.",
              "Check packageManager against the lockfile checked into your repository.")
    selected = declared[1] if declared else locked[0] if len(locked) == 1 else None
    if selected:
        path = safe_path(s.root)
        if path and shutil.which(selected, path=path):
            s.add("package.manager", "pass", f"{selected} was found on PATH.")
        else:
            s.add("package.manager", "fail", f"{selected} was not found on PATH.",
                  f"Activate or install {selected} as specified by the project.")


def bind_ipv4(port: int):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", port))


def check_port(s: Scan, port: int):
    try:
        bind_ipv4(port)
    except OSError as e:
        if e.errno in (errno.EADDRINUSE, getattr(errno, "WSAEADDRINUSE", 10048)):
            s.add("port." + str(port), "fail", f"TCP {port} is unavailable on 127.0.0.1 (already in use).",
                  "Stop the conflicting process if it is yours, or configure a different port.")
        else:
            s.add("port." + str(port), "warn", f"Could not verify TCP {port} on 127.0.0.1.",
                  "Check local bind permissions and whether the app uses another interface.")
    else:
        s.add("port." + str(port), "pass", f"TCP {port} was bindable on 127.0.0.1 at check time.")


def inspect(root: Path, ports: list[int], env_names=None) -> list[Finding]:
    s = Scan(root.resolve())
    pkg = s.manifest("package.json", json.loads)
    pyproject = s.manifest("pyproject.toml", tomllib.loads)
    cfg = s.manifest(".setup-doctor.toml", tomllib.loads)
    version_checks(s, pkg, pyproject)
    check_manager(s, pkg)
    check_env(s, set(os.environ) if env_names is None else set(env_names), cfg)
    configured = cfg.get("ports", [])
    if not isinstance(configured, list) or len(configured) > 20 or any(type(p) is not int or not 1 <= p <= 65535 for p in configured):
        s.add("input.ports", "warn", "Invalid ports list in .setup-doctor.toml.",
              "Use at most 20 integers from 1 to 65535.")
        configured = []
    scripts = map_object(pkg.get("scripts"))
    inferred = []
    for name in ("dev", "start", "serve", "preview"):
        line = scripts.get(name)
        if isinstance(line, str):
            inferred.extend(int(m) for m in SCRIPT.findall(line)[:5] if 1 <= int(m) <= 65535)
    chosen = sorted(set(ports or configured or inferred))
    if not chosen:
        s.add("port.none", "info", "No port declared.", "Use --port PORT to check one explicitly.")
    for n in chosen:
        check_port(s, n)
    return s.findings
