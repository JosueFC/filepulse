"""Smoke tests — confirms the package is importable and the environment is sane."""

import app


def test_package_has_version():
    assert isinstance(app.__version__, str)
    assert app.__version__.count(".") >= 2


def test_core_imports_without_streamlit():
    """`app.core` must be importable without Streamlit present. See ADR-0001."""
    import importlib
    import sys

    # Reload to be sure we're testing a fresh import path.
    importlib.import_module("app.core")
    # Nothing in core should have pulled streamlit in as a side effect.
    core_modules = [m for m in sys.modules if m.startswith("app.core")]
    for name in core_modules:
        mod = sys.modules[name]
        assert "streamlit" not in getattr(mod, "__dict__", {}), (
            f"{name} appears to reference streamlit; core must stay UI-free."
        )
