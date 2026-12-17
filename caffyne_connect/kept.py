"""Writes done once, however often they are asked, by their key."""

import hashlib
import json
import time

import frappe

from caffyne_connect import ends
from caffyne_connect.refusing import Busy, Misshapen, RoutineBound, Unsaid, Unsettled, refuse

KEPT = "__caffyne_kept"
# How long a retry waits for the first request with the same key.
WAIT = 15


def ensure():
	"""Creates the table: on migrate, and before the first write that needs it."""
	frappe.db.commit()
	_table()


def _table():
	pg = frappe.db.db_type == "postgres"
	frappe.db.sql(
		f"""create table if not exists `{KEPT}` (
			`user` varchar(140) not null,
			`key` varchar(200) not null,
			result {"text" if pg else "longtext"} null,
			created {"timestamp(6)" if pg else "datetime(6)"} not null,
			primary key (`user`, `key`)
		)"""
	)


def _ready():
	"""Makes the table before any write."""
	if KEPT not in frappe.db.get_tables(cached=False):
		ensure()


def _name(user, key):
	return hashlib.sha1(f"{user}\n{key}".encode()).hexdigest()


def _lock(user, key, wait=WAIT):
	"""Takes the user's key lock on this connection; returns its release, or None when another held it throughout."""
	h = _name(user, key)
	if frappe.db.db_type == "postgres":
		n = int(h[:15], 16)
		until = time.monotonic() + wait
		while not frappe.db.sql("select pg_try_advisory_lock(%s)", (n,))[0][0]:
			if time.monotonic() >= until:
				return None
			time.sleep(0.2)
		return lambda: frappe.db.sql("select pg_advisory_unlock(%s)", (n,))
	name = f"caffyne-kept-{h[:40]}"
	if frappe.db.sql("select get_lock(%s, %s)", (name, wait))[0][0] != 1:
		return None
	return lambda: frappe.db.sql("select release_lock(%s)", (name,))


def _held_by_another(user, key):
	"""Whether another request holds this key's lock now."""
	h = _name(user, key)
	if frappe.db.db_type == "postgres":
		n = int(h[:15], 16)
		if frappe.db.sql("select pg_try_advisory_lock(%s)", (n,))[0][0]:
			frappe.db.sql("select pg_advisory_unlock(%s)", (n,))
			return False
		return True
	by, me = frappe.db.sql("select is_used_lock(%s), connection_id()", (f"caffyne-kept-{h[:40]}",))[0]
	return by is not None and by != me


def _let_go_after(release):
	"""Releases the lock once the request has responded."""
	gone = []

	def let_go():
		if gone:
			return
		gone.append(True)
		try:
			release()
		except Exception:  # noqa: BLE001
			pass

	request = getattr(frappe.local, "request", None)
	if getattr(request, "after_response", None) is not None:
		request.after_response.add(let_go)
	else:
		from caffyne_connect.transaction import at_its_end

		at_its_end(let_go, let_go)
	return let_go


def _row(user, key):
	"""The stored row as committed."""
	got = frappe.db.sql(f"select result, created from `{KEPT}` where `user` = %s and `key` = %s for update", (user, key), as_dict=True)
	return got[0] if got else None


def _still(as_left):
	"""The documents as the first write left them, each only if unchanged since."""
	from frappe.utils import get_datetime

	from caffyne_connect.act import left

	if not isinstance(as_left, dict):
		return {}
	now = left([], [(k, n) for k, names in as_left.items() if isinstance(names, dict) for n in names])
	out = {}
	for kind, names in now.items():
		for name, modified in names.items():
			try:
				same = get_datetime(modified) == get_datetime((as_left.get(kind) or {}).get(name))
			except Exception:  # noqa: BLE001 - an unreadable timestamp counts as changed
				same = False
			if same:
				out.setdefault(kind, {})[name] = modified
	return out


def _first(row):
	if row.get("result") is None:
		refuse(Unsettled, what="partly")
	out = json.loads(row["result"])
	if not isinstance(out, dict):
		return out
	if out.get("partly") is True:
		refuse(Unsettled, what="partly")
	out["again"] = True
	if "as_left" in out:
		out["as_left"] = _still(out["as_left"])
	return out


