"""Reproducible exercise: three blockers, then a clean run in a scratch repo."""
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile

repo = Path(__file__).resolve().parents[1]
env = dict(os.environ)
key = "SETUP_DOCTOR_DEMO_GREETING"
env.pop(key, None)

with tempfile.TemporaryDirectory(prefix="setup-doctor-demo-") as tmp:
    root = Path(tmp)
    pin = root / ".python-version"
    pin.write_text("9.9\n")
    (root / ".env.example").write_text(f"{key}=\n")
    (root / ".setup-doctor.toml").write_text(f'[env]\nrequired = ["{key}"]\n')
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        sock.listen()
        port = sock.getsockname()[1]
        args = [sys.executable, "-B", "-m", "setup_doctor", tmp, "--port", str(port)]
        print("BEFORE: wrong runtime, missing key, busy port.\n", flush=True)
        before = subprocess.run(args, cwd=repo, env=env).returncode
    pin.write_text(f"{sys.version_info.major}.{sys.version_info.minor}\n")
    (root / ".env").write_text(f"{key}=hello\n")
    print("\nAFTER: matching runtime, configured key, port released.\n", flush=True)
    after = subprocess.run(args, cwd=repo, env=env).returncode
    raise SystemExit(0 if before == 1 and after == 0 else 1)
