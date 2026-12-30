"""Adoption rehearsal against a wheel with only Django installed."""

import re
import sys
from importlib.util import find_spec
from pathlib import Path

if not sys.flags.isolated or sys.flags.optimize:
    raise SystemExit("Run python -I ci/beta.py with assertions enabled")
for dependency in ("boto3", "ledgerroom", "backroom", "celery", "django_tasks"):
    if find_spec(dependency):
        raise SystemExit(f"Expected a clean environment without {dependency}")
guide = Path(__file__).resolve().parents[1] / "docs" / "adoption.md"
blocks = re.findall(
    r"^```python\n(.*?)^```", guide.read_text(), re.MULTILINE | re.DOTALL
)
if len(blocks) != 7:
    raise SystemExit("Review adoption tutorial coverage")
exec(compile("\n".join(blocks), str(guide), "exec"), {})  # noqa: S102 - repository tutorial in isolated CI
print("Standalone adoption scenarios passed")
