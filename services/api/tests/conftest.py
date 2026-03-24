import json
import os
import signal
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Dict, Iterator
from urllib import error as urllib_error
from urllib import request as urllib_request

import pytest
from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SERVER_ENTRYPOINT = PROJECT_ROOT / "server.py"

# Load .env file to get the real port for logging
dotenv_path = PROJECT_ROOT / ".env"
load_dotenv(dotenv_path=dotenv_path)
REAL_API_PORT = os.getenv("API_SERVER_PORT", "8080")
REAL_MCP_PORT = os.getenv("API_MCP_SERVER_PORT", "8082")
REAL_A2A_PORT = os.getenv("API_A2A_SERVER_PORT", "8083")
STARTUP_TIMEOUT_SECONDS = float(
    os.getenv("API_TEST_SERVER_STARTUP_TIMEOUT", "120")
)

TERMINAL_REPORTER = None
FULL_REFRESH = False
CURRENT_TEST_ID = None
COMMANDS_BY_TEST: dict[str, list[str]] = {}


def _escape_single_quotes(value: str) -> str:
    return value.replace("'", r"'\\''")


def log_httpie_command(
    method: str,
    url: str,
    *,
    headers: dict[str, str] | None = None,
    params: dict[str, str] | None = None,
    json_body: dict | list | None = None,
) -> None:
    """Formats and prints a copy-pasteable httpie command."""
    # Replace the random test port with the real .env port
    try:
        test_port_str = str(url.split(":", 2)[2].split("/")[0])

        # Determine which real port to use based on the URL path
        target_port = REAL_API_PORT
        if "/mcp" in url:
            target_port = REAL_MCP_PORT
        else:
            # Check if path is just '/' (A2A usually runs on root)
            path_part = url.split(test_port_str, 1)[1]
            if path_part == "" or path_part == "/":
                target_port = REAL_A2A_PORT

        display_url = url.replace(f":{test_port_str}", f":{target_port}")
    except IndexError:
        display_url = url  # Fallback if URL format is unexpected

    parts = []
    if json_body is not None:
        # Use echo and pipe for body
        json_str = json.dumps(json_body, ensure_ascii=False)
        escaped_json_str = _escape_single_quotes(json_str)
        parts.append(f"echo '{escaped_json_str}' |")

    parts.append("http")
    parts.append(method.upper())
    parts.append(f"'{display_url}'")

    if headers:
        for key, value in headers.items():
            parts.append(f"'{key}:{value}'")

    if params:
        for key, value in params.items():
            # Ensure values are strings for the command line
            parts.append(f"{key}=='{value}'")

    full_command = " ".join(parts)
    global TERMINAL_REPORTER, CURRENT_TEST_ID, COMMANDS_BY_TEST
    if CURRENT_TEST_ID is not None:
        COMMANDS_BY_TEST.setdefault(CURRENT_TEST_ID, []).append(full_command)
    else:
        COMMANDS_BY_TEST.setdefault("__session__", []).append(full_command)


def _parse_env_file(path: Path) -> Dict[str, str]:
    values: Dict[str, str] = {}
    if not path.exists():
        return values
    for line in path.read_text().splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        key, raw_value = stripped.split("=", 1)
        key = key.strip()
        value = raw_value.strip().strip("'\"")
        values[key] = value
    return values


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _find_free_ports(count: int) -> list[int]:
    ports: list[int] = []
    while len(ports) < count:
        port = _find_free_port()
        if port not in ports:
            ports.append(port)
    return ports


