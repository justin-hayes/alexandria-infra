from __future__ import annotations

import base64
import json
import os
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives import serialization


CONTROLLER = Path(__file__).parents[1] / "ansible/files/alexandria-jit-controller"
SSH_WRAPPER = Path(__file__).parents[1] / "ansible/files/alexandria-jit-ssh"
RUNNER_LOOP = Path(__file__).parents[1] / "ansible/files/alexandria-runner-loop"
RUNNER_SERVICE = Path(__file__).parents[1] / "ansible/files/alexandria-runner.service"
PLAYBOOK = Path(__file__).parents[1] / "ansible/playbooks/site.yml"
VERIFY_PLAYBOOK = Path(__file__).parents[1] / "ansible/playbooks/verify-runner.yml"
REQUEST_TEMPLATE = Path(__file__).parents[1] / "ansible/templates/request-jit-config.j2"


class StubState:
    def __init__(self, token_status: int = 200, jit_status: int = 200, malformed: bool = False):
        self.token_status = token_status
        self.jit_status = jit_status
        self.malformed = malformed
        self.token_calls = 0
        self.jit_calls = 0
        self.jit_path: str | None = None
        self.body: dict[str, object] | None = None
        self.error_message = "do-not-log-this-permission-response"
        self.token_authorization: str | None = None
        self.jit_authorization: str | None = None


class StubHandler(BaseHTTPRequestHandler):
    state: StubState

    def do_POST(self) -> None:  # noqa: N802
        if self.path.startswith("/app/installations/"):
            self.state.token_calls += 1
            self.state.token_authorization = self.headers.get("Authorization")
            status = self.state.token_status
            payload: object = {"token": "short-lived-token"}
        elif self.path.startswith("/repos/"):
            self.state.jit_calls += 1
            self.state.jit_path = self.path
            self.state.jit_authorization = self.headers.get("Authorization")
            length = int(self.headers.get("Content-Length", "0"))
            self.state.body = json.loads(self.rfile.read(length))
            status = self.state.jit_status
            payload = {"encoded_jit_config": "short-lived-runner-config"}
        else:
            status = 404
            payload = {"message": "not found"}
        if status >= 400:
            payload = {"message": self.state.error_message}
        if self.state.malformed:
            raw = b"not-json"
        else:
            raw = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def log_message(self, *_args: object) -> None:
        return


class StubAPI:
    def __init__(self, state: StubState):
        self.state = state
        handler = type("BoundStubHandler", (StubHandler,), {"state": state})
        self.server = HTTPServer(("127.0.0.1", 0), handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.server.server_port}"

    def __enter__(self) -> "StubAPI":
        self.thread.start()
        return self

    def __exit__(self, *_args: object) -> None:
        self.server.shutdown()
        self.thread.join()
        self.server.server_close()


class ControllerProcess:
    def __init__(self, api_url: str, state_dir: Path):
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        key_path = state_dir / "app.pem"
        key_path.write_bytes(
            key.private_bytes(
                serialization.Encoding.PEM,
                serialization.PrivateFormat.TraditionalOpenSSL,
                serialization.NoEncryption(),
            )
        )
        self.socket_path = state_dir / "controller.sock"
        self.env = {
            **os.environ,
            "GITHUB_APP_ID": "1234",
            "GITHUB_INSTALLATION_ID": "5678",
            "GITHUB_REPOSITORY": "justin-hayes/mouseion",
            "GITHUB_RUNNER_GROUP_ID": "1",
            "GITHUB_RUNNER_NAME": "ci01",
            "GITHUB_RUNNER_LABELS": "self-hosted,linux,x64,docker",
            "GITHUB_PRIVATE_KEY": str(key_path),
            "GITHUB_API_URL": api_url,
            "JIT_SOCKET": str(self.socket_path),
            "JIT_RETRY_ATTEMPTS": "3",
            "JIT_RETRY_DELAY": "0.01",
        }
        self.process = subprocess.Popen(
            [sys.executable, str(CONTROLLER), "--serve"],
            env=self.env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        for _ in range(100):
            if self.socket_path.exists():
                return
            if self.process.poll() is not None:
                raise AssertionError("controller exited before creating its socket")
            time.sleep(0.01)
        raise AssertionError("controller did not create its socket")

    def request(self) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(CONTROLLER), "--request"],
            env=self.env,
            capture_output=True,
            text=True,
            check=False,
        )

    def close(self) -> tuple[str, str]:
        self.process.terminate()
        return self.process.communicate(timeout=5)


