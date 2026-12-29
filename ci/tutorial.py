"""Run the published tutorial using just the installed wheel."""

import re
import subprocess
import sys
from pathlib import Path

root = Path(__file__).resolve().parents[1]
doc = root / "docs/getting-started.md"
code = re.findall(r"^```python\n(.*?)^```", doc.read_text(), re.MULTILINE | re.DOTALL)
if len(code) < 5 or sys.flags.optimize:
    raise SystemExit("Expected executable tutorial with assertions enabled")
subprocess.run([sys.executable, "-I", str(root / "ci/docs.py")], check=True)
subprocess.run([sys.executable, "-I", "-c", "\n".join(code)], check=True)

# The README assumes a configured Django project. Start with the tutorial's
# schema in a new interpreter so test preferences cannot leak between guides.
examples = re.findall(
    r"^```python\n(.*?)^```", (root / "README.md").read_text(), re.MULTILINE | re.DOTALL
)
if len(examples) != 1:
    raise SystemExit("Review the README example coverage")
check = """
assert sorted(plan.deliveries.values_list("account", "state")) == [
    ("crm", "ready"), ("email", "suppressed")
]
assert plan.deliveries.get(account="email").payload == {}
"""
subprocess.run(
    [sys.executable, "-I", "-c", "\n".join([code[0], examples[0], check])], check=True
)
