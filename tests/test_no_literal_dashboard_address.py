"""No runtime file names the dashboard host; JAWN_OPS_DASHBOARD_URL does."""
import re
import subprocess
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
# host:8081, or the houseofjawn tailnet name / address, written into runtime source.
LITERAL = re.compile(
    r"(localhost|127\.0\.0\.1|100\.122\.208\.15|houseofjawn(\.blowfish-coho\.ts\.net)?|shitbox(\.blowfish-coho\.ts\.net)?):8081"
)
# Documentation keeps historical plans and examples; tests use fake hosts.
SKIP_PREFIXES = ("docs/", "tests/")


def _tracked_files():
    out = subprocess.run(
        ["git", "ls-files"], cwd=REPO, check=True, capture_output=True, text=True
    ).stdout.split()
    return [p for p in out if not p.startswith(SKIP_PREFIXES) and not p.endswith(".md")]


def test_no_runtime_file_writes_a_dashboard_address():
    hits = []
    for rel in _tracked_files():
        path = REPO / rel
        try:
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, FileNotFoundError):
            continue
        for n, line in enumerate(text.splitlines(), 1):
            if LITERAL.search(line):
                hits.append(f"{rel}:{n}")
    assert not hits, "dashboard address written in; read JAWN_OPS_DASHBOARD_URL: " + ", ".join(hits)


def test_the_pattern_catches_the_old_default():
    assert LITERAL.search('"http://localhost:8081/api"')
    assert not LITERAL.search("http://dash.test:8081")
