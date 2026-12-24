"""Shared page-level presentation primitives for the ShuJian Cube console."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import html

import streamlit as st

from lib.presentation.streamlit.brand_art import STUDIO_ART_URI, studio_art_url


def format_task_time(value: object, *, include_zone: bool = True, seconds: bool = False) -> str:
    """Show task timestamps in Beijing time without shifting legacy local times."""
    raw = str(value or "")
    try:
        moment = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if moment.tzinfo is not None:
            moment = moment.astimezone(timezone(timedelta(hours=8)))
            stamp = moment.strftime("%Y-%m-%d %H:%M:%S" if seconds else "%Y-%m-%d %H:%M")
            return stamp + " 北京时间" if include_zone else stamp
    except ValueError:
        pass
    return raw[:19 if seconds else 16].replace("T", " ")


def page_header(title: str, description: str, tag: str = "", *, variant: str = "standard",
                art_kind: str | None = None) -> None:
    """Render the common page masthead used across the primary workspaces."""
    # Keep a semantic Streamlit title for navigation and screen-reader/test support;
    # console_theme hides this framework heading and shows the richer masthead below.
    st.title(title)
    hero_class = "df-page-hero df-page-hero--hub" if variant == "hub" else "df-page-hero"
    if art_kind:
        hero_class += " df-page-hero--illustrated"
    art_url = studio_art_url(art_kind or "hero") if art_kind or variant == "hub" else STUDIO_ART_URI
    st.html(
        f'<section class="{hero_class}">'
        '<div class="df-page-copy">'
        f'<h1>{html.escape(title)}</h1>'
        f'<p>{html.escape(description)}</p>'
        '</div>'
        + (f'<div class="df-page-tag">{html.escape(tag)}</div>' if tag else '')
        + '<div class="df-hero-art" aria-hidden="true"><img src="' + html.escape(art_url, quote=True) + '" alt=""></div>'
        '</section>'
    )


def section_heading(title: str, subtitle: str = "", icon: str = "") -> None:
    """Render a compact icon-led heading inside a content panel."""
    safe_icon = html.escape(icon)
    safe_title = html.escape(title)
    safe_subtitle = html.escape(subtitle)
    st.html(
        '<div class="df-section-heading">'
        + (f'<span class="df-panel-icon">{safe_icon}</span>' if icon else "")
        + '<span><strong>' + safe_title + '</strong>'
        + (f'<small>{safe_subtitle}</small>' if subtitle else "")
        + '</span></div>'
    )


def review_empty_state(title: str, description: str, target: str) -> None:
    """Explain why a review queue is empty and show how samples reach it."""
    safe_title = html.escape(title)
    safe_description = html.escape(description)
    safe_target = html.escape(target)
    st.html(
        '<section class="df-review-empty" aria-label="审核队列状态">'
        '<div class="df-review-empty-main">'
        '<span class="df-review-empty-kicker">REVIEW QUEUE</span>'
        f'<strong>{safe_title}</strong>'
        f'<p>{safe_description}</p>'
        '<div class="df-review-empty-count"><b>0</b><span>待审核样本</span></div>'
        '</div>'
        '<div class="df-review-route">'
        '<span class="df-review-route-title">样本进入审核的流程</span>'
        f'<div><b>01</b><span><strong>选择目标</strong><small>{safe_target}</small></span></div>'
        '<i aria-hidden="true">›</i>'
        '<div><b>02</b><span><strong>自动生成与质检</strong><small>仅合格候选进入队列</small></span></div>'
        '<i aria-hidden="true">›</i>'
        '<div><b>03</b><span><strong>人工复核</strong><small>修订、通过或退回</small></span></div>'
        '</div>'
        '</section>'
    )
