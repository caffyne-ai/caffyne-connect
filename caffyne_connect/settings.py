"""The connection settings: Caffyne's address, the secret shared with Caffyne, and whether routines may create records.
Changed only on the Caffyne page by a System Manager."""

import frappe

from caffyne_connect import timed

SECRET = ("Caffyne Connect", "Caffyne Connect", "site_key")
KEYS = {"shell_origin": "caffyne_shell_origin", "routines_make_records": "caffyne_routines_make_records", "connected_on": "caffyne_connected_on", "latest": "caffyne_connector_latest", "made": "caffyne_made"}
# When Caffyne last called here.
HEARD = "caffyne_connect:heard"
HEARD_KEY = "caffyne_heard_at"
HEARD_EVERY = 600


def stored(key):
	"""A site-wide value as the database holds it now, never a cached copy."""
	got = frappe.db.sql("select defvalue from `tabDefaultValue` where parent = '__global' and defkey = %s", (key,))
	return got[0][0] if got else None


def site_value(key):
	"""A site-wide value: from its row while this transaction holds writes, as it may hold a change of its own that the
	site's cache, refilled by another process, does not; otherwise as the site caches it."""
	return stored(key) if frappe.db.transaction_writes else frappe.db.get_global(key)


def _value(name):
	return site_value(KEYS[name]) or ""


def shell():
	"""The address of the Caffyne app allowed to show this site, or ""."""
	return str(_value("shell_origin")).strip()


def made():
	"""Whether Caffyne made this site for a new business."""
	return str(_value("made")) == "1"


# Caffyne's address before the site is connected.
CAFFYNE = "https://app.caffyne.ai"


def caffyne():
	"""The Caffyne this site connects to: its connected one, else the configured or default address."""
	return (shell() or str(frappe.conf.get("caffyne_url") or "").strip() or CAFFYNE).rstrip("/")


def site_key():
	"""The connection secret, or "" when not connected."""
	if not shell():
		return ""
	return _secret(SECRET[2])


def _secret(field):
	from frappe.utils.password import get_decrypted_password

	return get_decrypted_password(*SECRET[:2], fieldname=field, raise_exception=False) or ""


# One key per purpose: call, desk, push, oidc.
PURPOSES = ("call", "desk", "push", "oidc")


def purpose_key(secret, purpose):
	import hashlib
	import hmac

	if purpose not in PURPOSES:
		raise ValueError(purpose)
	return hmac.new(str(secret).encode(), f"caffyne-connection:{purpose}".encode(), hashlib.sha256).hexdigest() if secret else ""


def key_for(purpose):
	return purpose_key(site_key(), purpose)


PENDING_FIELD = "pending_key"
PREVIOUS_FIELD = "previous_key"
GENERATION = "caffyne_key_generation"
PENDING_GENERATION = "caffyne_key_pending_generation"
PREVIOUS_UNTIL = "caffyne_key_previous_until"
REPLACED_ON = "caffyne_key_replaced_on"
PREVIOUS_SECONDS = 600


def _state():
	"""The secret's generation, the pending one's, and when the one before stops being accepted, as the database holds
	them now."""
	names = (GENERATION, PENDING_GENERATION, PREVIOUS_UNTIL)
	return dict(frappe.db.sql("select defkey, defvalue from `tabDefaultValue` where parent = '__global' and defkey in %s", (names,)))


def generation(state=None):
	try:
		return int((state or _state()).get(GENERATION) or (1 if site_key() else 0))
	except ValueError:
		return 0


def accepted(purpose):
	"""The keys of this purpose accepted now, each with its generation."""
	import time

	current = site_key()
	if not current:
		return []
	state = _state()
	now = generation(state)
	out = [(now, purpose_key(current, purpose))]
	pending = state.get(PENDING_GENERATION) and _secret(PENDING_FIELD)
	if pending:
		out.append((int(state[PENDING_GENERATION]), purpose_key(pending, purpose)))
	try:
		within = float(state.get(PREVIOUS_UNTIL) or 0) > time.time()
	except ValueError:
		within = False
	previous = within and _secret(PREVIOUS_FIELD)
	if previous:
		out.append((now - 1, purpose_key(previous, purpose)))
	return out


def matched(purpose, given, seal=None):
	"""The generation whose key of this purpose `given` is, else None."""
	import hmac

	found = None
	for gen, key in accepted(purpose):
		if hmac.compare_digest(str(seal(key) if seal else key), str(given or "")) and given:
			found = gen if found is None else found
	return found


def _drop(field):
	frappe.db.delete("__Auth", {"doctype": SECRET[0], "name": SECRET[1], "fieldname": field})


