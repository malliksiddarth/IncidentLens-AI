"""Process manager for the sample application and database controller.

Usage::

    python -m incidentlens.environment.services up        # seed DB + start all services
    python -m incidentlens.environment.services status
    python -m incidentlens.environment.services restart order-worker
    python -m incidentlens.environment.services down
"""

from __future__ import annotations

import argparse
import json
import os
import signal
import subprocess
import sys
import time

import httpx
import psutil
import psycopg2

from incidentlens.config import get_settings

PY = sys.executable


def _service_commands() -> dict[str, list[str]]:
    s = get_settings()
    return {
        "payment-gateway": [PY, "-m", "uvicorn", "incidentlens.shop.payment_gateway:app", "--host", "127.0.0.1",
                            "--port", str(s.payment_gateway_port), "--log-level", "warning"],
        "shop-api": [PY, "-m", "uvicorn", "incidentlens.shop.app:app", "--host", "0.0.0.0",
                     "--port", str(s.shop_api_port), "--log-level", "warning"],
        "order-worker": [PY, "-m", "incidentlens.shop.worker"],
    }


SERVICE_ORDER = ["payment-gateway", "shop-api", "order-worker"]


class ServiceManager:
    def __init__(self) -> None:
        self.settings = get_settings()
        self.settings.run_dir.mkdir(parents=True, exist_ok=True)

    def _pidfile(self, name: str):
        return self.settings.run_dir / f"{name}.pid"

    def pid(self, name: str) -> int | None:
        f = self._pidfile(name)
        if not f.exists():
            return None
        try:
            return int(f.read_text().strip())
        except ValueError:
            return None

    def is_running(self, name: str) -> bool:
        pid = self.pid(name)
        if pid is None:
            return False
        try:
            p = psutil.Process(pid)
            if p.status() == psutil.STATUS_ZOMBIE:
                try:
                    os.waitpid(pid, os.WNOHANG)
                except ChildProcessError:
                    pass
                return False
            return p.is_running()
        except psutil.NoSuchProcess:
            return False

    def start(self, name: str) -> int:
        if self.is_running(name):
            return self.pid(name)  # type: ignore[return-value]
        cmd = _service_commands()[name]
        out = open(self.settings.run_dir / f"{name}.out", "ab")  # noqa: SIM115 - handle is inherited by the child process
        env = os.environ.copy()
        env.setdefault("PYTHONUNBUFFERED", "1")
        proc = subprocess.Popen(
            cmd, stdout=out, stderr=subprocess.STDOUT, cwd=str(self.settings.project_root),
            env=env, start_new_session=True,
        )
        self._pidfile(name).write_text(str(proc.pid))
        return proc.pid

    def stop(self, name: str, timeout: float = 10.0) -> bool:
        pid = self.pid(name)
        if pid is None or not self.is_running(name):
            self._pidfile(name).unlink(missing_ok=True)
            return False
        try:
            os.killpg(os.getpgid(pid), signal.SIGTERM)
        except (ProcessLookupError, PermissionError):
            pass
        deadline = time.time() + timeout
        while time.time() < deadline and self.is_running(name):
            time.sleep(0.2)
        if self.is_running(name):
            try:
                os.killpg(os.getpgid(pid), signal.SIGKILL)
            except ProcessLookupError:
                pass
        self._pidfile(name).unlink(missing_ok=True)
        return True

    def restart(self, name: str) -> int:
        self.stop(name)
        return self.start(name)

    def status(self) -> dict[str, dict]:
        return {n: {"running": self.is_running(n), "pid": self.pid(n)} for n in SERVICE_ORDER}

    def wait_http(self, url: str, timeout: float = 30.0) -> bool:
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                if httpx.get(url, timeout=2).status_code < 500:
                    return True
            except httpx.HTTPError:
                pass
            time.sleep(0.5)
        return False

    def up(self) -> dict:
        from incidentlens.shop.seed import seed

        DatabaseController().wait_ready(60)
        seeded = seed()
        for name in SERVICE_ORDER:
            self.start(name)
        ok_gw = self.wait_http(f"{self.settings.payment_gateway_url}/healthz")
        ok_api = self.wait_http(f"{self.settings.shop_api_url}/health")
        return {"seed": seeded, "payment_gateway_ready": ok_gw, "shop_api_ready": ok_api, **self.status()}

    def down(self) -> None:
        for name in reversed(SERVICE_ORDER):
            self.stop(name)


class DatabaseController:
    """Start/stop PostgreSQL for the database-outage scenario."""

    def __init__(self) -> None:
        self.settings = get_settings()

    def _docker(self, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run(["docker", *args], capture_output=True, text=True, timeout=60)

    def stop(self) -> None:
        if self.settings.db_control == "docker":
            self._docker("stop", "-t", "5", self.settings.db_container_name)
        else:
            raise RuntimeError("DB control mode 'none': stop PostgreSQL manually")

    def start(self) -> None:
        if self.settings.db_control == "docker":
            self._docker("start", self.settings.db_container_name)

    def is_ready(self) -> bool:
        try:
            conn = psycopg2.connect(self.settings.monitor_dsn)
            conn.close()
            return True
        except psycopg2.Error:
            return False

    def wait_ready(self, timeout: float = 60.0) -> bool:
        deadline = time.time() + timeout
        while time.time() < deadline:
            if self.is_ready():
                return True
            time.sleep(1)
        return False


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("action", choices=["up", "down", "status", "start", "stop", "restart"])
    ap.add_argument("name", nargs="?")
    a = ap.parse_args()
    m = ServiceManager()
    if a.action == "up":
        print(json.dumps(m.up(), indent=2, default=str))
    elif a.action == "down":
        m.down()
        print("stopped")
    elif a.action == "status":
        print(json.dumps(m.status(), indent=2))
    else:
        if not a.name:
            ap.error("service name required")
        print(getattr(m, a.action)(a.name))


if __name__ == "__main__":
    main()
