"""AC-8: the service must not import anything that can reach the network or load torch."""

import ast
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FORBIDDEN = ("torch", "transformers", "requests", "urllib.request", "huggingface_hub",
             "http.client", "httpx", "socket", "aiohttp")

# (file, "class"/"def", name): imports inside these blocks are the documented exceptions.
EXCEPTIONS = {
    ("nas/embedder.py", "class", "ClipEmbedder"): {"torch", "transformers"},
    ("nas/tools/fetch_model.py", "def", "download"): {"huggingface_hub"},
}


def forbidden_name(name: str):
    for bad in FORBIDDEN:
        if name == bad or name.startswith(bad + "."):
            return bad
    return None


def imported_names(node):
    if isinstance(node, ast.Import):
        return [a.name for a in node.names]
    if isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
        return [node.module] + [f"{node.module}.{a.name}" for a in node.names]
    return []


def violations():
    found = []
    for path in sorted((ROOT / "nas").rglob("*.py")):
        rel = path.relative_to(ROOT).as_posix()
        tree = ast.parse(path.read_text(encoding="utf-8"))
        allowed_ranges = []
        for node in ast.walk(tree):
            kind = "class" if isinstance(node, ast.ClassDef) else "def" if isinstance(node, ast.FunctionDef) else None
            if kind and (rel, kind, node.name) in EXCEPTIONS:
                allowed_ranges.append((node.lineno, node.end_lineno, EXCEPTIONS[(rel, kind, node.name)]))
        for node in ast.walk(tree):
            for name in imported_names(node):
                bad = forbidden_name(name)
                if bad is None:
                    continue
                ok = any(lo <= node.lineno <= hi and bad.split(".")[0] in mods
                         for lo, hi, mods in allowed_ranges)
                if not ok:
                    found.append(f"{rel}:{node.lineno} imports {name}")
    return found


class NoNetworkTest(unittest.TestCase):
    def test_no_forbidden_imports_in_service_code(self):
        self.assertEqual(violations(), [])

    def test_scanner_finds_the_expected_exceptions(self):
        # guards against the scan silently passing because it matched nothing
        text = (ROOT / "nas/embedder.py").read_text(encoding="utf-8")
        self.assertIn("import torch", text)
        tree = ast.parse(text)
        names = [n for node in ast.walk(tree) for n in imported_names(node)]
        self.assertIn("torch", names)

    def test_scanner_flags_a_bad_import(self):
        for src in ("import requests", "import urllib.request", "from urllib import request",
                    "from huggingface_hub import snapshot_download", "import torch"):
            node = ast.parse(src).body[0]
            self.assertTrue(any(forbidden_name(n) for n in imported_names(node)), src)

    def test_importing_the_service_does_not_load_torch(self):
        code = ("import sys, nas.api, nas.search, nas.credits, nas.__main__, nas.embedder, nas.indexer\n"
                "bad = [m for m in ('torch','transformers','requests','huggingface_hub') if m in sys.modules]\n"
                "sys.exit(1 if bad else 0)\n")
        res = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True)
        self.assertEqual(res.returncode, 0, res.stderr)


if __name__ == "__main__":
    unittest.main()
