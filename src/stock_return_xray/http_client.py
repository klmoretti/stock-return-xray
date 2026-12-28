#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Thin requests wrapper with default timeouts and stale-CA protection."""

from __future__ import annotations

import requests as _requests

from . import net_env as _net_env  # noqa: F401

DEFAULT_TIMEOUT = 30


class Session(_requests.Session):
    """requests.Session with a fallback timeout."""

    def request(self, method, url, **kwargs):
        kwargs.setdefault("timeout", DEFAULT_TIMEOUT)
        return super().request(method, url, **kwargs)


def request(method, url, **kwargs):
    kwargs.setdefault("timeout", DEFAULT_TIMEOUT)
    return _requests.request(method, url, **kwargs)


def get(url, **kwargs):
    kwargs.setdefault("timeout", DEFAULT_TIMEOUT)
    return _requests.get(url, **kwargs)


def post(url, **kwargs):
    kwargs.setdefault("timeout", DEFAULT_TIMEOUT)
    return _requests.post(url, **kwargs)


def get_text(url, encoding: str | None = None, **kwargs) -> str:
    """Fetch response text with optional explicit encoding (e.g. 'gbk')."""
    resp = get(url, **kwargs)
    if encoding:
        resp.encoding = encoding
    return resp.text


def get_json(url, **kwargs):
    """Fetch and decode JSON response."""
    return get(url, **kwargs).json()


def __getattr__(name: str):
    return getattr(_requests, name)
