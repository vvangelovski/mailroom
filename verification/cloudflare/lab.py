"""Run the shared inspection scenarios through the local Cloudflare runtime."""

import json

import requests

from verification import recovery_tests

from .bridge import Runtime


class WorkerSimulation(recovery_tests.Simulation):
    def __init__(self, runtime):
        super().__init__()
        self.runtime = runtime

    def invoke(self, path, method, auth, event=None, token=""):
        command = {
            "path": path,
            "method": method,
            "headers": {"Authorization": auth.decode(), "X-Attempt": token},
        }
        if event is not None:
            command["body"] = json.dumps(event)
        result = self.runtime.exchange(command)[0]
        response = requests.Response()
        response.status_code = result["status"]
        response._content = result["body"].encode()
        response._content_consumed = True
        return response


class WorkerRecovery(recovery_tests.RecoveryLab):
    def service(self):
        return WorkerSimulation(self.enterContext(Runtime()))
