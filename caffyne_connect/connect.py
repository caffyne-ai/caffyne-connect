"""Connecting this site to Caffyne from the Caffyne page, by a System Manager: by signing in to Caffyne (begin, finish)
or with a pasted connection code (with_code)."""

import base64
import hashlib
import json
import secrets
from urllib.parse import urlencode, urlsplit

import frappe

from caffyne_connect import timed, tokens
from caffyne_connect.api import from_platform
from caffyne_connect.refusing import NotAllowed, refuse

MARK = "caffyne-"
# The code format this version reads.
READS = 2
CARRIES = {
	"shell": "shell_origin",
	"key": "site_key",
}


def read(code):
	"""What a code says, or a plain reason why it is not one."""
	text = "".join(str(code or "").split())
	if not text.startswith(MARK):
		frappe.throw("That is not a connection code from Caffyne. Copy the whole line it showed and try again.")
	try:
		body = text[len(MARK) :]
		said = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
	except Exception:
		frappe.throw("The connection code is not whole. Copy the whole line Caffyne showed and try again.")
	if not isinstance(said, dict) or said.get("v") != READS:
		frappe.throw("This connection code is for a newer Caffyne Connect. Update it on this site, then paste the code again.")
	missing = [name for name in CARRIES if not isinstance(said.get(name), str) or not said[name].strip()]
	if missing or len(said["key"]) < 32 or not all(said[name].startswith(("https://", "http://")) for name in ("shell",)):
		frappe.throw("The connection code is not whole. Copy the whole line Caffyne showed and try again.")
	# Whether Caffyne made this site for a new business.
	return {**{name: said[name].strip() for name in CARRIES}, "made": said.get("made") is True}


def with_code(code):
	"""Connects this site with the code Caffyne showed for it, and tells Caffyne."""
	from caffyne_connect import hello, settings

	from caffyne_connect import tokens

	said = read(code)
	settings.save(**{setting: said[name] for name, setting in CARRIES.items()}, made="1" if said["made"] else None, connected_on=frappe.utils.now())
	# Connecting approves Caffyne's sign-in for the whole site.
	tokens.ensure_client()
	hello.installed()


# ---- connecting by signing in ----

WAITS = 600
PER_MINUTE = 10
PENDING = "caffyne-connect:{}"


def _local(host):
	return host in ("localhost", "127.0.0.1") or host.endswith(".localhost")


def here():
	"""This site's address from the browser's Origin header for this host: https, or a development host."""
	request = getattr(frappe.local, "request", None)
	host = str(getattr(request, "host", "") or "").split(":")[0].strip().lower()
	origin = urlsplit(str((getattr(request, "headers", None) or {}).get("Origin", "") or "").strip())
	named = (origin.hostname or "").lower()
	if not host or named != host or origin.scheme not in ("https", "http") or origin.path or origin.username:
		frappe.throw("Open this page from the site's own address, then try again.")
	if origin.scheme != "https" and not _local(host):
		frappe.throw("Connecting to Caffyne needs this site to be opened over a secure (https) connection.")
	return f"{origin.scheme}://{origin.netloc.lower()}"


def caffyne_address(address):
	"""Caffyne's address: an https origin, or http on a development host only."""
	parts = urlsplit(str(address or "").strip())
	host = (parts.hostname or "").lower()
	if not host or parts.username or parts.password or parts.scheme not in ("https", "http") or (parts.scheme == "http" and not _local(host)):
		frappe.throw("Caffyne's address for this site is not a secure (https) address.")
	return f"{parts.scheme}://{parts.netloc.lower()}"


def _paced(what):
	"""Counts this request against the user's allowance for the minute; refused past it."""
	cache = frappe.cache()
	key = cache.make_key(f"caffyne-connect-{what}:{frappe.session.user}")
	count = cache.incr(key)
	if count == 1:
		cache.expire(key, 60)
	if count > PER_MINUTE:
		frappe.throw("Too many tries. Wait a minute and try again.", frappe.RateLimitExceededError)


