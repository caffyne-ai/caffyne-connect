"""Request hooks, framing and sign-in, and the calls Caffyne makes to the site."""

import re
from urllib.parse import urlsplit

import frappe
from caffyne_connect.refusing import NotAllowed, RoutineBound, Unsettled, refuse

from caffyne_connect import assets, settings

def reached_by_call(fn):
	"""Marks a connector method reached through `call` (method "caffyne_connect.<module>.<function>") after door's
	check."""
	fn.caffyne_method = True
	return fn


_METHOD = re.compile(r"^/api/(?:v\d+/)?method/([\w.]+)")


def works_here(user):
	"""Whether the user is a desk user (System User), the only users Caffyne acts for."""
	if user in ("Guest", ""):
		return False
	try:
		return frappe.get_cached_value("User", user, "user_type") == "System User"
	except frappe.DoesNotExistError:
		return False


def only_the_people_who_work_here():
	"""Runs before every request."""
	from caffyne_connect import access, ends, flow, grants, moving, rights, rows, tokens
	from caffyne_connect.kept import acting_said, released

	moving.held()
	ends.last_request_closed()
	_no_session_kept()
	tokens.refuse_elsewhere()
	tokens.at_token_endpoint()
	flow.install()
	rows.install()
	grants.install()
	rights.install()
	access.install()
	ours = _desk_only()
	released()
	access.checked()
	if ours or frappe.local.flags.caffyne_pass or acting_said():
		frappe.local.flags.caffyne_acting = True
		rights.watch()
		from caffyne_connect import act  # noqa: F401 - a job it queues is Caffyne's work too


def _no_session_kept():
	"""A call from Caffyne's server is nobody's visit: the request's session is never saved, so it marks no one active on
	the site (Frappe saves it as whoever the request ran as, the person whose token it carried)."""
	given = frappe.get_request_header("X-Caffyne-Site-Key")
	session = getattr(frappe.local, "session_obj", None)
	if given and session is not None and settings.matched("call", given) is not None:
		session.__class__ = _unsaved(type(session))


_UNSAVED = {}


def _unsaved(cls):
	"""The site's session class with nothing saved at the end of the request."""
	if cls not in _UNSAVED:
		_UNSAVED[cls] = type("UnsavedSession", (cls,), {"__slots__": (), "update": lambda self, force=False: False})
	return _UNSAVED[cls]


def _desk_only():
	"""Restricts every method of this app not open to Caffyne's server to desk users, once per request."""
	request = getattr(frappe.local, "request", None)
	found = _METHOD.match(getattr(request, "path", "") or "")
	method = found.group(1) if found else str((getattr(frappe.local, "form_dict", None) or {}).get("cmd") or "")
	if not method.startswith("caffyne_connect."):
		return False
	try:
		fn = frappe.get_attr(method)
	except Exception:  # noqa: BLE001 - an unknown method is left to Frappe to reject
		return False
	user = frappe.session.user
	if fn in frappe.guest_methods or user == "Guest":
		return True
	if not works_here(user):
		refuse(NotAllowed, right="desk")
	return True


@frappe.whitelist(allow_guest=True)
def config():
	"""What the page loader needs: Caffyne's address, the keys that check workspace code, and the connection's
	fingerprint. None of it is secret."""
	from caffyne_connect import code_keys

	shell = settings.shell()
	if not shell:
		return {}
	key = settings.site_key()
	return {"shell": shell, "code": code_keys.given(), **({"held": fingerprint(key)} if key else {})}


def fingerprint(key):
	"""What a connection is known by without its key, the same on the site and in Caffyne."""
	import hashlib

	return hashlib.sha256(("caffyne-connection:" + key).encode()).hexdigest()[:32]


