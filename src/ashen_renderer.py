"""Backwards-compatibility shim routing legacy `ashen_renderer` imports to native MIT `rocko_renderer`."""

from __future__ import annotations

import rocko_renderer
from rocko_renderer import (  # noqa: F401
    CLAY_BASE_COLOR,
    DEFAULT_BASE_COLOR,
    DEFAULT_PALETTE,
    VALID_PASS_MODES,
    main,
    render_scene,
)

__all__ = [
    "CLAY_BASE_COLOR",
    "DEFAULT_BASE_COLOR",
    "DEFAULT_PALETTE",
    "VALID_PASS_MODES",
    "main",
    "render_scene",
    "rocko_renderer",
]


if __name__ == "__main__":
    raise SystemExit(main())