def _http_probe(
    url: str,
    *,
    expected_statuses: set[int],
    required_substring: str | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[bool, str]:
    request = urllib_request.Request(url, headers=headers or {})
    try:
        with urllib_request.urlopen(request, timeout=1.5) as response:
            status = response.status
            body = response.read(512).decode("utf-8", errors="replace")
    except urllib_error.HTTPError as exc:
        status = exc.code
        body = exc.read(512).decode("utf-8", errors="replace")
    except OSError as exc:
        return False, f"request failed: {exc}"

    if status not in expected_statuses:
        return False, f"status={status}, body={body!r}"
    if required_substring and required_substring not in body:
        return False, (
            f"status={status}, missing={required_substring!r}, body={body!r}"
        )
    return True, f"status={status}"


def _wait_for_service(
    *,
    name: str,
    port: int,
    timeout: float,
    proc: subprocess.Popen,
    log_path: Path,
    probe_path: str,
    expected_statuses: set[int],
    required_substring: str | None = None,
    headers: dict[str, str] | None = None,
) -> None:
    deadline = time.time() + timeout
    last_probe = "probe not attempted"
    while time.time() < deadline:
        if proc.poll() is not None:
            raise RuntimeError(
                f"API server exited with code {proc.returncode} before becoming ready.\n"
                f"Logs:\n{log_path.read_text(errors='replace')}"
            )
        ok, details = _http_probe(
            f"http://127.0.0.1:{port}{probe_path}",
            expected_statuses=expected_statuses,
            required_substring=required_substring,
            headers=headers,
        )
        if ok:
            return
        last_probe = details
        time.sleep(0.2)
    raise RuntimeError(
        f"Timed out waiting for {name} on port {port}.\n"
        f"Last probe result: {last_probe}\n"
        f"Logs:\n{log_path.read_text(errors='replace')}"
    )


def _build_env() -> Dict[str, str]:
    env: Dict[str, str] = os.environ.copy()
    env.update(_parse_env_file(PROJECT_ROOT / ".env"))

    ports = _find_free_ports(5)
    env["API_SERVER_PORT"] = str(ports[0])
    env["API_MCP_SERVER_PORT"] = str(ports[1])
    env["API_A2A_SERVER_PORT"] = str(ports[2])
    env["API_PUBMED_MCP_SERVER_PORT"] = str(ports[3])
    env["API_PUBMED_A2A_SERVER_PORT"] = str(ports[4])
    env.setdefault("PYTHONUNBUFFERED", "1")
    env.setdefault("USAGE_DEFAULT_SEARCH_REQUEST_LIMIT", "1000000")
    env.setdefault("USAGE_DEFAULT_SEARCH_TOKEN_LIMIT", "0")
    env.setdefault("USAGE_DEFAULT_A2A_MESSAGE_LIMIT", "1000000")
    env.setdefault("USAGE_DEFAULT_A2A_TOKEN_LIMIT", "0")
    return env


def _terminate_process_tree(proc: subprocess.Popen, sig: int, pgid: int | None = None) -> None:
    try:
        target_pgid = pgid if pgid is not None else os.getpgid(proc.pid)
    except ProcessLookupError:
        return
    try:
        os.killpg(target_pgid, sig)
    except ProcessLookupError:
        pass


class APIServerHandle:
    def __init__(self, proc: subprocess.Popen, env: Dict[str, str], log_path: Path, pgid: int) -> None:
        self._proc = proc
        self.env = env
        self.log_path = log_path
        self._last_log_size = 0
        self.process_group_id = pgid

    @property
    def port(self) -> int:
        return int(self.env["API_SERVER_PORT"])

    def logs(self) -> str:
        if self.log_path.exists():
            return self.log_path.read_text(errors="replace")
        return ""

    def reset_log_cursor(self) -> None:
        if self.log_path.exists():
            self._last_log_size = len(self.log_path.read_text(errors="replace"))
        else:
            self._last_log_size = 0

    def drain_warnings(self) -> list[str]:
        if not self.log_path.exists():
            return []
        text = self.log_path.read_text(errors="replace")
        new_segment = text[self._last_log_size :]
        self._last_log_size = len(text)
        lines = [line for line in new_segment.splitlines()]
        return [line for line in lines if "WARNING" in line or "ERROR" in line]


@pytest.fixture(scope="session")
def api_server() -> Iterator[APIServerHandle]:
    env = _build_env()
    log_fd, log_path_str = tempfile.mkstemp(prefix="api-server-", suffix=".log")
    os.close(log_fd)
    log_path = Path(log_path_str)

    print("\n[SETUP] Starting API server process...")
    with log_path.open("w", encoding="utf-8") as stdout_file:
        proc = subprocess.Popen(
            ["python3", str(SERVER_ENTRYPOINT)],
            cwd=str(PROJECT_ROOT),
            env=env,
            stdout=stdout_file,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
            preexec_fn=os.setsid,
        )
    pgid = os.getpgid(proc.pid)

    handle = APIServerHandle(proc, env, log_path, pgid)
    try:
        services_to_wait = (
            {
                "name": "Main API",
                "port": handle.port,
                "probe_path": "/openapi.json",
                "expected_statuses": {200},
                "required_substring": '"title":"Research query service"',
                "headers": None,
            },
            {
                "name": "MCP",
                "port": int(env["API_MCP_SERVER_PORT"]),
                "probe_path": "/mcp",
                "expected_statuses": {200, 400, 405, 406},
                "required_substring": "jsonrpc",
                "headers": None,
            },
            {
                "name": "A2A",
                "port": int(env["API_A2A_SERVER_PORT"]),
                "probe_path": "/.well-known/agent-card.json",
                "expected_statuses": {200},
                "required_substring": '"capabilities"',
                "headers": None,
            },
        )
        for service in services_to_wait:
            name = service["name"]
            port = service["port"]
            print(f"[SETUP] Waiting for {name} port ({port})...")
            _wait_for_service(
                name=name,
                port=port,
                timeout=STARTUP_TIMEOUT_SECONDS,
                proc=proc,
                log_path=log_path,
                probe_path=service["probe_path"],
                expected_statuses=service["expected_statuses"],
                required_substring=service["required_substring"],
                headers=service["headers"],
            )
            print(f"[SETUP] {name} port is ready!")

    except RuntimeError as exc:
        _terminate_process_tree(proc, signal.SIGTERM, pgid)
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            _terminate_process_tree(proc, signal.SIGKILL, pgid)
            proc.kill()
            proc.wait(timeout=10)
        pytest.exit(f"API server failed to start: {exc}")

    print("[SETUP] Server startup complete. Starting tests...")
    handle.reset_log_cursor()

    yield handle

    print("\n[TEARDOWN] Shutting down API server...")
    _terminate_process_tree(proc, signal.SIGTERM, handle.process_group_id)
    try:
        proc.wait(timeout=20)
    except subprocess.TimeoutExpired:
        _terminate_process_tree(proc, signal.SIGKILL, handle.process_group_id)
        proc.kill()
        proc.wait(timeout=10)
    print("[TEARDOWN] Server shut down complete.")

def pytest_addoption(parser):
    parser.addoption(
        "-F",
        "--full",
        action="store_true",
        default=False,
        help="Force refresh=true payloads to bypass caches.",
    )


def full_refresh_enabled() -> bool:
    return FULL_REFRESH


def pytest_runtest_setup(item):
    global CURRENT_TEST_ID
    CURRENT_TEST_ID = item.nodeid
    COMMANDS_BY_TEST.setdefault(item.nodeid, [])


def pytest_runtest_logreport(report):
    # Handle failures during setup phase (e.g., in fixtures)
    if report.when == "setup" and report.failed:
        commands = COMMANDS_BY_TEST.pop(report.nodeid, [])
        for cmd in commands:
            print(f"  [HTTPIE] {cmd}")
        print(f"{report.nodeid} ... ERROR")

    # Handle the main execution phase of the test
    elif report.when == "call":
        commands = COMMANDS_BY_TEST.pop(report.nodeid, [])
        for cmd in commands:
            print(f"  [HTTPIE] {cmd}")
        outcome = report.outcome.upper()
        print(f"{report.nodeid} ... {outcome}")

    # Handle skipped tests during setup
    elif report.when == "setup" and report.skipped:
        reason = ""
        if report.longrepr:
            # Extract the skip reason message safely
            if hasattr(report.longrepr, "reprcrash"):
                reason = f"({report.longrepr.reprcrash.message})"
            elif isinstance(report.longrepr, tuple):
                reason = f"({report.longrepr[2]})"
            else:
                reason = f"({str(report.longrepr)})"
        print(f"{report.nodeid} ... SKIPPED {reason}")


def pytest_configure(config):
    global TERMINAL_REPORTER, FULL_REFRESH
    TERMINAL_REPORTER = config.pluginmanager.get_plugin("terminalreporter")
    FULL_REFRESH = config.getoption("--full")


def pytest_sessionfinish(session, exitstatus):
    commands = COMMANDS_BY_TEST.pop("__session__", [])
    for cmd in commands:
        print(f"[HTTPIE] {cmd}")


def pytest_report_teststatus(report, config):
    if report.when == "call":
        outcome = report.outcome
        if outcome == "passed":
            return "passed", "", "PASSED"
        if outcome == "failed":
            return "failed", "", "FAILED"
        if outcome == "skipped":
            return "skipped", "", "SKIPPED"
    elif report.when == "setup" and report.skipped:
        return "skipped", "", "SKIPPED"
    return None
