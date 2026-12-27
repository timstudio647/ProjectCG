"""Local Strata lifecycle. Never stop a process by port or PID."""
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from logs.strata_client import MODEL

ROOT = "http://127.0.0.1:8080"
DEFAULT_PROFILE = "ud-iq4_xs-32k"


class _Direct(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class ModelRuntime:
    """Rebind inference after a reload without replacing any chat history."""
    model = MODEL

    def __init__(self, factory, *, profile=DEFAULT_PROFILE, always_name=False):
        self.factory = factory
        self.profile = profile
        self.always_name = always_name
        self.client = None
        self.http = build_opener(ProxyHandler({}), _Direct())

    @property
    def chat(self):
        # The memory manager resolves this at extraction / Dream time.
        if self.client is None:
            raise RuntimeError("Model is not loaded. Use load first.")
        return self.client.chat

    def _request(self, path, *, post=False):
        headers = {"Content-Type": "application/json"}
        if key := os.environ.get("STRATA_API_KEY"):
            headers["Authorization"] = "Bearer " + key
        req = Request(ROOT + path, data=b"{}" if post else None, headers=headers)
        try:
            with self.http.open(req, timeout=240 if post else 5) as response:
                data = json.load(response)
        except HTTPError as exc:
            with exc:
                if exc.code == 409:
                    raise RuntimeError("Strata busy. Retry after the current request.") from exc
                raise RuntimeError(f"Strata {path} failed (HTTP {exc.code}).") from exc
        except URLError as exc:
            if isinstance(exc.reason, ConnectionRefusedError):
                raise ConnectionRefusedError("Local Strata server is offline.") from exc
            raise
        if not isinstance(data, dict):
            raise RuntimeError(f"Unexpected Strata response from {path}.")
        return data

    def inspect(self):
        try:
            data = self._request("/v1/models")
        except ConnectionRefusedError:
            return "offline", None
        models = data.get("data")
        if not isinstance(models, list) or len(models) != 1 or not isinstance(models[0], dict):
            raise RuntimeError("Expected one local Strata model. No changes made.")
        info = models[0]
        if info.get("id") != self.model:
            raise RuntimeError(f"Unexpected model {info.get('id')!r}. No changes made.")
        status = info.get("status")
        state = status.get("value") if isinstance(status, dict) else None
        if state not in ("loaded", "unloaded"):
            raise RuntimeError(f"Model not ready ({state}). Retry shortly.")
        return state, info.get("context_length")

    def _control(self, path):
        props = self._request("/props")
        if (props.get("model_alias") != self.model or
                not str(props.get("build_info", "")).lower().startswith("strata ")):
            raise RuntimeError("Expected the configured Strata server. No changes made.")
        return self._request(path, post=True).get("status")

    def _start(self):
        if not re.fullmatch(r"ud-iq4_xs-[0-9]+k", self.profile):
            raise ValueError("Expected a saved ud-iq4_xs-Nk launch profile.")
        root = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "Strata"
        path = root / "launch" / (self.profile + ".json")
        cfg = json.loads(path.read_text(encoding="utf-8-sig"))
        if (cfg.get("model_name") != self.model or cfg.get("port") != 8080
                or cfg.get("host") != "127.0.0.1"):
            raise RuntimeError(f"Check the local model, host and port in {path}.")
        cli = shutil.which("strata")
        if not cli:
            raise RuntimeError("Strata CLI not found on PATH.")
        print("[Model] Starting", self.profile, flush=True)
        # The runtime owner drains this instance when Python exits, even on a crash.
        cmd = [cli, "runtime", "start", "--profile", "launch-" + self.profile,
               "--die-with-pid", str(os.getpid()), "--wait", "180", "--json"]
        try:
            result = subprocess.run(cmd, capture_output=True, timeout=210)
        except subprocess.TimeoutExpired as exc:
            raise RuntimeError("Strata startup timed out. Check status before retrying.") from exc
        if result.returncode:
            raise RuntimeError(f"Strata start failed ({result.returncode}). "
                               f"Run strata runtime status --profile launch-{self.profile}")

    def ensure(self):
        state, context = self.inspect()
        if state == "offline":
            self.client = None
            self._start()
            state, context = self.inspect()
        if state == "unloaded":
            self.client = None
            print("[Model] Loading...", flush=True)
            if self._control("/load") != "loaded":
                raise RuntimeError("Strata did not confirm loading.")
            state, context = self.inspect()
        if state != "loaded":
            raise RuntimeError("Strata is not ready. Retry load.")
        if self.client is None or context != self.client.context:
            self.client = self.factory()
            self.client.always_name = self.always_name
            print("[Model]", self.model, "| context", self.client.context, "| native /v1/tokenize")
        return self.client

    def eject(self):
        state, _ = self.inspect()
        if state == "loaded":
            result = self._control("/unload")
            if result not in ("unloaded", "not loaded"):
                raise RuntimeError(f"Strata cannot unload ({result}).")
            state, _ = self.inspect()
            if state == "loaded":
                raise RuntimeError("Model is still loaded. Another client may have reloaded it.")
        self.client = None
        return state