# Never shortened.
LONGEST = 64
KEEP_DAYS = 75
_NAMES = frozenset(("type", "doctype", "name", "what", "did", "status", "already", "communication", "assigned", "commented", "more_saved", "preview", "job", "state", "rq"))
_AS_IS = frozenset(("as_left", "sent"))
_SHOWN = frozenset(("total", "currency", "lines", "for", "screen_only", "warnings"))
_SHOWN_TEXT, _SHOWN_MANY = 500, 10


def _key(key):
	key = str(key or "").strip()
	if len(key) > LONGEST:
		refuse(Misshapen, what="key", most=LONGEST)
	return key


def _kept_form(out):
	"""The response as stored."""
	if isinstance(out, list):
		return [k for k in (_kept_form(x) for x in out) if k not in (None, {}, [])]
	if not isinstance(out, dict):
		return None
	kept = {}
	for k, v in out.items():
		if k in _AS_IS:
			kept[k] = v
		elif k in _NAMES and (isinstance(v, (str, int, float, bool)) or v is None or isinstance(v, list) and all(isinstance(x, str) for x in v)):
			kept[k] = v
		elif k in _SHOWN and (isinstance(v, (int, float, bool)) or v is None):
			kept[k] = v
		elif k in _SHOWN and isinstance(v, str):
			kept[k] = v[:_SHOWN_TEXT]
		elif k in _SHOWN and isinstance(v, list) and all(isinstance(x, str) for x in v):
			kept[k] = [x[:_SHOWN_TEXT] for x in v[:_SHOWN_MANY]]
		elif isinstance(v, (dict, list)):
			got = _kept_form(v)
			if got not in (None, {}, []):
				kept[k] = got
	return kept


def prune():
	"""Deletes keys older than KEEP_DAYS."""
	if KEPT not in frappe.db.get_tables(cached=False):
		return
	frappe.db.sql(f"delete from `{KEPT}` where created < %s", (frappe.utils.add_days(frappe.utils.now_datetime(), -KEEP_DAYS),))
	frappe.db.commit()


def _reported(go):
	"""Runs go() and adds `sent`: what the site sent or queued meanwhile."""
	from caffyne_connect.transaction import observed

	with observed() as sent:
		out = go()
	return {**out, "sent": sent} if isinstance(out, dict) else out


def once(key, go):
	"""Runs go() once for this user and key; on a retry, returns the first response. Without a key, runs go() as is."""
	from caffyne_connect.act import noting
	from caffyne_connect.transaction import _held

	if _held() is not None:
		return go()
	key = _key(key)
	if not key:
		return _reported(go)
	user = frappe.session.user
	_ready()
	release = _lock(user, key)
	if release is None:
		refuse(Busy)
	happened = {}
	settle = _settles(user, key, happened)
	_let_go_after(release)
	row = _row(user, key)
	if row is not None and _again(row):
		return _first(row)
	if row is not None:
		# A previous attempt saved nothing: its row is removed and the write runs now.
		frappe.db.sql(f"delete from `{KEPT}` where `user` = %s and `key` = %s", (user, key))
	try:
		frappe.db.sql(f"insert into `{KEPT}` (`user`, `key`, result, created) values (%s, %s, null, %s)", (user, key, frappe.utils.now_datetime()))
	except Exception as err:
		if not frappe.db.is_primary_key_violation(err):
			raise
		return _first(_row(user, key))
	if settle:
		happened["going"] = True
	frappe.local.flags.caffyne_kept_now = (user, key)
	with noting() as saved:
		try:
			out = _reported(go)
		except Exception as err:
			frappe.local.flags.caffyne_kept_now = None
			if settle:
				from caffyne_connect.routine import refused

				happened.update(error=refused(err), where=frappe.response.get("where"), saved=saved, marks=_marks(saved))
			raise
	frappe.local.flags.caffyne_kept_now = None
	kept = _kept_form(out)
	if settle:
		happened.update(answer=kept, saved=saved, marks=_marks(saved))
	frappe.db.sql(f"update `{KEPT}` set result = %s where `user` = %s and `key` = %s", (json.dumps(kept, default=str), user, key))
	return out


