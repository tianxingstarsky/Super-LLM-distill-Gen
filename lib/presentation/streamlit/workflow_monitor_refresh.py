"""One outstanding refresh per visible monitor, independent of reader events."""
from time import monotonic_ns

import streamlit as st


_JS = """
export default function({data, setTriggerValue}) {
    let timer;
    function poll(event="refresh") {
        if (document.hidden) return;
        cleanup();
        setTriggerValue(event, data.seq);
    }
    function visibility() {
        clearTimeout(timer);
        if (!document.hidden) poll("resume");
    }
    function cleanup() {
        clearTimeout(timer);
        document.removeEventListener("visibilitychange", visibility);
    }
    document.addEventListener("visibilitychange", visibility);
    if (!document.hidden) timer = setTimeout(poll, data.delay);
    return cleanup;
}
"""


def monitor_refresh(key, delay_ms, *, on_resume=None):
    # Rearm only after the fragment has produced its next snapshot. The changing
    # sequence belongs to the timer, so unchanged iframe props can be coalesced.
    timer = st.components.v2.component("workflow_monitor_refresh", js=_JS)
    timer(key="monitor-refresh:" + key, data=dict(seq=str(monotonic_ns()), delay=delay_ms),
          on_refresh_change=lambda: None, on_resume_change=on_resume or (lambda: None))
