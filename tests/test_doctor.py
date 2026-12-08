import contextlib
import errno
import io
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from setup_doctor.__main__ import main
from setup_doctor.core import Scan, check_port, env_keys, inspect, runtime_node
from setup_doctor.versions import match, parse


class Versions(unittest.TestCase):
    def test_parse(self):
        self.assertEqual(parse(" v20.11\n"), ((20, 11, 0), 2))
        self.assertIsNone(parse("lts/*"))

    def test_node_range(self):
        self.assertTrue(match((22, 4, 1), ">=20 <23", node=True))
        self.assertFalse(match((24, 0, 0), ">=20 <23", node=True))

    def test_node_alternatives(self):
        self.assertTrue(match((22, 0, 0), "^18.0.0 || 22.x", node=True))
        self.assertFalse(match((20, 0, 0), "^18.0.0 || 22.x", node=True))

    def test_node_partial_upper(self):
        self.assertTrue(match((20, 9, 9), "<=20", node=True))
        self.assertFalse(match((20, 9, 9), ">20", node=True))

    def test_zero_major_caret(self):
        self.assertTrue(match((0, 2, 8), "^0.2.3", node=True))
        self.assertFalse(match((0, 3, 0), "^0.2.3", node=True))
        self.assertFalse(match((0, 0, 4), "^0.0.3", node=True))

    def test_python_spec(self):
        self.assertTrue(match((3, 12, 3), ">=3.11,<3.13", node=False))
        self.assertFalse(match((3, 12, 3), ">=3.11,!=3.12.*", node=False))
        self.assertTrue(match((3, 11, 9), "==3.11.*", node=False))

    def test_python_compatible(self):
        self.assertTrue(match((3, 12, 4), "~=3.11", node=False))
        self.assertFalse(match((3, 12, 4), "~=3.11.1", node=False))

    def test_unsupported_rules_are_not_guessed(self):
        self.assertIsNone(match((20, 0, 0), "18 - 22", node=True))
        self.assertIsNone(match((20, 0, 0), ">=20 ||", node=True))
        self.assertIsNone(match((3, 11, 0), "~=3", node=False))
        self.assertIsNone(match((3, 11, 0), ">=3.11rc1", node=False))