def begin_replacing():
	"""The pending secret, made now if there is none, with its generation."""
	import secrets

	from frappe.utils.password import set_encrypted_password

	state = _state()
	held = state.get(PENDING_GENERATION) and _secret(PENDING_FIELD)
	if held:
		return held, int(state[PENDING_GENERATION])
	new = secrets.token_urlsafe(32)
	set_encrypted_password(*SECRET[:2], new, fieldname=PENDING_FIELD)
	gen = generation(state) + 1
	frappe.db.set_global(PENDING_GENERATION, str(gen))
	return new, gen


def finish_replacing():
	"""The pending secret becomes current; answers its generation."""
	import time

	from frappe.utils.password import set_encrypted_password

	pending, gen = _secret(PENDING_FIELD), _state().get(PENDING_GENERATION)
	if not pending or not gen:
		return generation()
	set_encrypted_password(*SECRET[:2], site_key(), fieldname=PREVIOUS_FIELD)
	set_encrypted_password(*SECRET[:2], pending, fieldname=SECRET[2])
	_drop(PENDING_FIELD)
	frappe.db.set_global(GENERATION, str(gen))
	frappe.db.set_global(PENDING_GENERATION, None)
	frappe.db.set_global(PREVIOUS_UNTIL, str(time.time() + PREVIOUS_SECONDS))
	frappe.db.set_global(REPLACED_ON, frappe.utils.now())
	forget_link()
	return int(gen)


def routines_make_records():
	return str(_value("routines_make_records")) == "1"


# Whether Caffyne still holds this site: "connected", "not_connected" or "unreachable".
LINK = "caffyne_connect:link"
# The last of these the open pages were told.
LINK_SAID = "caffyne_connect:link_said"
LINK_EVERY = 60
LINK_WAIT = 4


def link(ask=True):
	"""Whether Caffyne holds this site; "" when not connected. ask=False: only what was last heard."""
	if not shell():
		return ""
	# Read past the request's own copy.
	held = frappe.cache().get_value(LINK, expires=True)
	if held or not ask:
		return str(held or "")
	now = _ask_link()
	if _link_is(now):
		_tell()
	return now


def _link_is(now):
	"""Keeps what was heard of the link; True when the open pages have not been told it."""
	timed.keep(LINK, now, LINK_EVERY)
	if frappe.cache().get_value(LINK_SAID, expires=True) == now:
		return False
	frappe.cache().set_value(LINK_SAID, now)
	return True


def _link_addresses():
	"""Where to ask Caffyne, in order."""
	from caffyne_connect import push

	return push.caffyne_addresses("/v1/connect/known", "/api/connect/known")


def _ask_link():
	"""Asks Caffyne whether it holds this site."""
	import hashlib
	import hmac
	import json
	import time

	import requests

	from caffyne_connect.api import fingerprint

	key = site_key()
	if not key:
		return "not_connected"
	body = json.dumps({"site": frappe.utils.get_url(), "fingerprint": fingerprint(key), "at": time.time()}, separators=(",", ":")).encode()
	seal = "v1=" + hmac.new(key_for("push").encode(), b"v1.known." + body, hashlib.sha256).hexdigest()
	for at in _link_addresses():
		try:
			got = requests.post(at, data=body, headers={"Content-Type": "application/json", "X-Caffyne-Seal": seal}, timeout=LINK_WAIT)
		except requests.exceptions.RequestException:
			continue
		try:
			known = got.json().get("known") if got.status_code == 200 else None
		except ValueError:
			known = None
		if known is True:
			return "connected"
		if known is False:
			return "not_connected"
	return "unreachable"


def forget_link():
	frappe.cache().delete_value(LINK)


CHANGED = "caffyne_connection"


def _changed():
	"""Tells every open Caffyne page to read its status again, once the change is committed."""
	frappe.publish_realtime(CHANGED, {}, after_commit=True)


def _tell():
	"""Tells every open Caffyne page and desk now, for what is not in the database."""
	frappe.publish_realtime(CHANGED, {})


def heard():
	"""Caffyne called with the key, so it holds this site: the pages are told when that is news."""
	news = _link_is("connected")
	now = frappe.utils.now_datetime()
	last = frappe.cache().get_value(HEARD)
	# While the site is closed to changes (moving.held) nothing is written.
	if not frappe.flags.read_only and (not last or (now - frappe.utils.get_datetime(last)).total_seconds() >= HEARD_EVERY):
		news = not stored(HEARD_KEY) or news
		frappe.db.set_global(HEARD_KEY, str(now))
		frappe.db.commit()  # nosemgrep: frappe-manual-commit
		timed.keep(HEARD, str(now), 30 * 86400)
	if news:
		_tell()


