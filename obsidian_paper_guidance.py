"""Compatibility import for worker/tests; implementation lives beside the web app."""
from web.paper_guidance import build_position_guidance, update_scalp_trailing_stop

__all__ = ["build_position_guidance", "update_scalp_trailing_stop"]
