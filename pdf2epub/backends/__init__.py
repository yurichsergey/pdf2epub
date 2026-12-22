"""Backend registry.

Backends are imported lazily so that an unused library is not required.
"""

from __future__ import annotations

from typing import Callable, Dict


def _pymupdf():
    from .pymupdf_backend import PyMuPDFBackend

    return PyMuPDFBackend()


_REGISTRY: Dict[str, Callable[[], object]] = {
    "pymupdf": _pymupdf,
}

DEFAULT_BACKEND = "pymupdf"


def available() -> list:
    return sorted(_REGISTRY)


def get_backend(name: str = DEFAULT_BACKEND):
    try:
        factory = _REGISTRY[name]
    except KeyError as exc:
        raise ValueError(
            f"unknown backend {name!r}; available: {', '.join(available())}"
        ) from exc
    return factory()