def _counts_as_secure(request):
	"""Whether the browser will accept a Secure cookie for this request."""
	if request is None:
		return False
	if request.scheme == "https":
		return True
	headers = getattr(request, "headers", None) or {}
	if str(headers.get("X-Forwarded-Proto", "") or "").split(",")[0].strip().lower() == "https":
		return True
	if any(str(headers.get(name, "") or "").strip() for name in FETCH_METADATA):
		return True
	host = (getattr(request, "host", "") or "").split(":")[0].lower()
	origin = urlsplit(str(headers.get("Origin", "") or "").strip())
	named = (origin.hostname or "").lower()
	return any(h in ("localhost", "127.0.0.1") or h.endswith(".localhost") for h in (host, named)) or origin.scheme == "https"


# Fetch Metadata headers, set by the browser and not by a page.
FETCH_METADATA = ("Sec-Fetch-Site", "Sec-Fetch-Mode", "Sec-Fetch-Dest", "Sec-Fetch-User")


def inside_caffyne(response=None, request=None):
	"""Runs on every response: lets Caffyne show the site in its frame and keeps the session working there."""
	if response is None:
		return
	shell = settings.shell()
	if not shell:
		return
	allowed = f"frame-ancestors 'self' {shell}"
	had = response.headers.get("Content-Security-Policy")
	if not had:
		response.headers["Content-Security-Policy"] = allowed
	elif "frame-ancestors" not in had:
		response.headers["Content-Security-Policy"] = f"{had.rstrip('; ')}; {allowed}"
	# Only responses to Caffyne's frame have their cookies rewritten.
	manager = getattr(frappe.local, "cookie_manager", None)
	if manager is not None and request is not None and _counts_as_secure(request) and in_the_frame(request) and not getattr(response, "_caffyne_kept_apart", False):
		_kept_apart(response, request)
		if (getattr(request, "cookies", None) or {}).get(FRAME) != "1":
			response.set_cookie(FRAME, "1", httponly=True, path="/")


# A cookie only the frame holds, telling its requests from the site opened by itself.
FRAME = "caffyne_frame"


def in_the_frame(request):
	"""Whether a request comes from the site as shown inside Caffyne."""
	headers = getattr(request, "headers", None) or {}
	if str(headers.get("Sec-Fetch-Dest", "") or "").lower() == "iframe":
		return True
	cookies = getattr(request, "cookies", None) or {}
	return cookies.get(FRAME) == "1"


def _kept_apart(response, request):
	"""Makes every cookie this response sets work inside Caffyne's frame."""
	send = response.set_cookie
	cookies = getattr(request, "cookies", None)
	twice = {k for k in cookies.keys() if len(cookies.getlist(k)) > 1} if hasattr(cookies, "getlist") else set()
	cleared = set()

	def set_cookie(key, value="", *args, **given):
		where = (given.get("path") or "/", given.get("domain"))
		if key in twice and (key, where) not in cleared:
			cleared.add((key, where))
			send(key, "", expires=0, max_age=0, path=where[0], domain=where[1], secure=True, samesite="None")
		send(key, value, *args, **{**given, "secure": True, "samesite": "None", "partitioned": True})

	response.set_cookie = set_cookie
	response._caffyne_kept_apart = True


LOADER = "/assets/caffyne_connect/js/loader.js"
LOADER_TAG = f'<script type="text/javascript" src="{assets.versioned("js/loader.js")}"></script>'


def on_every_page(response=None, request=None):
	"""Adds the loader to framed pages the desk and website hooks do not reach."""
	try:
		_put_loader_on(response, request)
	except Exception:
		frappe.logger("caffyne_connect").warning("The loader could not be put on a page", exc_info=True)


