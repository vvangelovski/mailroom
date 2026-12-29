"""Run the Worker and SQLite-backed Durable Object locally without a listener."""

import json
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, sleep

ROOT = Path(__file__).resolve().parent


class Runtime:
    def __enter__(self):
        self.temp = TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.sequence = 0
        self.process = subprocess.Popen(
            [
                ROOT / "node_modules/.bin/workerd",
                "test",
                "test.capnp",
                "--directory-path",
                f"exchange={self.root}",
            ],
            cwd=ROOT,
            env={},
        )
        return self

    def __exit__(self, kind, *args):
        try:
            if self.process.poll() is None:
                self.write(None)
            if self.process.wait(timeout=5) and not kind:
                raise RuntimeError("Worker test failed")
        finally:
            if self.process.poll() is None:
                self.process.kill()
                self.process.wait()
            self.temp.cleanup()

    def write(self, batch):
        tmp = self.root / "pending"
        tmp.write_text(json.dumps(batch))
        tmp.rename(self.root / f"{self.sequence}.in")
        self.sequence += 1

    def exchange(self, *requests):
        output = self.root / f"{self.sequence}.out"
        self.write(requests)
        end = monotonic() + 10
        while not output.exists():
            if self.process.poll() is not None or monotonic() > end:
                raise RuntimeError("No local Worker response")
            sleep(0.005)
        return json.loads(output.read_text())