def begin():
	"""Begins connecting by signing in: keeps a state and verifier for this user, and answers the Caffyne address to
	open."""
	from caffyne_connect import settings
	from caffyne_connect.release import frappe_major

	_paced("begin")
	site = here()
	caffyne = caffyne_address(settings.caffyne())
	state, verifier = secrets.token_urlsafe(32), secrets.token_urlsafe(48)
	timed.keep(PENDING.format(state), json.dumps({"user": frappe.session.user, "verifier": verifier, "site": site, "caffyne": caffyne}), WAITS)
	page = "/desk/caffyne" if frappe_major() >= 16 else "/app/caffyne"
	challenge = tokens.b64url(hashlib.sha256(verifier.encode()).digest())
	return {"open": f"{caffyne}/connect-site?" + urlencode({"site": site, "page": page, "site_state": state, "challenge": challenge})}


def finish(code, state):
	"""Finishes connecting: for a state this user began, claims the connection code with the one-time code and the
	verifier."""
	import requests

	_paced("finish")
	key = PENDING.format(str(state or "")[:200])
	kept = frappe.cache().get_value(key)
	frappe.cache().delete_value(key)
	begun = json.loads(kept) if isinstance(kept, str) and kept else None
	if not begun or begun.get("user") != frappe.session.user or begun.get("site") != here():
		frappe.throw("This connection was not started here, or it has run out. Start again.")
	try:
		got = requests.post(f"{begun['caffyne']}/api/connect/claim", json={"code": str(code or "")[:200], "verifier": begun["verifier"], "site": begun["site"]}, timeout=20, allow_redirects=False)
	except requests.RequestException:
		frappe.throw("Caffyne could not be reached from this site's server. Check that it can make https connections, then try again.")
	try:
		body = got.json()
	except ValueError:
		body = {}
	if got.status_code != 200 or not isinstance(body, dict) or not isinstance(body.get("code"), str):
		detail = body.get("detail") if isinstance(body, dict) else None
		said = detail.get("said") if isinstance(detail, dict) else ""
		frappe.throw(str(said or "Caffyne did not accept this connection. Start again."))
	said = read(body["code"])
	if caffyne_address(said["shell"]) != begun["caffyne"]:
		frappe.throw("Caffyne answered for another address. Start again.")
	with_code(body["code"])


def forgotten():
	"""Caffyne no longer holds this site: drops the connection and tells open Caffyne pages."""
	from caffyne_connect import push, settings, tokens

	from_platform()
	tokens.drop_client("disconnected")
	settings.save(site_key="", shell_origin="", connected_on="")
	frappe.db.set_global(settings.HEARD_KEY, None)
	frappe.db.set_global(push.WATCHED, None)
	push.forget_watched()
	frappe.cache().delete_value(settings.HEARD)
	return {"forgotten": True}


def rotate():
	"""Makes a new connection secret beside the current one."""
	from caffyne_connect import settings

	from_platform()
	key, generation = settings.begin_replacing()
	return {"key": key, "generation": generation}


def rotate_confirm():
	"""Makes the new secret current; the one before stays accepted for PREVIOUS_SECONDS."""
	from caffyne_connect import settings

	presented = from_platform()
	pending = settings._state().get(settings.PENDING_GENERATION)
	if pending and presented == int(pending):
		return {"generation": settings.finish_replacing()}
	if not pending and presented == settings.generation():
		return {"generation": presented}
	refuse(NotAllowed, right="confirm_key")


def uninstalled():
	"""On uninstall: drops the connection and everything the connector kept."""
	from frappe.cache_manager import clear_defaults_cache
	from frappe.utils.password import delete_all_passwords_for

	from caffyne_connect import kept, push, settings, through, tokens

	tokens.drop_client("uninstalled")
	delete_all_passwords_for(*settings.SECRET[:2])
	frappe.db.sql("delete from `tabDefaultValue` where parent = '__global' and defkey like %s", ("caffyne\\_%",))
	clear_defaults_cache("__global")
	for key in (push.CACHE, settings.HEARD, settings.LINK):
		frappe.cache().delete_value(key)
	# Its scheduled jobs go with it: until the next migrate the scheduler would otherwise run code that is gone.
	for name in frappe.get_all("Scheduled Job Type", filters={"method": ["like", "caffyne_connect.%"]}, pluck="name"):
		frappe.delete_doc("Scheduled Job Type", name, ignore_permissions=True, force=True)
	# Its own tables, made when it was installed: the outbox, the kept keys, what was done through Caffyne, the tokens.
	for table in (push.TABLE, kept.KEPT, through.TABLE, tokens.TABLE):
		frappe.db.sql_ddl(f"drop table if exists `{table}`")