def _put_loader_on(response, request):
	if response is None or request is None:
		return
	headers = getattr(request, "headers", None) or {}
	if str(headers.get("Sec-Fetch-Dest", "") or "").lower() != "iframe":
		return
	if getattr(request, "method", "GET") != "GET":
		return
	if not (200 <= int(getattr(response, "status_code", 0) or 0) < 300):
		return
	if getattr(response, "direct_passthrough", False) or getattr(response, "is_streamed", False):
		return
	if getattr(response, "mimetype", "") != "text/html" or response.headers.get("Content-Encoding"):
		return
	if not settings.shell():
		return
	body = response.get_data()
	if LOADER.encode() in body:
		return
	low = body.lower()
	if b"<head" not in low:
		return
	end = low.find(b"</head>")
	if end < 0:
		return
	response.set_data(body[:end] + LOADER_TAG.encode() + body[end:])
	response.vary.add("Sec-Fetch-Dest")


class NotOnTheSite(frappe.DoesNotExistError):
	"""A missing DocType or document, answered as not found with the site's message."""


class NotThePlatform(frappe.PermissionError):
	"""A call that did not present this site's key: refused before anything runs."""

	refused_for = "key"


class CannotSignIn(frappe.PermissionError):
	"""A call for a user who cannot sign in here: refused before anything runs as them."""

	refused_for = "person"


NOT_THE_SITES_OWN = frozenset(("frappe", "erpnext", "hrms", __name__.split(".")[0]))


OURS = __name__.split(".")[0]
SCRIPT_FILE = "<serverscript>: "


def broke_in(err):
	"""For a "fault", the code it went wrong in that is not the framework's, or None: this app's own where it was raised
	in this app ({ours, file, line, function}), else the innermost place in an app of the site's own ({app, title, file,
	line, function}) or in one of its Server Scripts ({script, line})."""
	import os
	import sys
	import traceback

	if refusal_cause(err) != "fault":
		return None
	try:
		apps = set(frappe.get_installed_apps()) - NOT_THE_SITES_OWN
	except Exception:  # noqa: BLE001 - installed apps unreadable: report no location
		return None
	frames = list(traceback.walk_tb(err.__traceback__))
	at = lambda frame: getattr(frame.f_code, "co_qualname", frame.f_code.co_name)  # noqa: E731
	if frames and _ours(frames[-1][0]):
		frame, line = frames[-1]
		folder = os.path.dirname(os.path.dirname(sys.modules[OURS].__file__))
		return {"ours": True, "file": os.path.relpath(frame.f_code.co_filename, folder), "line": line, "function": at(frame)}
	found = None
	for frame, line in frames:
		app = str(frame.f_globals.get("__name__") or "").split(".")[0]
		if app in apps or frame.f_code.co_filename.startswith(SCRIPT_FILE):
			found = (app, frame, line)
	if found is None:
		return None
	app, frame, line = found
	if frame.f_code.co_filename.startswith(SCRIPT_FILE):
		script = _script_named(frame.f_code.co_filename[len(SCRIPT_FILE):])
		return {"script": script, "line": line} if script else None
	package = getattr(sys.modules.get(app), "__file__", None)
	folder = os.path.dirname(os.path.dirname(package)) if package else ""
	path = frame.f_code.co_filename
	return {"app": app, **_titled_app(app), "file": os.path.relpath(path, folder) if folder else os.path.basename(path), "line": line, "function": at(frame)}


def _ours(frame):
	"""A frame of this app's own code (its tests are not)."""
	module = str(frame.f_globals.get("__name__") or "")
	return module.split(".")[0] == OURS and ".tests" not in module


def _titled_app(app):
	"""{title} of an installed app, as its hooks name it; {} where they give none."""
	try:
		title = (frappe.get_hooks("app_title", app_name=app) or [""])[0]
	except Exception:  # noqa: BLE001 - no hooks to read: the app goes by no title
		title = ""
	return {"title": str(title)} if title else {}


def _script_named(scrubbed):
	"""The Server Script whose name the site runs it under (scrubbed), or ""."""
	try:
		return next((n for n in frappe.get_all("Server Script", pluck="name") if frappe.scrub(n) == scrubbed), "")
	except Exception:  # noqa: BLE001 - scripts unreadable: no name to give
		return ""


