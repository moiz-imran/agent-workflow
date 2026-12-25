"""Run from the repo root: python3 -I bin/test_fieldrefs.py (test files are not installed)."""
import os
import subprocess
import sys
import tempfile
from pathlib import Path

d = tempfile.mkdtemp()
os.makedirs(f"{d}/repo/pkg")
Path(f"{d}/repo/pkg/store.py").write_text(
    "class Repo:\n"
    "    async def read_ctx(self, qid):\n"
    "        return doc['orderContext']\n"
    "    def unrelated(self):\n"
    "        return 'orderContextual'\n")
Path(f"{d}/repo/pkg/service.py").write_text(
    "class Svc:\n"
    "    async def show(self, q):\n"
    "        return await self._repo.read_ctx(q)\n")
Path(f"{d}/repo/pkg/api.py").write_text(
    "async def route(svc):\n"
    "    return await svc.show(1)\n")
here = os.path.dirname(os.path.abspath(__file__))
run = lambda *a: subprocess.run([sys.executable, "-I", f"{here}/fieldrefs.py", "--field", "orderContext", *a, f"{d}/repo"],
                                capture_output=True, text=True, check=True).stdout
out = run()
assert "`Repo.read_ctx`" in out, out            # hop 1: field mention, innermost function
assert "unrelated" not in out, out              # whole-word match only
assert "`Svc.show`" in out, out                 # hop 2: caller through an injected port
assert "`route`" not in out, out                # default depth 1 stops here
assert "`route`" in run("--depth", "2"), out    # depth 2 follows one more level
print("ok")