def partly(done):
	"""A batch the site commits part of before its end (its own commit, act.records): its kept row says so before the
	commit, with what is done, so a retry never runs again what was kept."""
	now = frappe.local.flags.get("caffyne_kept_now")
	if not now:
		return
	user, key = now
	frappe.db.sql(f"update `{KEPT}` set result = %s where `user` = %s and `key` = %s", (json.dumps({"partly": True, "done": done}, default=str), user, key))


def _again(row):
	"""Whether a stored row is returned rather than the write performed."""
	try:
		was = json.loads(row["result"]) if row.get("result") is not None else None
	except Exception:  # noqa: BLE001 - an unreadable response still means the write was done
		return True
	return not (isinstance(was, dict) and was.get("failed") is True)


def _marks(saved):
	"""Each document the write saved, with its `modified`: {(doctype, name): modified}."""
	by = {}
	for _, kind, name in saved or ():
		by.setdefault(kind, [])
		if str(name) not in by[kind]:
			by[kind].append(str(name))
	out = {}
	for kind, names in list(by.items())[:20]:
		try:
			if frappe.get_meta(kind).issingle:
				continue
			rows = frappe.db.sql(f"select name, modified from `tab{kind}` where name in %s", (tuple(names[:100]),))
		except Exception:  # noqa: BLE001 - a DocType that cannot be read back is not reported as persisted
			continue
		for name, modified in rows:
			out[(kind, str(name))] = str(modified)
	return out


def _stays(happened):
	"""The parts of the write still present as it left them."""
	from caffyne_connect.act import said_saved

	marks = happened.get("marks") or {}
	now = _marks([("", k, n) for k, n in marks])
	return [s for s in said_saved(happened.get("saved") or []) if (s["doctype"], s["name"]) in marks and now.get((s["doctype"], s["name"])) == marks[(s["doctype"], s["name"])]]


def _settles(user, key, happened):
	"""Registers a callback that records the outcome once the request has ended; None outside a request."""
	request = getattr(frappe.local, "request", None)
	if getattr(request, "after_response", None) is None:
		return None

	def settle():
		if not happened.get("going"):
			return
		try:
			_settle(user, key, happened)
		except Exception:  # noqa: BLE001 - the row stays as the request left it
			ends.undo()
			frappe.logger("caffyne_connect").error("A kept write's outcome could not be written", exc_info=True)

	request.after_response.add(settle)
	return settle


def _settle(user, key, happened):
	"""Records the outcome once the request has ended: ran, partly or failed."""
	from frappe.app import UNSAFE_HTTP_METHODS

	ends.undo()
	row = _row(user, key)
	if row is not None and row.get("result") is not None:
		ends.undo()
		return
	stays = _stays(happened)
	answer = happened.get("answer")
	request = frappe.local.request
	if isinstance(answer, dict) and request.method not in UNSAFE_HTTP_METHODS and not frappe.local.flags.commit:
		said = dict(answer)
		if "saved" in said:
			said["saved"] = stays[:30]
		if isinstance(said.get("as_left"), dict):
			said["as_left"] = _still(said["as_left"])
		gone = [s for s in _said(happened) if s not in stays]
		if gone:
			said["undone"] = gone[:30]
	elif stays or row is not None:
		said = {"partly": True, "what": stays[:30]}
	else:
		said = {"failed": True, **{k: happened[k] for k in ("error", "where") if happened.get(k)}}
	text = json.dumps(said, default=str)
	if row is None:
		frappe.db.sql(f"insert into `{KEPT}` (`user`, `key`, result, created) values (%s, %s, %s, %s)", (user, key, text, frappe.utils.now_datetime()))
	else:
		frappe.db.sql(f"update `{KEPT}` set result = %s where `user` = %s and `key` = %s", (text, user, key))
	frappe.db.commit()


def _said(happened):
	from caffyne_connect.act import said_saved

	return said_saved(happened.get("saved") or [])


# ---- a page's own request, sent after the user approves it ----

PASS = "X-Caffyne-Pass"
# Sent with every changing request Caffyne's workspace code sends or lets the page send.
ACTING = "X-Caffyne-Acting"
_NOT_ARGS = frozenset(("cmd", "_"))