def noted_where(err):
	"""Puts where a fault in the site's own app was raised on the call's answer (`where`), apart from its words."""
	where = broke_in(err)
	if where and isinstance(getattr(frappe.local, "response", None), dict):
		frappe.response["where"] = where
	return where


def _refused_by_permission(err):
	"""Whether a PermissionError ended this call."""
	seen, e = set(), err
	while e is not None and id(e) not in seen:
		if isinstance(e, frappe.PermissionError):
			return True
		seen.add(id(e))
		e = e.__cause__ or e.__context__
	return False


def refusal_cause(err):
	"""Why a Caffyne call failed, as one of the causes openapi.json names."""
	from caffyne_connect.act import BeyondTheBound

	if getattr(frappe.local, "flags", None) and frappe.local.flags.get("caffyne_out_of_scope") and isinstance(err, frappe.PermissionError):
		# Met by the caller: kept as a refusal when the call ends (platform_call).
		frappe.local.flags.caffyne_scope_met = frappe.local.flags.caffyne_out_of_scope
		return "scope"
	if getattr(frappe.local, "flags", None) and frappe.local.flags.get("caffyne_access_refused") and isinstance(err, frappe.PermissionError):
		return "access"
	seen, e = set(), err
	while e is not None and id(e) not in seen:
		if getattr(type(e), "refused_for", None):
			return type(e).refused_for
		if isinstance(e, BeyondTheBound):
			return "bound"
		seen.add(id(e))
		e = e.__cause__ or e.__context__
	if isinstance(err, frappe.DoesNotExistError):
		return "missing"
	if isinstance(err, frappe.PermissionError):
		return "permission"
	return "site" if int(getattr(err, "http_status_code", 500) or 500) < 500 else "fault"


def _not_found_words(err):
	words = str(err or "").strip()
	if not words:
		for raw in reversed(getattr(frappe.local, "message_log", None) or []):
			msg = raw.get("message") if isinstance(raw, dict) else raw
			if msg:
				words = str(msg)
				break
	if not words and getattr(err, "doctype", None):
		words = frappe._("{0} not found").format(frappe._(err.doctype))
	return (words or frappe._("Not found"),)


def putting_back():
	"""Keeps the user and this app's request flags; returns a function that puts them back."""
	user = frappe.session.user
	flags = {k: v for k, v in frappe.local.flags.items() if str(k).startswith("caffyne")}
	perms = getattr(frappe.local, "user_perms", None)
	back = []

	def put_back():
		if back:
			return
		back.append(True)
		for k in [k for k in list(frappe.local.flags) if str(k).startswith("caffyne") and k not in flags]:
			frappe.local.flags.pop(k, None)
		frappe.local.flags.update(flags)
		if frappe.session.user != user:
			frappe.set_user(user)
		# The permissions built for the user put back, not for the person the call acted as.
		frappe.local.user_perms = perms

	return put_back


def at_the_end(put_back):
	"""Puts the call's state back at the end of a successful call."""
	request = getattr(frappe.local, "request", None)
	if getattr(request, "after_response", None) is not None and getattr(frappe.local, "db", None) is not None:
		from caffyne_connect.transaction import at_its_end

		at_its_end(put_back, put_back)
		request.after_response.add(put_back)
	else:
		put_back()


