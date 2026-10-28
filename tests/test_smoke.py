"""Smoke tests — confirms the package is importable and the environment is sane."""

import app


def test_package_has_version():
    assert isinstance(app.__version__, str)
    assert app.__version__.count(".") >= 2


def test_core_never_imports_streamlit():
    """ADR-0001: `app.core` must not depend on Streamlit.

    Checked on the source (AST), not on module dicts - the previous check
    looked for the *name* "streamlit" in module namespaces, which a plain
    ``import streamlit as st`` never creates (review M-10).
    """
    import ast
    from pathlib import Path

    core = Path(app.__file__).parent / "core"
    offenders = []
    for path in core.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            names = []
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                names = [node.module]
            if any(n == "streamlit" or n.startswith("streamlit.") for n in names):
                offenders.append(str(path.relative_to(core)))
    assert not offenders, f"app.core imports streamlit in: {offenders}"
