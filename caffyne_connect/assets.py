"""Addresses of the app's own scripts, as the site's pages include them."""

import hashlib
from functools import cache
from pathlib import Path

PUBLIC = Path(__file__).parent / "public"


@cache
def versioned(name: str) -> str:
	"""The script's address, which changes when its content does."""
	content = (PUBLIC / name).read_bytes()
	return f"/assets/caffyne_connect/{name}?v={hashlib.sha256(content).hexdigest()[:12]}"