def platform_call(fn):
	"""Decorator for methods Caffyne's server calls: puts the user back when it ends, holds writes to `upto` (-1
	nothing, 0 drafts, 1 submitted), reports `moves`, and answers a missing record as not found."""
	import functools
	import inspect

	@functools.wraps(fn)
	def call(*args, upto=None, **kwargs):
		from caffyne_connect.act import _said_moves, clamped, moves, noting, said_when_ended, with_moves

		put_back = putting_back()
		try:
			frappe.local.flags.caffyne_method = f"{fn.__module__}.{fn.__name__}".removeprefix("caffyne_connect.").removeprefix("api.")
			if upto not in (None, ""):
				frappe.local.flags.caffyne_upto = clamped(upto)
			# The document the call names is never deleted under a limit.
			try:
				named = own.bind_partial(*args, **kwargs).arguments
			except TypeError:
				named = {}
			if named.get("doctype") and named.get("name"):
				frappe.local.flags.caffyne_asked = [*(frappe.local.flags.caffyne_asked or []), (str(named["doctype"]), str(named["name"]))]
			with noting() as noted:
				try:
					out = fn(*args, **kwargs)
				except BaseException as err:
					frappe.response.update(_said_moves(said_when_ended(noted, err)))
					raise
			moved = moves(noted)
			out = with_moves(out, moved)
			from caffyne_connect import calls

			calls.done(noted)
			# Errors the site's own code recovered from are cleared.
			frappe.response.pop("beyond", None)
			frappe.response.pop("cause", None)
			frappe.response.pop("where", None)
			# Only a refusal the caller was given: Frappe's own checks ask permissions that are no one's refusal.
			out_of_scope = frappe.local.flags.get("caffyne_scope_met")
			if out_of_scope:
				from caffyne_connect import calls

				frappe.response["scope"] = out_of_scope
				calls.refused_later(f"outside its scope: {out_of_scope}", frappe.session.user, "routine", frappe.local.flags.get("caffyne_routine") or "")
		except frappe.DoesNotExistError as err:
			put_back()
			frappe.response["cause"] = refusal_cause(err)
			raise NotOnTheSite(*_not_found_words(err)) from err
		except BaseException as err:
			out_of_scope = frappe.local.flags.get("caffyne_out_of_scope") if _refused_by_permission(err) else None
			acting, routine = frappe.session.user, frappe.local.flags.get("caffyne_routine") or ""
			put_back()
			frappe.response["cause"] = "scope" if out_of_scope else refusal_cause(err)
			if out_of_scope:
				frappe.response["scope"] = out_of_scope
				from caffyne_connect import calls

				calls.refused_later(f"outside its scope: {out_of_scope}", acting, "routine", routine)
			noted_where(err)
			raise
		at_the_end(put_back)
		return out

	own = inspect.signature(fn)
	given = [p for p in own.parameters.values() if p.kind is not inspect.Parameter.VAR_KEYWORD]
	rest = [p for p in own.parameters.values() if p.kind is inspect.Parameter.VAR_KEYWORD]
	call.__signature__ = own.replace(parameters=given + [inspect.Parameter("upto", inspect.Parameter.KEYWORD_ONLY, default=None)] + rest)
	return frappe.whitelist(allow_guest=True, methods=["POST"])(call)


def from_platform(noted=True):
	"""Checks a call from Caffyne's server by its site key; returns the key's generation."""
	from caffyne_connect import calls

	given = frappe.get_request_header("X-Caffyne-Site-Key") or ""
	generation = settings.matched("call", given)
	if generation is None:
		calls.refused("not connected" if not settings.site_key() else "no key" if not given else "wrong key")
		refuse(NotThePlatform)
	frappe.local.flags.caffyne_generation = generation
	settings.heard()
	settings.told_latest(frappe.get_request_header("X-Caffyne-Connector-Latest"))
	# Caffyne is nobody here: the request goes on as Guest until a grant makes it someone.
	frappe.set_user("Guest")
	if noted:
		calls.allowed("Guest", generation=generation)
	return generation


# ---- one check ------------------------------------------------------------------


def door(user="", reading=False, run="", own=False):
	"""The one check every connector call makes: a person's own session, or the site key with a grant. Returns the user
	the call acts as."""
	if frappe.get_request_header("X-Caffyne-Site-Key"):
		from caffyne_connect.routine import _as

		_as(user, run=run, reading=reading, own=own)
		return frappe.session.user
	person = frappe.session.user
	if not works_here(person):
		refuse(NotAllowed, right="desk")
	if user and str(user).strip().lower() != person.lower():
		refuse(RoutineBound, what="own_person")
	frappe.flags.caffyne_run = str(run or "")[:200]
	frappe.local.flags.caffyne_door = {"asked": person.lower(), "user": person, "reading": False, "own": True}
	return person