def _sealed(user, method, http, args, word):
	import hmac

	from frappe.utils.password import get_encryption_key

	from caffyne_connect.act import _in_its_place

	given = sorted((str(k), json.dumps(v, sort_keys=True, separators=(",", ":"), default=str)) for k, v in (args or {}).items() if str(k) not in _NOT_ARGS)
	text = json.dumps([user, _in_its_place(str(method or "")), str(http or "POST").upper(), given, word], separators=(",", ":"), default=str)
	return hmac.new(f"caffyne-pass\n{get_encryption_key()}".encode(), text.encode(), hashlib.sha256).hexdigest()[:47]


def pass_for(method, http, args):
	"""A pass for one request by this user."""
	import secrets

	word = secrets.token_hex(8)
	return f"{word}.{_sealed(frappe.session.user, method, http, args, word)}"


def _asked(path):
	import re
	from urllib.parse import unquote

	m = re.match(r"^/api/(?:(v\d+)/)?method/(.+)$", path or "")
	if not m:
		return ""
	version, rest = m.group(1), unquote(m.group(2))
	if version == "v2" and "/" in rest:
		from frappe.modules.utils import load_doctype_module

		kind, method = rest.split("/", 1)
		return f"{load_doctype_module(kind).__name__}.{method}"
	return rest.split("/")[0]


def _addressed(path):
	path = str(path or "")
	return f"path:{path}" if path.startswith("/api/") and ".." not in path else ""


def acting_said():
	headers = getattr(getattr(frappe.local, "request", None), "headers", None)
	return bool(headers is not None and headers.get(ACTING))


def released():
	"""Before a request runs: a request with a pass proceeds only if it is the one the pass was issued for, once."""
	request = getattr(frappe.local, "request", None)
	headers = getattr(request, "headers", None)
	given = headers.get(PASS) if headers is not None else None
	if not given:
		return
	given = str(given).strip()
	word, _, seal = given.partition(".")
	method = str((frappe.local.form_dict or {}).get("cmd") or "") or _asked(request.path) or _addressed(request.path)
	import hmac

	if not (method and word and seal and len(given) <= LONGEST and hmac.compare_digest(seal, _sealed(frappe.session.user, method, request.method, frappe.local.form_dict, word))):
		refuse(RoutineBound, what="other_request")
	_answered()
	frappe.local.flags.caffyne_pass = given


def _answered():
	"""Makes the site run a request with a pass only once."""
	import frappe.api
	import frappe.handler

	frappe.api.handle = _once_with_pass(frappe.api.handle, built=True)
	frappe.handler.handle = _once_with_pass(frappe.handler.handle, built=False)


def _once_with_pass(real, built):
	import functools

	if getattr(real, "_caffyne", False):
		return real

	# Keeps the original signature.
	@functools.wraps(real)
	def handle(*args, **kwargs):
		key = frappe.local.flags.get("caffyne_pass")
		if not key:
			return real(*args, **kwargs)
		frappe.local.flags.pop("caffyne_pass", None)
		from caffyne_connect.act import left, noting, said_saved

		answer = []

		def go():
			with noting() as saved:
				answer.append(real(*args, **kwargs))
			said = said_saved(saved)
			return {"saved": said[:30], **({"more_saved": len(said) - 30} if len(said) > 30 else {}), "as_left": left(saved)}

		out = once(key, go)
		if answer:
			return answer[0]
		frappe.response.update({"caffyne_again": True, **(out if isinstance(out, dict) else {})})
		if built:
			from frappe.utils.response import build_response

			return build_response("json")
		return None

	handle._caffyne = True
	return handle


def done(key):
	"""Whether this user's write with this key was performed, and what it did: {done, result?, at?}."""
	key = _key(key)
	if not key:
		refuse(Unsaid, needs="key")
	if KEPT not in frappe.db.get_tables():
		return {"done": False}
	user = frappe.session.user
	if _held_by_another(user, key):
		return {"done": False, "doing": True}
	row = _row(user, key)
	if row is None:
		return {"done": False}
	if row.get("result") is None:
		return {"done": False, "partly": True}
	was = json.loads(row["result"])
	if isinstance(was, dict) and was.get("partly") is True:
		return {"done": False, "partly": True, "what": was.get("what") or []}
	if isinstance(was, dict) and was.get("failed") is True:
		return {"done": False, "failed": True, **{k: was[k] for k in ("error", "where") if was.get(k)}}
	return {"done": True, "result": _first(row), "at": str(row.get("created"))}