class JITControllerTests(unittest.TestCase):
    def test_forced_command_rejects_shell_and_disables_forwarding(self) -> None:
        result = subprocess.run(
            ["sh", str(SSH_WRAPPER)],
            env={**os.environ, "SSH_ORIGINAL_COMMAND": "sh"},
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("only permits request-jit", result.stderr)
        wrapper = SSH_WRAPPER.read_text()
        self.assertIn(". /etc/alexandria-jit/controller.env", wrapper)
        playbook = PLAYBOOK.read_text()
        for option in ("no-pty", "no-agent-forwarding", "no-port-forwarding", "no-X11-forwarding"):
            self.assertIn(option, playbook)

    def test_verifier_requests_verbose_firewall_status(self) -> None:
        verify_playbook = VERIFY_PLAYBOOK.read_text()
        self.assertIn("ansible.builtin.command: ufw status verbose", verify_playbook)
        self.assertIn("Default: deny (incoming), allow (outgoing)", verify_playbook)

    def test_verifier_runs_ci_checks_as_runner_without_unprivileged_become(self) -> None:
        verify_playbook = VERIFY_PLAYBOOK.read_text()
        self.assertNotIn("become_user: runner", verify_playbook)
        self.assertIn("runuser --user runner --", verify_playbook)
        self.assertIn("Runner.Listener", verify_playbook)
        self.assertNotIn("Request one short-lived configuration", verify_playbook)

    def test_jit_request_uses_pinned_default_ssh_port(self) -> None:
        request_template = REQUEST_TEMPLATE.read_text()
        self.assertNotIn("-p 22", request_template)

    def run_request(self, state: StubState) -> tuple[subprocess.CompletedProcess[str], StubState, str]:
        with tempfile.TemporaryDirectory() as directory, StubAPI(state) as api:
            controller = ControllerProcess(api.url, Path(directory))
            try:
                result = controller.request()
            finally:
                _, daemon_stderr = controller.close()
            return result, state, daemon_stderr

    def test_success_returns_jit_config_and_requested_policy(self) -> None:
        result, state, _ = self.run_request(StubState())
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["encoded_jit_config"], "short-lived-runner-config")
        self.assertEqual(state.jit_path, "/repos/justin-hayes/mouseion/actions/runners/generate-jitconfig")
        self.assertEqual(state.body, {
            "name": "ci01",
            "runner_group_id": 1,
            "labels": ["self-hosted", "linux", "x64", "docker"],
        })
        self.assertEqual(state.token_calls, 1)
        self.assertEqual(state.jit_calls, 1)
        self.assertTrue(state.token_authorization.startswith("Bearer ey"))
        jwt_parts = state.token_authorization.removeprefix("Bearer ").split(".")
        claims = json.loads(base64.urlsafe_b64decode(jwt_parts[1] + "=="))
        self.assertEqual(claims["iss"], 1234)
        self.assertLess(claims["iat"], claims["exp"])
        self.assertEqual(state.jit_authorization, "Bearer short-lived-token")

    def test_permission_denial_is_not_retried_or_leaked(self) -> None:
        state = StubState(token_status=403)
        result, state, daemon_stderr = self.run_request(state)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(state.token_calls, 1)
        self.assertNotIn(state.error_message, result.stderr)
        self.assertNotIn("short-lived-token", result.stderr)
        self.assertNotIn(state.error_message, daemon_stderr)

    def test_malformed_response_fails_without_output(self) -> None:
        result, state, daemon_stderr = self.run_request(StubState(malformed=True))
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout, "")
        self.assertEqual(state.token_calls, 1)
        self.assertEqual(result.stderr, "JIT request failed\n")
        self.assertNotIn("not-json", daemon_stderr)

    def test_upstream_failure_retries_three_times(self) -> None:
        state = StubState(token_status=503)
        result, state, _ = self.run_request(state)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(state.token_calls, 3)
        self.assertIn("JIT request failed", result.stderr)

    def test_ci_host_runs_one_non_root_docker_capable_job_at_a_time(self) -> None:
        playbook = PLAYBOOK.read_text()
        loop = RUNNER_LOOP.read_text()
        service = RUNNER_SERVICE.read_text()

        for package in ("docker.io", "docker-buildx", "git", "jq"):
            self.assertIn(f"          - {package}", playbook)
        self.assertIn("name: runner", playbook)
        self.assertIn("groups: docker", playbook)
        self.assertIn("--jitconfig", loop)
        self.assertIn("--once", loop)
        self.assertIn("ALEXANDRIA_RETRY_MAX_DELAY", loop)
        self.assertIn("User=runner", service)
        self.assertIn("SupplementaryGroups=docker", service)
        self.assertIn("Restart=always", service)

    def test_runner_loop_registers_two_sequential_jobs_and_cleans_up(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            runner_directory = root / "runner"
            bin_directory = root / "bin"
            runner_directory.mkdir()
            bin_directory.mkdir()

            request_count = root / "request-count"
            run_count = root / "run-count"
            active_marker = root / "active"
            request_script = root / "request-jit-config"
            request_script.write_text(
                "#!/bin/sh\n"
                f"python3 -c 'from pathlib import Path; p=Path(\"{request_count}\"); p.write_text(str(int(p.read_text() or \"0\") + 1))'\n"
                "printf '%s\\n' '{\"encoded_jit_config\":\"test-config\"}'\n"
            )
            request_script.chmod(0o755)
            request_result = subprocess.run(
                [str(request_script)], capture_output=True, text=True, check=False
            )
            self.assertEqual(request_result.returncode, 0, request_result.stderr)

            # The test runner only needs jq's public output contract. Keeping
            # this stub in PATH avoids making the process test depend on the
            # control machine's package manager.
            (bin_directory / "jq").write_text(
                "#!/bin/sh\n"
                "input=$(cat)\n"
                "printf '%s\\n' test-config\n"
            )
            (bin_directory / "jq").chmod(0o755)

            config_script = runner_directory / "config.sh"
            config_script.write_text(
                "#!/bin/sh\n"
                "touch .runner .credentials .credentials_rsaparams .service\n"
            )
            config_script.chmod(0o755)
            run_script = runner_directory / "run.sh"
            run_script.write_text(
                "#!/bin/sh\n"
                f"if [ -e {active_marker} ]; then exit 99; fi\n"
                f"touch {active_marker}\n"
                f"python3 -c 'from pathlib import Path; p=Path(\"{run_count}\"); p.write_text(str(int(p.read_text() or \"0\") + 1))'\n"
                f"if [ \"$(cat {run_count})\" -ge 2 ]; then rm {active_marker}; kill -TERM \"$PPID\"; exit 0; fi\n"
                "sleep 0.05\n"
                f"rm {active_marker}\n"
            )
            run_script.chmod(0o755)
            request_count.write_text("0")
            run_count.write_text("0")

            env = {
                **os.environ,
                "PATH": f"{bin_directory}:{os.environ['PATH']}",
                "ALEXANDRIA_RUNNER_DIRECTORY": str(runner_directory),
                "ALEXANDRIA_REQUEST_COMMAND": str(request_script),
                "ALEXANDRIA_RETRY_INITIAL_DELAY": "0",
                "ALEXANDRIA_RETRY_MAX_DELAY": "0",
            }
            process = subprocess.Popen(
                ["bash", str(RUNNER_LOOP)],
                cwd=runner_directory,
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                start_new_session=True,
            )
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                os.killpg(process.pid, signal.SIGKILL)
                stdout, stderr = process.communicate()
                self.fail(f"runner loop did not complete two jobs: {stdout} {stderr}")
            process.communicate()

            self.assertNotEqual(process.returncode, 0)
            self.assertEqual(request_count.read_text(), "2")
            self.assertEqual(run_count.read_text(), "2")
            self.assertFalse(active_marker.exists())
            for filename in (".runner", ".credentials", ".credentials_rsaparams", ".service"):
                self.assertFalse((runner_directory / filename).exists())

if __name__ == "__main__":
    unittest.main()