def from_server():
	return bool(frappe.get_request_header("X-Caffyne-Site-Key"))


def idempotency_key():
	"""The request's Idempotency-Key header."""
	return str(frappe.get_request_header("Idempotency-Key") or "").strip()[:140]


def problem(err):
	"""The error that ended a call, as problem details."""
	from http import HTTPStatus

	from frappe.utils import strip_html

	status = int(getattr(err, "http_status_code", 500) or 500)
	try:
		title = HTTPStatus(status).phrase
	except ValueError:
		title = "Error"
	detail = str(err or "").strip() or next((str(m.get("message") if isinstance(m, dict) else m) for m in reversed(getattr(frappe.local, "message_log", None) or []) if m), "")
	return {"type": f"urn:caffyne-connect:problem:{refusal_cause(err)}", "title": title, "status": status, "detail": strip_html(detail)[:1000]}


def opened(fn):
	"""Decorator for the connector's calls: one check by door(), with problem details on error."""
	import functools

	@functools.wraps(fn)
	def answered(*args, **kwargs):
		try:
			return fn(*args, **kwargs)
		except BaseException as err:
			if isinstance(err, Exception):
				frappe.response["problem"] = problem(err)
			raise

	return platform_call(answered)


def status():
	"""Basic site information for Caffyne: versions, apps, company, country, time zone, identity and host."""
	from_platform()
	import caffyne_connect

	runs, titles = {}, {}
	for app in frappe.get_installed_apps():
		try:
			runs[app] = str(frappe.get_attr(f"{app}.__version__"))
		except Exception:
			runs[app] = ""
		titles[app] = (frappe.get_hooks("app_title", app_name=app) or [app])[0]
	# The default company, else the first created.
	company = frappe.defaults.get_global_default("company") or (next(iter(frappe.get_all("Company", pluck="name", order_by="creation", limit=1)), "") if frappe.db.exists("DocType", "Company") else "")
	zone = frappe.db.get_single_value("System Settings", "time_zone") or ""
	from caffyne_connect.release import host

	from caffyne_connect import tokens

	from caffyne_connect import kernel

	return {"connector": caffyne_connect.__version__, "kernel": kernel.VERSION, "runs": runs, "titles": titles, "company": company or "", "country": _country(company), "time_zone": zone, "identity": identity(), "host": host(), "oauth": tokens.described()}


def _country(company):
	"""The company's two-letter country code; "" when not set."""
	if not company:
		return ""
	if not frappe.db.exists("DocType", "Company"):
		return ""
	country = frappe.db.get_value("Company", company, "country")
	code = frappe.db.get_value("Country", country, "code") if country else ""
	return str(code or "").upper() if len(str(code or "")) == 2 else ""


def identity():
	"""What this site is known by at any address."""
	import hashlib

	from frappe.utils.password import get_encryption_key

	return hashlib.sha256(("caffyne-site:" + get_encryption_key()).encode()).hexdigest()[:32]


def person(email: str):
	"""Whether the email belongs to a desk user, and whether they are enabled. Read-only."""
	from_platform()
	email = (email or "").strip().lower()
	found = frappe.db.get_value("User", {"name": email, "user_type": "System User"}, ["name", "enabled"], as_dict=True) if email and email not in {u.lower() for u in frappe.STANDARD_USERS} else None
	return {"user": found.name if found else "", "enabled": bool(found and found.enabled)}


