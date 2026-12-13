# ruff: noqa: INP001, S101, D103  # loose tests of the deploy scripts; deploy/ is not a Python package
"""Operator-doc commands must run as written.

Every `smoke_mcp.py` invocation names `--base` and `--email`, every `bootstrap-admin.sh`
invocation names `--email` (the scripts exit without them unless an env var is set, which the
docs do not set), and no doc names the retired `--sem-assinatura` flag of `release-desktop.sh`.
"""

from __future__ import annotations

import re
from pathlib import Path

DEPLOY = Path(__file__).parent
ROOT = DEPLOY.parent
DOCS = [*sorted((ROOT / "docs").rglob("*.md")), DEPLOY / "README.md", ROOT / "desktop" / "INSTALACAO.md"]
SMOKE = re.compile(r"(?:python3?|uv run python)\s+deploy/smoke_mcp\.py([^`\n]*)")
BOOTSTRAP = re.compile(r"bash\s+deploy/bootstrap-admin\.sh([^`\n]*)")


def _find(pattern: re.Pattern[str]) -> list[tuple[Path, int, str]]:
    return [
        (doc, number, match.group(1))
        for doc in DOCS
        for number, line in enumerate(doc.read_text(encoding="utf-8").splitlines(), 1)
        for match in pattern.finditer(line)
    ]


def test_smoke_mcp_invocations_pass_base_and_email() -> None:
    found = _find(SMOKE)
    assert found
    for doc, number, tail in found:
        assert "--base" in tail, f"{doc}:{number} smoke_mcp.py without --base"
        assert "--email" in tail, f"{doc}:{number} smoke_mcp.py without --email"
        assert "--ca" in tail, f"{doc}:{number} smoke_mcp.py without --ca"


def test_bootstrap_admin_invocations_pass_email() -> None:
    found = _find(BOOTSTRAP)
    assert found
    for doc, number, tail in found:
        assert "--email" in tail, f"{doc}:{number} bootstrap-admin.sh without --email"


def test_release_desktop_flag_is_the_scripts() -> None:
    assert "--unsigned" in (DEPLOY / "release-desktop.sh").read_text(encoding="utf-8")
    for doc in DOCS:
        assert "--sem-assinatura" not in doc.read_text(encoding="utf-8"), doc


def test_how_to_names_the_gpu_worker_endpoint_variable() -> None:
    text = (ROOT / "docs/how-to/desenvolver-sem-gpu.md").read_text(encoding="utf-8")
    assert "ECLUME_S3_ENDPOINT_URL" in text