def _release(text):
	out = []
	for part in str(text or "").strip().split("."):
		digits = "".join(c for c in part if c.isdigit()) if part[:1].isdigit() else ""
		if not digits:
			break
		out.append(int(digits))
	return tuple(out)


def told_latest(version):
	"""Stores the latest Caffyne Connect version Caffyne reports, when it changes."""
	version = str(version or "").strip()[:20]
	if version and _release(version) and version != _value("latest") and not frappe.flags.read_only:
		frappe.db.set_global(KEYS["latest"], version)
		frappe.db.commit()  # nosemgrep: frappe-manual-commit
		from caffyne_connect import release

		release.soon()


def ensure_encryption_key():
	"""Makes sure the site has its encryption key."""
	from frappe.utils.password import get_encryption_key

	get_encryption_key()


def save(**values):
	"""Keeps what is given: site_key in the password store, the rest as site-wide values."""
	from frappe.utils.password import set_encrypted_password

	connection = "site_key" in values
	frappe.db.after_rollback.add(frappe.clear_cache)
	if connection:
		key = str(values.pop("site_key") or "")
		set_encrypted_password(*SECRET[:2], key, fieldname=SECRET[2])
		for field in (PENDING_FIELD, PREVIOUS_FIELD):
			_drop(field)
		frappe.db.set_global(GENERATION, "1" if key else None)
		for name in (PENDING_GENERATION, PREVIOUS_UNTIL, REPLACED_ON):
			frappe.db.set_global(name, None)
		frappe.cache().delete_value(HEARD)
	if connection or "shell_origin" in values:
		forget_link()
	for name, value in values.items():
		if name == "routines_make_records":
			value = "1" if value and str(value) not in ("0", "False", "false") else "0"
		frappe.db.set_global(KEYS[name], str(value) if value not in (None, "") else None)
	_changed()


# ---- the page ----


@frappe.whitelist()
def status():
	"""What the Caffyne page shows. Any signed-in desk user may view it; only a System Manager may change it."""
	from caffyne_connect import __version__, release

	heard = site_value(HEARD_KEY) or ""
	# Computed in the site's time zone.
	ago = max(0, int((frappe.utils.now_datetime() - frappe.utils.get_datetime(heard)).total_seconds())) if heard else None
	return {
		"connected": bool(shell()),
		"link": link(),
		"shell": shell(),
		"connected_on": str(_value("connected_on")),
		"heard": str(heard),
		"heard_ago": ago,
		"routines": routines_make_records(),
		"may_change": "System Manager" in frappe.get_roles(),
		"version": __version__,
		**({"release": release.known()} if "System Manager" in frappe.get_roles() else {}),
		**({"key": {"generation": generation(), "replaced": str(stored(REPLACED_ON) or "")}} if shell() and frappe.has_permission("Caffyne Call", "read") else {}),
	}


@frappe.whitelist()
def connection(again=0):
	"""Whether Caffyne still holds this site. again: asked now, not as last heard."""
	from caffyne_connect.desk import may_use

	if not may_use() and "System Manager" not in frappe.get_roles():
		frappe.throw("Not permitted", frappe.PermissionError)
	if str(again) in ("1", "true", "True"):
		forget_link()
	return {"link": link()}


@frappe.whitelist(methods=["POST"])
def connect(code):
	"""Connect this site with the code Caffyne showed for it."""
	frappe.only_for("System Manager")
	from caffyne_connect.connect import with_code

	with_code(code)
	return status()


@frappe.whitelist(methods=["POST"])
def begin_connecting():
	"""Begins connecting this site by signing in to Caffyne: answers the address of Caffyne's page to open."""
	frappe.only_for("System Manager")
	from caffyne_connect.connect import begin

	return begin()


@frappe.whitelist(methods=["POST"])
def finish_connecting(code, state):
	"""Finishes connecting this site by signing in, with the one-time code Caffyne sent back to the page."""
	frappe.only_for("System Manager")
	from caffyne_connect.connect import finish

	finish(code, state)
	return status()


@frappe.whitelist(methods=["POST"])
def check_release():
	"""The page's "Check for a newer version", for a System Manager."""
	frappe.only_for("System Manager")
	from caffyne_connect import release

	release.check()
	return status()


@frappe.whitelist(methods=["POST"])
def set_routines(on):
	"""Lets routines create records here as the people who set them up, with their permissions (on), or only read (off)."""
	frappe.only_for("System Manager")
	save(routines_make_records=1 if str(on).lower() in ("1", "true", "yes", "on") else 0)
	return status()