class Repo(unittest.TestCase):
    def setUp(self):
        self.io = tempfile.TemporaryDirectory()
        self.root = Path(self.io.name)
        self.addCleanup(self.io.cleanup)

    def put(self, name, data):
        (self.root / name).write_text(data)

    def scan(self):
        return inspect(self.root, [], env_names=set())

    def get(self, id):
        return [x for x in self.scan() if x.id == id]

    def test_env_multiline(self):
        data = b'\xef\xbb\xbf#ignore\nexport FOO = "a\nFAKE=1\nb"\nBAR=2 # comment\ninvalid key=x\n'
        self.assertEqual(env_keys(data), {"FOO", "BAR"})

    def test_reports_missing_names_not_values(self):
        self.put(".setup-doctor.toml", '[env]\nrequired=["A", "B"]\n')
        self.put(".env.example", "A=sensitive-example-value\nB=another-sensitive-value\n")
        self.put(".env", "A=locally-secret-1234\n")
        x = self.get("env.keys")[0]
        self.assertEqual(x.status, "fail")
        self.assertIn(": B.", x.message)
        self.assertNotIn("sensitive", repr(x))
        self.assertNotIn("locally-secret", repr(x))

    def test_env_shell_and_local(self):
        self.put(".setup-doctor.toml", '[env]\nrequired=["SET_BY_SHELL", "FROM_LOCAL"]\n')
        self.put(".env.template", "SET_BY_SHELL=\nFROM_LOCAL=\n")
        self.put(".env.local", "FROM_LOCAL=\n")
        found = inspect(self.root, [], {"SET_BY_SHELL"})
        self.assertEqual(next(x for x in found if x.id == "env.keys").status, "pass")

    def test_env_symlink_is_skipped(self):
        self.put(".setup-doctor.toml", '[env]\nrequired=["A"]\n')
        self.put(".env.example", "A=\n")
        self.put("other", "A=should-not-be-read\n")
        try:
            (self.root / ".env").symlink_to(self.root / "other")
        except (OSError, NotImplementedError):
            self.skipTest("symlink creation unavailable")
        found = self.scan()
        self.assertTrue(any(x.id == "input..env" and x.status == "warn" for x in found))
        self.assertEqual(next(x for x in found if x.id == "env.keys").status, "warn")

    def test_sixteen_example_only_keys_never_block(self):
        self.put(".env.example", "".join(f"EXAMPLE_{i}=default_value\n" for i in range(16)))
        out = io.StringIO()
        with patch.dict(os.environ, {}, clear=True), contextlib.redirect_stdout(out):
            self.assertEqual(main([str(self.root), "--json", "--strict"]), 0)
        payload = json.loads(out.getvalue())
        example = next(x for x in payload["findings"] if x["id"] == "env.example")
        self.assertEqual(example["status"], "info")
        self.assertIn("16 example-only", example["message"])
        self.assertNotIn("default_value", out.getvalue())

    def test_required_keys_can_exist_without_example_file(self):
        self.put(".setup-doctor.toml", '[env]\nrequired=["NEED_THIS"]\n')
        found = self.get("env.keys")[0]
        self.assertEqual(found.status, "fail")
        self.assertIn("NEED_THIS", found.message)

    def test_invalid_required_config_is_warning(self):
        self.put(".setup-doctor.toml", '[env]\nrequired=["INVALID KEY"]\n')
        self.assertEqual(self.get("input.env")[0].status, "warn")

    def test_skip_oversize_file(self):
        self.put("package.json", "{" * (512 * 1024 + 1))
        self.assertTrue(self.get("input.package.json"))

    def test_malformed_input_output_is_sanitized(self):
        self.put(".setup-doctor.toml", "malformed private_string")
        x = self.get("input..setup-doctor.toml")[0]
        self.assertEqual(x.status, "warn")
        self.assertNotIn("private_string", repr(x))

    def test_python_version_mismatch(self):
        self.put(".python-version", "9.9\n")
        self.assertEqual(self.get("runtime.python")[0].status, "fail")

    def test_node_and_lockfile_checks(self):
        self.put("package.json", '{"engines":{"node":"^22.0.0"},"packageManager":"pnpm@9.3.0"}')
        self.put("package-lock.json", "{}")
        with patch("setup_doctor.core.runtime_node", return_value=(20, 9, 0)), patch(
            "setup_doctor.core.shutil.which", return_value=None
        ):
            found = self.scan()
        pairs = {(k.id, k.status) for k in found}
        self.assertIn(("runtime.node", "fail"), pairs)
        self.assertIn(("package.lock", "warn"), pairs)
        self.assertIn(("package.manager", "fail"), pairs)

    @unittest.skipIf(os.name == "nt", "POSIX executable fixture")
    def test_project_executable_not_used(self):
        node = self.root / "node"
        node.write_text("#!/bin/sh\nexit 0\n")
        node.chmod(0o755)
        with patch.dict(os.environ, {"PATH": str(self.root)}):
            self.assertIsNone(runtime_node(self.root))

    def test_ports_config_and_override(self):
        self.put(".setup-doctor.toml", "ports=[43210, 43211]\n")
        with patch("setup_doctor.core.bind_ipv4") as bind:
            inspect(self.root, [43212], set())
        bind.assert_called_once_with(43212)

    def test_infer_literal_port_without_running_scripts(self):
        self.put("package.json", '{"scripts":{"dev":"vite --port 43210 && touch never-run"}}')
        with patch("setup_doctor.core.bind_ipv4") as bind, patch("setup_doctor.core.runtime_node"):
            self.scan()
        bind.assert_called_once_with(43210)
        self.assertFalse((self.root / "never-run").exists())

    def test_boolean_port_invalid(self):
        self.put(".setup-doctor.toml", "ports=[true]\n")
        self.assertEqual(self.get("input.ports")[0].status, "warn")

    def test_real_occupied_and_released_port(self):
        try:
            with socket.socket() as sock:
                sock.bind(("127.0.0.1", 0))
                sock.listen()
                port = sock.getsockname()[1]
                s = Scan(self.root)
                check_port(s, port)
                self.assertEqual(s.findings[0].status, "fail")
        except PermissionError:
            self.skipTest("environment does not allow loopback binds")
        s = Scan(self.root)
        check_port(s, port)
        self.assertEqual(s.findings[0].status, "pass")

    def test_port_permission_is_not_a_conflict(self):
        with patch("setup_doctor.core.bind_ipv4", side_effect=OSError(errno.EACCES, "not allowed")):
            s = Scan(self.root)
            check_port(s, 1234)
        self.assertEqual(s.findings[0].status, "warn")

    def test_cli_json_in_subprocess(self):
        self.put(".python-version", "9.9")
        result = subprocess.run([sys.executable, "-B", "-m", "setup_doctor", str(self.root), "--json"],
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 1, result.stderr)
        report = json.loads(result.stdout)
        self.assertEqual(report["schema_version"], 1)
        self.assertEqual(report["summary"]["fail"], 1)

    def test_built_archive_preserves_json_exit_status(self):
        self.put(".python-version", "9.9")
        base = Path(__file__).resolve().parents[1]
        subprocess.run([sys.executable, "-B", str(base / "scripts" / "build_zipapp.py")],
                       cwd=base, check=True, capture_output=True)
        result = subprocess.run([sys.executable, str(base / "dist" / "setup-doctor.pyz"),
                                 str(self.root), "--json"], cwd=self.root,
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(json.loads(result.stdout)["exit_code"], 1)

    def test_strict_warnings(self):
        self.put("pyproject.toml", "oops")
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(main([str(self.root)]), 0)
            self.assertEqual(main([str(self.root), "--strict"]), 1)

    def test_invalid_path_exit_two(self):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            self.assertEqual(main([str(self.root / "missing"), "--json"]), 2)
        self.assertEqual(json.loads(output.getvalue())["exit_code"], 2)


if __name__ == "__main__":
    unittest.main()
