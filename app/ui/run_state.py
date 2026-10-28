"""Keep a computed result only while it still matches what produced it.

Results (rule runs, drift reports) are stored in ``st.session_state`` so they
survive reruns. The review of v0.3 (finding C-1) showed that storing them
bare is a trap: upload next month's file, change a threshold, or swap the
baseline, and the old verdict stayed on screen under the new inputs.

Each stored run therefore carries a *fingerprint* - a hash of everything it was
computed from (file bytes, config, rules, thresholds). On every rerun the page
recomputes the fingerprint of what is on screen now; a run is shown only if
they match, otherwise the page says the result is out of date.
"""

from __future__ import annotations

import hashlib
from typing import Any

import streamlit as st


def digest(*parts: str | bytes) -> str:
    """Stable hash of any number of text/bytes parts."""
    h = hashlib.sha256()
    for part in parts:
        data = part.encode("utf-8") if isinstance(part, str) else part
        h.update(len(data).to_bytes(8, "big"))  # length prefix: ("ab","c") != ("a","bc")
        h.update(data)
    return h.hexdigest()


def store(key: str, fingerprint: str, value: Any) -> None:
    st.session_state[key] = {"fingerprint": fingerprint, "value": value}


def fetch(key: str, fingerprint: str) -> tuple[Any | None, bool]:
    """Return (value, is_stale). `value` is None unless the stored run matches
    `fingerprint`; `is_stale` is True when a run exists but no longer matches."""
    stored = st.session_state.get(key)
    if not stored:
        return None, False
    if stored["fingerprint"] != fingerprint:
        return None, True
    return stored["value"], False


def clear(key: str) -> None:
    st.session_state.pop(key, None)
