"""Caffyne's chat inside the site's desk, for people with the Caffyne User role."""

import hashlib
import hmac
import json
import secrets
import time

import frappe
from caffyne_connect.refusing import Misshapen, refuse

from caffyne_connect import settings, tokens
from caffyne_connect.api import from_platform

ROLE = "Caffyne User"
NEEDS_EVENT = "caffyne_needs"
# How long an assertion is good for.
SECONDS = 30
PER_MINUTE = 20


def ensure_role():
	"""Creates the Caffyne User role if it is not there."""
	if frappe.db.exists("Role", ROLE):
		return
	frappe.get_doc({"doctype": "Role", "role_name": ROLE, "desk_access": 1}).insert(ignore_permissions=True)


def drop_role():
	"""On uninstall, removes the Caffyne User role and its holding by anyone: without the app it gives nothing."""
	if not frappe.db.exists("Role", ROLE):
		return
	held = frappe.get_all("Has Role", filters={"role": ROLE, "parenttype": "User"}, pluck="parent")
	frappe.db.delete("Has Role", {"role": ROLE})
	frappe.delete_doc("Role", ROLE, ignore_permissions=True, force=True)
	for user in set(held):
		frappe.clear_cache(user=user)


def holds_role(user):
	"""Whether the user is assigned the Caffyne User role."""
	if not user or user == "Guest":
		return False
	return bool(frappe.db.exists("Has Role", {"parenttype": "User", "parent": user, "role": ROLE}))


def on_apps_screen():
	"""Whether the signed-in user sees Caffyne's tile on the apps screen: Caffyne Users and System Managers, never
	website users."""
	user = frappe.session.user
	if not _other_tiles():
		return False
	if user == "Administrator":
		return True
	if not user or user == "Guest" or frappe.get_cached_value("User", user, "user_type") != "System User":
		return False
	return holds_role(user) or "System Manager" in frappe.get_roles(user)


def _other_tiles():
	return any(app not in ("frappe", "caffyne_connect") and frappe.get_hooks("add_to_apps_screen", app_name=app) for app in frappe.get_installed_apps())


def _impersonated():
	"""Whether an administrator is impersonating the user."""
	data = getattr(getattr(frappe, "session", None), "data", None) or {}
	return bool(data.get("impersonated_by"))


def _address(user):
	"""The address this site has for the user, or ""."""
	return str(frappe.get_cached_value("User", user, "email") or "").strip().lower()


def may_use(user=None):
	"""Whether the user may open Caffyne in this desk."""
	from caffyne_connect.api import works_here

	user = user or frappe.session.user
	if not settings.shell() or not works_here(user) or not holds_role(user):
		return False
	return bool(frappe.get_cached_value("User", user, "enabled")) and bool(_address(user))


def given():
	"""What desk.js needs to draw the row for the signed-in user, or None when they may not use Caffyne here."""
	if not may_use() or _impersonated():
		return None
	if settings.link(ask=False) == "not_connected":
		return None
	from caffyne_connect import code_keys

	return {"shell": settings.shell(), "code": code_keys.given()}


@frappe.whitelist()
def mine():
	"""What given() says for the signed-in user now, read again by desk.js when the connection changed."""
	return given()


def boot(bootinfo):
	"""Adds what desk.js needs to the boot info, for a user who may use it."""
	desk = given()
	if desk:
		bootinfo["caffyne_desk"] = desk


def _host():
	request = getattr(frappe.local, "request", None)
	return str(getattr(request, "host", "") or "").split(":")[0].strip().lower()


def _paced(user):
	"""Counts this request against the user's allowance for the minute; False past it."""
	cache = frappe.cache()
	key = cache.make_key(f"caffyne-desk-assertions:{user}")
	count = cache.incr(key)
	if count == 1:
		cache.expire(key, 60)
	return count <= PER_MINUTE


def assertion():
	"""An assertion that the signed-in user is signed in here now, for Caffyne's panel."""
	user = frappe.session.user
	if user in ("Guest", "") or _impersonated() or not may_use(user):
		frappe.throw("You don't have access to Caffyne here.", frappe.PermissionError)
	if not _paced(user):
		frappe.throw("Too many requests. Wait a minute and try again.", frappe.RateLimitExceededError)
	key = settings.key_for("desk")
	if not key:
		frappe.throw("This site is not connected to Caffyne.", frappe.PermissionError)
	now = int(time.time())
	payload = tokens.b64url(json.dumps({"site": _host(), "user": user.lower(), "email": _address(user), "aud": settings.shell(), "iat": now, "exp": now + SECONDS, "n": secrets.token_hex(16)}, separators=(",", ":")).encode())
	seal = tokens.b64url(hmac.new(str(key).encode(), ("a1." + payload).encode(), hashlib.sha256).digest())
	return {"assertion": f"a1.{payload}.{seal}", "user": user}


def needs(user: str, count: int):
	"""Tells the user's open desk pages how many things wait on them in Caffyne."""
	from_platform()
	user = frappe.db.get_value("User", str(user or "").strip(), "name") or ""
	try:
		count = int(count)
	except (TypeError, ValueError):
		refuse(Misshapen, what="count", given=str(count))
	if count < 0 or not user or not may_use(user):
		return {"told": False}
	frappe.publish_realtime(NEEDS_EVENT, {"count": count, "id": frappe.generate_hash(length=12)}, user=user)
	return {"told": True}
