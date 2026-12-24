"""Exercise the declared judges against the released server on loopback."""

import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import tempfile
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any
from urllib.parse import urlencode
from urllib.request import Request, urlopen

import pytest

RequestRecords = Callable[[str], list[dict[str, Any]]]

VERSION = "0.1.0"
CONFIG = Path(__file__).resolve().parents[3] / "conformance/formats/mock/judged.yaml"


def server_binary(cache: Path) -> Path:
    if override := os.environ.get("MAVAI_MOCK_LM_BIN"):
        binary = Path(override).resolve()
        if not binary.is_file() or not os.access(binary, os.X_OK):
            pytest.fail(f"MAVAI_MOCK_LM_BIN is not executable: {binary}")
        return binary

    machine = platform.machine().lower()
    arch = {"amd64": "x86_64", "arm64": "aarch64"}.get(machine, machine)
    suffix = {
        "Darwin": "apple-darwin",
        "Linux": "unknown-linux-gnu",
        "Windows": "pc-windows-msvc.exe",
    }
    asset = f"mavai-mock-lm-{arch}-{suffix.get(platform.system(), 'unknown')}"
    lines = Path(__file__).with_name("SHA256SUMS").read_text(encoding="ascii").splitlines()
    checksums = {name: digest for digest, name in (line.split() for line in lines)}
    if asset not in checksums:
        pytest.fail(f"No pinned release binary for {asset}; set MAVAI_MOCK_LM_BIN")
    dest = cache / asset
    if dest.is_file() and hashlib.sha256(dest.read_bytes()).hexdigest() == checksums[asset]:
        return dest
    url = f"https://github.com/mavai-org/mavai-mock-lm/releases/download/v{VERSION}/{asset}"
    with tempfile.TemporaryDirectory(dir=cache) as work:
        temp = Path(work) / asset
        with urlopen(url, timeout=60) as response, temp.open("wb") as output:
            shutil.copyfileobj(response, output)
        if hashlib.sha256(temp.read_bytes()).hexdigest() != checksums[asset]:
            pytest.fail(f"Checksum mismatch for {url}")
        temp.chmod(0o755)
        temp.replace(dest)
    return dest


@pytest.fixture(scope="session")
def server_url(pytestconfig: pytest.Config, request: pytest.FixtureRequest) -> Iterator[str]:
    binary = server_binary(pytestconfig.cache.mkdir(f"mavai-mock-lm-{VERSION}"))
    with (
        subprocess.Popen(
            [str(binary), "--config", str(getattr(request, "param", CONFIG))],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
        ) as process,
        ThreadPoolExecutor(max_workers=1) as reader,
    ):
        assert process.stdout and process.stdin
        try:
            url = reader.submit(process.stdout.readline).result(timeout=20).strip()
            assert re.fullmatch(r"http://127\.0\.0\.1:[0-9]+", url), (
                f"Invalid mock server address: {url!r}"
            )
            with urlopen(url + "/health", timeout=5) as response:
                assert response.status == 200
            yield url
        finally:
            process.stdin.close()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()


@pytest.fixture
def requests_for(server_url: str, monkeypatch: pytest.MonkeyPatch) -> RequestRecords:
    """Start each case with fresh counters, an empty record and a local endpoint."""
    monkeypatch.setenv("MAVAI_LLM_ENDPOINT", server_url + "/v1/chat/completions")
    monkeypatch.setenv("MAVAI_LLM_API_KEY", "local-test")
    monkeypatch.delenv("MAVAI_LLM_MODEL", raising=False)
    with urlopen(Request(server_url + "/__mock/reset", method="POST"), timeout=5) as response:
        assert response.status == 204

    def records(model: str) -> list[dict[str, Any]]:
        query = urlencode({"model": model})
        with urlopen(f"{server_url}/__mock/requests?{query}", timeout=5) as response:
            return json.load(response)

    return records