def people():
	"""The site's desk users with their roles. Read-only."""
	from_platform()
	everyone = set(frappe.permissions.AUTOMATIC_ROLES)
	users = frappe.get_all(
		"User",
		filters={"user_type": "System User", "name": ["not in", list(frappe.STANDARD_USERS)]},
		fields=["name", "full_name", "enabled"],
		order_by="full_name asc",
		limit_page_length=0,
	)
	held = {}
	if users:
		for row in frappe.get_all("Has Role", filters={"parenttype": "User", "parent": ["in", [u.name for u in users]]}, fields=["parent", "role"], limit_page_length=0):
			if row.role not in everyone:
				held.setdefault(row.parent, []).append(row.role)
	return {
		"people": [
			{"user": u.name.lower(), "name": u.full_name or u.name, "enabled": bool(u.enabled), "roles": sorted(held.get(u.name, []))}
			for u in users
		]
	}


def _counted(doctype, filters, user):
	"""The number of matching documents as the user's list view counts them, or all with no user."""
	if not user:
		return frappe.db.count(doctype, filters)
	import json

	from frappe.desk.reportview import get_count

	had = frappe.local.form_dict
	frappe.local.form_dict = frappe._dict(doctype=doctype, filters=json.dumps(filters))
	try:
		return int(get_count() or 0)
	finally:
		frappe.local.form_dict = had


def pulse(user=""):
	"""A summary of the site's activity per DocType; with `user`, counted as their lists count, plus can_make and
	can_submit."""
	from_platform()
	if user:
		from caffyne_connect.routine import _as

		_as(user, reading=True)
	apps = [a for a in frappe.get_installed_apps() if a not in ("frappe", "caffyne_connect")]
	modules = frappe.get_all("Module Def", filters={"app_name": ["in", apps]}, pluck="name") if apps else []
	kinds = frappe.get_all(
		"DocType",
		filters={"module": ["in", modules], "istable": 0, "issingle": 0, "is_virtual": 0},
		fields=["name", "is_submittable"],
		limit_page_length=0,
	) if modules else []
	rough = dict(frappe.db.sql("select table_name, table_rows from information_schema.tables where table_schema = database()"))
	made, unread = [], []
	for kind in sorted(kinds, key=lambda k: -(rough.get("tab" + k.name) or 0))[:160]:
		if not rough.get("tab" + kind.name):
			continue
		if user and not frappe.has_permission(kind.name, "read"):
			continue
		try:
			theirs = {"owner": ["not in", list(frappe.STANDARD_USERS)]}
			count = _counted(kind.name, theirs, user)
			if not count:
				continue
			latest = (frappe.get_list if user else frappe.get_all)(kind.name, filters=theirs, fields=["modified"], order_by="modified desc", limit=1)
			row = {"kind": kind.name, "count": count, "latest": str(latest[0].modified if latest else "")[:10]}
			if kind.is_submittable:
				row["drafts"] = _counted(kind.name, {**theirs, "docstatus": 0}, user)
			made.append(row)
		except Exception:
			unread.append(kind.name)
	if unread:
		frappe.log_error(title="Caffyne: some kinds of record could not be counted", message=", ".join(unread[:60]))
		if not made:
			refuse(Unsettled, what="made_unread")
	if user:
		me = frappe.get_user()
		me.get_can_read()
		ours = {k.name for k in kinds}
		submittable = {k.name for k in kinds if k.is_submittable}
		can_make = sorted(k for k in set(me.can_create) if k in ours)
		can_submit = sorted(k for k in set(me.can_submit) if k in submittable)
		return {"made": made, "can_make": can_make, "can_submit": can_submit, "people": _people(user), "today": frappe.utils.today(), "as": frappe.session.user}
	return {"made": made, "people": _people(user), "today": frappe.utils.today()}


def _people(user):
	"""How many people work in the site's desk, as `user` may see them."""
	if user and not frappe.has_permission("User", "read"):
		return None
	return _counted("User", {"enabled": 1, "user_type": "System User", "name": ["not in", list(frappe.STANDARD_USERS)]}, user)
