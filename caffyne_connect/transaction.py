"""The database transaction a Caffyne call runs in, and what watches it. A read runs in a read-only transaction; a write
runs once, all or none, with what it sends recorded. A routine's Try runs a step and rolls it all back; nothing it does
leaves the site."""

import json
import re
import sys
import threading
import time
import uuid
from collections import defaultdict
from contextlib import contextmanager
from urllib.parse import urlparse

import frappe

from caffyne_connect.refusing import AtOnce, MadeFrom, Unsettled, refuse

REFUSED = "Not sent: a Try sends nothing out of the site."


def _held():
	"""What this request's Try held back, or None when no Try is running."""
	try:
		return frappe.local.flags.get("caffyne_try")
	except (AttributeError, RuntimeError):
		return None


def _seen():
	"""What this request's write sent or queued, or None when none is observed."""
	try:
		return frappe.local.flags.get("caffyne_seen")
	except (AttributeError, RuntimeError):
		return None


def _note(entry, refuse):
	"""Records something about to leave the site: held in a Try, noted during an observed write. Returns whether to
	refuse it."""
	held = _held()
	if held is not None:
		held.append({**entry, **({"refused": True} if refuse else {})})
		return refuse
	seen = _seen()
	if seen is not None:
		seen.append(entry)
	return False


class _Job:
	def __init__(self):
		self.id = uuid.uuid4().hex

	def get_status(self, *args, **kwargs):
		return "queued"


class _Queue:
	"""The job queue during a Try: an enqueued job is recorded and discarded."""

	count = 0

	def __init__(self, name="default"):
		self.name = name

	def enqueue_call(self, *args, **kwargs):
		from caffyne_connect.act import job_moves

		given = kwargs.get("kwargs") if isinstance(kwargs.get("kwargs"), dict) else {}
		method = given.get("method")
		named = method if isinstance(method, str) else ".".join(x for x in (getattr(method, "__module__", ""), getattr(method, "__qualname__", "")) if x)
		moved = job_moves(named, given.get("kwargs") if isinstance(given.get("kwargs"), dict) else {})
		_note({"kind": "job", **({"method": named} if named else {}), **({"moves": moved} if moved else {})}, False)
		return _Job()


def _guard():
	"""Installs the Try guards once per process. Only a request with a Try running is affected."""
	if len(_PUT) != len(_PARTS):
		with _PUTTING:
			for part in _PARTS:
				if part not in _PUT:
					part()
					_PUT.add(part)
	commits_guarded(type(getattr(frappe.local, "db", None)))


_PUT = set()
_PUTTING = threading.RLock()


def _found(module, *names):
	"""The object at `module` (then each of `names`), or None if absent; a module that fails to import raises."""
	import importlib

	try:
		found = importlib.import_module(module)
	except ModuleNotFoundError as e:
		if e.name and (module == e.name or module.startswith(e.name + ".")):
			return None
		raise
	for name in names:
		found = getattr(found, name, None)
		if found is None:
			return None
	return found


def _jobs_held():
	from frappe.utils import background_jobs

	if getattr(background_jobs.get_queue, "_caffyne", False):
		return
	real_queue = background_jobs.get_queue

	def get_queue(*args, **kwargs):
		if _held() is not None:
			return _Queue()
		_note({"kind": "job"}, False)
		return real_queue(*args, **kwargs)

	get_queue._caffyne = True
	background_jobs.get_queue = get_queue


def _requests_held():
	import requests.adapters

	real_send = requests.adapters.HTTPAdapter.send

	def send(self, request, *args, **kwargs):
		if _note({"kind": "call", "to": urlparse(str(request.url or "")).hostname or ""}, True):
			raise requests.exceptions.ConnectionError(REFUSED)
		with _said_once():
			return real_send(self, request, *args, **kwargs)

	requests.adapters.HTTPAdapter.send = send


def _mail_connections_held():
	import smtplib

	real_connect = smtplib.SMTP.connect

	def connect(self, host="localhost", *args, **kwargs):
		if _note({"kind": "mail", "to": str(host or ""), "by": "connection"}, True):
			raise smtplib.SMTPConnectError(421, REFUSED)
		with _said_once():
			return real_connect(self, host, *args, **kwargs)

	smtplib.SMTP.connect = connect


def _screen_messages_held():
	"""Holds realtime messages during a Try and records them as `told`."""
	realtime = _found("frappe.realtime")
	real_emit = realtime.emit_via_redis

	def emit_via_redis(event, message, room, *args, **kwargs):
		held = _held()
		if held is not None:
			told = getattr(held, "told", None)
			if told is not None:
				told.append({"event": event, "room": room})
			return None
		return real_emit(event, message, room, *args, **kwargs)

	realtime.emit_via_redis = emit_via_redis


def _connections_held():
	"""Refuses outbound connections during a Try, except to the site's own services."""
	import socket

	real_create = socket.create_connection

	def create_connection(address, *args, **kwargs):
		if not _inside_one() and not _own_service(address) and _note({"kind": "call", "to": str(address[0] if isinstance(address, tuple) else address), "by": "connection"}, True):
			raise ConnectionRefusedError(REFUSED)
		with _said_once():
			return real_create(address, *args, **kwargs)

	socket.create_connection = create_connection


def _fence_up():
	"""File writes, programs and network connections are held during a Try and recorded during an observed write."""
	_duck_watched()

	if not _FENCED:
		import sys
		import tempfile

		_TEMP.append(tempfile.gettempdir().rstrip("/") + "/")
		sys.addaudithook(_fenced)
		_FENCED.append(True)


# The most recipients a queued mail is noted with.
MAIL_TO_MOST = 20


def _about(doctype, name):
	"""The record something leaving the site is about."""
	return {"about": {"doctype": doctype, **({"name": name} if name else {})}} if doctype else {}


def _queued_mail_said():
	"""Records mail the site queues: its recipients and the record it is about."""
	builder = _found("frappe.email.doctype.email_queue.email_queue", "QueueBuilder")
	if builder is None:
		return
	real_process = builder.process

	def process(self, *args, **kwargs):
		out = real_process(self, *args, **kwargs)
		to = sorted(set(self.final_recipients() + self.final_cc() + _final_bcc(self)))
		if to:
			_note({"kind": "mail", "to": to[:MAIL_TO_MOST], **({"more": len(to) - MAIL_TO_MOST} if len(to) > MAIL_TO_MOST else {}), **_about(self.reference_doctype, self.reference_name)}, False)
		return out

	builder.process = process


def _final_bcc(builder):
	"""A queued mail's BCC recipients, less those who unsubscribed."""
	own = getattr(builder, "final_bcc", None)
	if own is not None:
		return own()
	gone = builder.get_unsubscribed_user_emails()
	return [m for m in builder.bcc if m not in gone]


def _statements_watched():
	"""Counts every statement; inside together(), refuses one that would end the transaction or persist at once."""
	from frappe.database.database import Database

	real_sql = Database.sql

	def sql(self, query, *args, **kwargs):
		if kwargs.get("run", True) is not False and not kwargs.get("explain"):
			if _statement(self, query if isinstance(query, str) else str(query)) == "held":
				return ()
		return real_sql(self, query, *args, **kwargs)

	sql._real = real_sql
	Database.sql = sql

	real_ddl = Database.sql_ddl

	def sql_ddl(self, *args, **kwargs):
		if frappe.local.flags.get("caffyne_schema_held") is not None:
			frappe.local.flags.caffyne_schema_held.append("structure")
			return ()
		refused = frappe.local.flags.get("caffyne_together")
		if refused is not None:
			refused.append("structure")
			refuse(AtOnce, what="structure")
		return real_ddl(self, *args, **kwargs)

	Database.sql_ddl = sql_ddl


def _commits_held():
	"""Every commit the site requests: held during a Try, refused inside together() or a batch within a Try."""
	from frappe.database.database import Database

	Database.commit = _guarding(Database.commit)


def _rollbacks_watched():
	"""Notes a full rollback the site's own code asks for during a Try."""
	from frappe.database.database import Database

	if not hasattr(Database.rollback, "_real"):
		Database.rollback = _watching(Database.rollback)


def _watching(real_rollback):
	"""A rollback that, in a Try, first notes the error being handled (undid_itself)."""

	def rollback(self, *args, **kwargs):
		flags = frappe.local.flags
		if flags.get("caffyne_undo") is not None and kwargs.get("save_point") is None and flags.get("caffyne_undid") is None:
			flags.caffyne_undid = sys.exc_info()[1] or True
		return real_rollback(self, *args, **kwargs)

	rollback._real = real_rollback
	return rollback


def undid_itself():
	"""The site's own refusal where its code rolled back a Try's work itself; None when it did not."""
	undid = frappe.local.flags.pop("caffyne_undid", None)
	if undid is None:
		return None
	if isinstance(undid, BaseException):
		return undid
	err = Unsettled()
	err.facts = {"what": "undid_itself"}
	return err


def commits_guarded(kind):
	"""Routes every commit of the site's database, whatever its class, through the same guard."""
	with _PUTTING:
		for k in getattr(kind, "__mro__", ()):
			own = vars(k).get("commit")
			if callable(own) and not hasattr(own, "_real"):
				k.commit = _guarding(own)


def _guarding(real_commit):

	def commit(self, *args, **kwargs):
		if _a_commit_held():
			return None
		refused = frappe.local.flags.get("caffyne_together")
		if refused is not None and not isinstance(refused, _TheTries):
			refused.append("saves_at_once")
			refuse(AtOnce, what="saves_at_once")
		if isinstance(frappe.local.flags.get("caffyne_people"), dict) and self is getattr(frappe.local, "db", None):
			from caffyne_connect import rights

			rights.managing_kept()
		return real_commit(self, *args, **kwargs)

	commit._real = real_commit
	return commit


def _a_commit_held():
	"""Whether this is the site's own commit inside a Try, which is held and recorded (saves_at_once)."""
	flags = frappe.local.flags
	if flags.get("caffyne_undo") is None or not isinstance(flags.get("caffyne_together"), _TheTries):
		return False
	wrote, held = flags.get("caffyne_wrote"), _held()
	if wrote and held is not None:
		kept = list(dict.fromkeys(t[3:] for t in wrote if t.startswith("tab")))
		noted = next((h for h in held if h.get("kind") == "commit"), None)
		if noted is None:
			held.append({"kind": "commit", "kept": kept})
		else:
			noted["kept"] = list(dict.fromkeys(noted["kept"] + kept))
	return True


class _TheTries(list):
	"""The refusals list of a Try's own together(in_a_try=True) block."""


def saves_at_once(held):
	"""The Try result's report of a held site commit: {saves_at_once: [DocTypes]}, or {}."""
	from caffyne_connect import rights

	kept = next((h["kept"] for h in held or () if h.get("kind") == "commit"), None)
	return {**({"saves_at_once": kept} if kept is not None else {}), **rights.said(getattr(held, "rights", None), getattr(held, "people", None))}


def _redis_in_the_request():
	"""Cache commands during a Try: writes are kept in the request and read back there."""
	from frappe.utils.redis_wrapper import RedisWrapper

	real_command = RedisWrapper.execute_command

	def execute_command(self, *args, **options):
		mine = frappe.local.flags.get("caffyne_undo") if args else None
		if mine is None:
			return real_command(self, *args, **options)
		local, answer = _overlaid(self, mine, args)
		if local:
			return answer
		return real_command(self, *args, **options)

	execute_command._real = real_command
	RedisWrapper.execute_command = execute_command


def _client_cache_to_redis():
	"""During a Try, the worker's client cache goes straight to the shared cache."""
	client_cache = _found("frappe.utils.redis_wrapper", "ClientCache")
	if client_cache is None or getattr(client_cache.get_value, "_caffyne", False):
		return
	real_get, real_set = client_cache.get_value, client_cache.set_value

	def client_get(self, key, *, shared=False, generator=None):
		mine = frappe.local.flags.get("caffyne_undo")
		if mine is None:
			return real_get(self, key, shared=shared, generator=generator)
		made = self.redis.make_key(key, shared=shared)
		if self.healthy and _bytes(made) not in mine:
			had = self.cache.get(made)
			if had is not None and time.monotonic() < had.expiry:
				return had.value
		return self.redis.get_value(key, shared=shared, generator=generator)

	def client_set(self, key, val, *, shared=False):
		if frappe.local.flags.get("caffyne_undo") is None:
			return real_set(self, key, val, shared=shared)
		return self.redis.set_value(key, val, shared=shared)

	client_get._caffyne = client_set._caffyne = True
	client_cache.get_value, client_cache.set_value = client_get, client_set


def _site_memos_in_the_request():
	"""Keeps values a Try would store in site memos in the request, read back only by that Try."""
	caching = _found("frappe.utils.caching")
	store = caching._SITE_CACHE
	if isinstance(store, defaultdict) and not isinstance(store, _Memos):
		caching._SITE_CACHE = _as_memos(store)


def _memos_made(factory):
	sample = factory()
	if isinstance(sample, defaultdict):
		inner = _memos_made(sample.default_factory)
		return lambda: _Memos(inner)
	return _Memo


def _as_memos(store):
	if not isinstance(store, defaultdict):
		return _Memo(store)
	return _Memos(_memos_made(store.default_factory), {k: _as_memos(v) for k, v in list(store.items())})


def _sqlite_guarded():
	"""Opens every SQLite connection guarded: in a Try, writes are held and count as a change."""
	import sqlite3

	if getattr(sqlite3.connect, "_caffyne", False):
		return
	real_sqlite = sqlite3.connect

	def connect_sqlite(*args, **kwargs):
		if "factory" not in kwargs and len(args) < 6:
			kwargs["factory"] = _guarded_sqlite()
			kwargs.setdefault("cached_statements", 0)
		return real_sqlite(*args, **kwargs)

	connect_sqlite._caffyne = True
	sqlite3.connect = connect_sqlite


def _memo():
	"""The request-local store for a Try's memo values (a new one per Try)."""
	try:
		undo = frappe.local.flags.get("caffyne_undo")
	except (AttributeError, RuntimeError):
		return None
	if undo is None:
		return None
	kept = frappe.local.flags.get("caffyne_memo")
	if kept is None or kept[0] is not undo:
		kept = frappe.local.flags.caffyne_memo = (undo, {})
	return kept[1]


class _Memo(dict):
	"""One @site_cache memo; in a Try its values are kept in the request and read back only by this memo."""

	def __setitem__(self, key, value):
		mine = _memo()
		if mine is None:
			return super().__setitem__(key, value)
		mine[(id(self), key)] = (self, value)

	def _kept(self, mine, key):
		got = mine.get((id(self), key)) if mine is not None else None
		return got if got is not None and got[0] is self else None

	def __getitem__(self, key):
		got = self._kept(_memo(), key)
		if got is not None:
			return got[1]
		return super().__getitem__(key)

	def __contains__(self, key):
		return self._kept(_memo(), key) is not None or super().__contains__(key)


class _Memos(defaultdict):
	"""The site's memos, each a _Memo."""


class _Held(list):
	"""What a Try held back, what the action triggered (`fires`) and the realtime messages it would have sent (`told`)."""

	fires = ()
	told = None


def _fires():
	try:
		return frappe.local.flags.get("caffyne_fires")
	except (AttributeError, RuntimeError):
		return None


def _fired(entry):
	fires = _fires()
	if fires is not None and entry not in fires["said"]:
		fires["said"].append(entry)


def _fires_watched():
	from frappe.core.doctype.server_script.server_script import ServerScript
	from frappe.email.doctype.notification.notification import Notification
	from frappe.model.document import Document

	if getattr(Document.run_method, "_caffyne", False):
		return
	real_run, real_notify, real_script = Document.run_method, Notification.send, ServerScript.execute_doc

	def run_method(self, method, *args, **kwargs):
		fires = _fires()
		if fires is not None and (self.doctype, method) not in fires["events"]:
			fires["events"].append((self.doctype, method))
		return real_run(self, method, *args, **kwargs)

	def notify(self, doc):
		also = self.get("send_system_notification") and self.channel != "System Notification"
		_fired({"kind": "notification", "name": self.name, "by": self.channel or "Email", **({"also": "System Notification"} if also else {}), **_about(doc.doctype, doc.name)})
		return real_notify(self, doc)

	def script_runs(self, doc):
		_fired({"kind": "script", "name": self.name, "on": self.doctype_event, **_about(doc.doctype, doc.name)})
		return real_script(self, doc)

	for fn in (run_method, notify, script_runs):
		fn._caffyne = True
	Document.run_method, Notification.send, ServerScript.execute_doc = run_method, notify, script_runs


def _apps_on(events):
	"""Other apps' code hooked on the events an action triggered, by app title."""
	try:
		hooks = frappe.get_doc_hooks()
	except Exception:  # noqa: BLE001 - the site's hooks cannot be read: nothing to say
		return []
	own, seen, out = {}, set(), []
	for doctype, method in events:
		if doctype not in own:
			module = frappe.get_meta(doctype).module
			own[doctype] = frappe.db.get_value("Module Def", module, "app_name") if module else None
		for path in (hooks.get(doctype) or {}).get(method) or []:
			app = str(path).split(".")[0]
			if app in ("frappe", "caffyne_connect", own[doctype]) or (app, method, doctype) in seen:
				continue
			seen.add((app, method, doctype))
			title = (frappe.get_hooks("app_title", app_name=app) or [app])[0]
			out.append({"kind": "app", "app": title, "on": method, "about": {"doctype": doctype}})
	return out


def _webhooks_at_commit():
	out = []
	for e in getattr(frappe.local, "_webhook_queue", None) or []:
		hook = e.get("webhook") or {}
		url = hook.get("request_url") or (frappe.db.get_value("Webhook", hook.get("name"), "request_url") if hook.get("name") else "")
		if url:
			entry = {"kind": "webhook", "name": hook.get("name") or "", "to": urlparse(str(url)).hostname or ""}
			if entry not in out:
				out.append(entry)
	return out


def _locks_in_the_request():
	"""Document file locks during a Try are kept in the request."""
	import os
	from time import time

	from frappe.utils import file_lock

	if getattr(file_lock.create_lock, "_caffyne", False):
		return
	real = {f: getattr(file_lock, f, None) for f in ("create_lock", "lock_exists", "lock_age", "delete_lock")}
	if real["lock_age"] is None:
		real["lock_age"] = lambda name: time() - os.path.getmtime(file_lock.get_lock_path(name))

	def create_lock(name):
		mine = _memo()
		if mine is None:
			return real["create_lock"](name)
		if lock_exists(name) and lock_age(name) <= 600:
			return False
		mine[("lock", name)] = time()
		return True

	def lock_exists(name):
		mine = _memo()
		if mine is None or ("lock", name) not in mine:
			return real["lock_exists"](name)
		return mine[("lock", name)] is not None

	def lock_age(name):
		mine = _memo()
		if mine is None or ("lock", name) not in mine:
			return real["lock_age"](name)
		if mine[("lock", name)] is None:
			raise FileNotFoundError(name)
		return time() - mine[("lock", name)]

	def delete_lock(name):
		mine = _memo()
		if mine is None:
			return real["delete_lock"](name)
		mine[("lock", name)] = None
		return True

	for fn in (create_lock, lock_exists, lock_age, delete_lock):
		fn._caffyne = True
		if hasattr(file_lock, fn.__name__):
			setattr(file_lock, fn.__name__, fn)


_LRU = {}


def _apps():
	try:
		return frozenset(frappe.get_all_apps(with_internal_apps=True)) | {"frappe"}
	except Exception:  # noqa: BLE001 - no apps.txt to read
		return frozenset(frappe.get_installed_apps() or ()) | {"frappe"}


def _of_an_app(fn, apps):
	return str(getattr(fn, "__module__", None) or "").split(".")[0] in apps


class _Miss(Exception):
	"""Raised in a Try by a memo's function when the memo has no value for these arguments."""


class _Lru:
	"""Wraps an app's functools.lru_cache memo. Outside a Try it behaves as any lru_cache; in a Try cached values are
	read, and new results are kept in the request only."""

	def __init__(self, memo, typed=False):
		import functools

		functools.update_wrapper(self, memo)
		self.__wrapped__ = fn = getattr(memo, "__wrapped__", memo)
		self._caffyne_memo, self._caffyne_typed = memo, bool(typed)

		def outside_a_Try(*args, **kwargs):
			if _memo() is not None:
				raise _Miss
			return fn(*args, **kwargs)

		made = _LRU.get("real") or functools._lru_cache_wrapper
		params = (getattr(memo, "cache_parameters", dict)() or {})
		self._peek = made(outside_a_Try, params.get("maxsize", 128), bool(typed), functools._CacheInfo)

	def __call__(self, *args, **kwargs):
		mine = _memo()
		if mine is None:
			return self._peek(*args, **kwargs)
		import functools

		key = (id(self._caffyne_memo), functools._make_key(args, kwargs, self._caffyne_typed))
		if key not in mine:
			try:
				return self._peek(*args, **kwargs)
			except _Miss:
				pass
			mine[key] = self.__wrapped__(*args, **kwargs)
		return mine[key]

	def __get__(self, obj, objtype=None):
		import types

		return self if obj is None else types.MethodType(self, obj)

	def cache_info(self):
		return self._peek.cache_info()

	def cache_clear(self):
		self._peek.cache_clear()
		return self._caffyne_memo.cache_clear()

	def __reduce__(self):
		return self.__qualname__

	def __eq__(self, other):
		return other is self or other is self._caffyne_memo or isinstance(other, _Lru) and other._caffyne_memo is self._caffyne_memo

	def __hash__(self):
		return hash(self._caffyne_memo)

	def __repr__(self):
		return repr(self._caffyne_memo)


def _lru_everywhere():
	"""Once per process: routes every app's lru_cache memo through _Lru."""
	import functools
	import sys

	if _LRU or getattr(functools._lru_cache_wrapper, "_caffyne", False):
		return
	real = functools._lru_cache_wrapper
	apps = _apps()
	_LRU["real"] = real

	def ours(memo):
		if type(memo) is not real or not _of_an_app(getattr(memo, "__wrapped__", None), apps):
			return None
		if id(memo) not in _LRU:
			_LRU[id(memo)] = _Lru(memo, (getattr(memo, "cache_parameters", dict)() or {}).get("typed"))
		return _LRU[id(memo)]

	# Memos created from now on.
	def made(user_function, maxsize, typed, info):
		memo = real(user_function, maxsize, typed, info)
		return _Lru(memo, typed) if _of_an_app(user_function, apps) else memo

	made._caffyne = True
	functools._lru_cache_wrapper = made

	# Memos created earlier, where app code references them.
	for name, module in list(sys.modules.items()):
		if name.split(".")[0] not in apps:
			continue
		space = getattr(module, "__dict__", None)
		if not isinstance(space, dict):
			continue
		for key, value in list(space.items()):
			lru = ours(value)
			if lru is not None:
				space[key] = lru
			elif isinstance(value, type) and getattr(value, "__module__", None) == name:
				for attr, held in list(vars(value).items()):
					inner = held.__func__ if isinstance(held, (staticmethod, classmethod)) else held
					lru = ours(inner)
					if lru is not None:
						try:
							setattr(value, attr, type(held)(lru) if inner is not held else lru)
						except (TypeError, AttributeError):
							pass


_FENCED = []
# Audit events that change files or start a program: held during a Try.
_FILES = frozenset(("os.remove", "os.rename", "os.rmdir", "os.truncate", "os.chmod", "os.chown", "os.link", "os.symlink", "os.mkdir", "os.utime", "shutil.rmtree", "shutil.move", "shutil.copyfile", "shutil.copytree"))
_PROGRAMS = frozenset(("subprocess.Popen", "os.system", "os.posix_spawn", "os.exec", "os.spawn", "os.fork", "os.forkpty", "pty.spawn", "ctypes.dlopen"))


_TEMP = []


def _scratch(path):
	"""A path outside the site's data: the temp directory or the bytecode cache."""
	text = path.decode(errors="replace") if isinstance(path, bytes) else str(path or "")
	return text.endswith(".pyc") or "__pycache__" in text or bool(_TEMP) and (text + "/").startswith(_TEMP[0])


def _opens_to_write(args):
	import os

	path, mode, flags = (list(args) + [None, None, None])[:3]
	if isinstance(path, int):
		return False  # a file already open
	writes = bool(mode) and any(c in str(mode) for c in "wax+")
	if not mode and isinstance(flags, int):
		writes = bool(flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_APPEND | os.O_TRUNC))
	return writes and not _scratch(path)


def _fenced(event, args):
	"""The file and program guard: acts only during a Try or an observed write."""
	if event not in _FILES and event not in _PROGRAMS and event not in ("open", "socket.connect"):
		return
	try:
		Try_on = frappe.local.flags.get("caffyne_try") is not None
		watched = frappe.local.flags.get("caffyne_seen") is not None
	except Exception:  # noqa: BLE001 - outside a request: nothing to fence
		return
	if not (Try_on or watched):
		return
	if event == "socket.connect":
		address = args[1] if len(args) > 1 else None
		if _inside_one() or _own_service(address):
			return
		if _note({"kind": "call", "to": str(address[0] if isinstance(address, tuple) else address), "by": "connection"}, True):
			raise ConnectionRefusedError(REFUSED)
		return
	if not Try_on:
		return
	if event == "open":
		if not _opens_to_write(args) or _appends_to_a_log(args) or _the_frameworks_own_note(args):
			return
	elif event in _FILES:
		if all(_scratch(a) for a in args if isinstance(a, (str, bytes))) or _rotates_a_log(event, args):
			return
	_note({"kind": "file" if event not in _PROGRAMS else "program"}, True)
	raise PermissionError(HELD_HERE)


def _the_frameworks_own_note(args):
	"""A file in the site's folder that Frappe's own code adds while it runs a statement; allowed during a Try."""
	import os
	import sys

	path, mode, flags = (list(args) + [None, None, None])[:3]
	if isinstance(path, int):
		return False
	adds = str(mode or "") in ("a", "ab", "x", "xb")
	if not mode and isinstance(flags, int):
		adds = bool(flags & os.O_APPEND) or bool(flags & os.O_CREAT and flags & os.O_EXCL)
	if not adds:
		return False
	site = getattr(frappe.local, "site_path", None)
	if not site:
		return False
	text = path.decode(errors="replace") if isinstance(path, bytes) else str(path or "")
	if os.path.dirname(os.path.abspath(text)) != os.path.abspath(site):
		return False
	frame = sys._getframe(1)
	while frame is not None and frame.f_globals.get("__name__") == __name__:
		frame = frame.f_back
	module = str(frame.f_globals.get("__name__") or "") if frame else ""
	return module == "frappe" or module.startswith("frappe.")


def _log_folders():
	import os

	out = [os.path.join(frappe.utils.get_bench_path(), "logs")]
	site = getattr(frappe.local, "site_path", None)
	if site:
		out.append(os.path.join(site, "logs"))
	return [os.path.abspath(p).rstrip("/") + "/" for p in out]


def _a_log(path):
	import os

	text = path.decode(errors="replace") if isinstance(path, bytes) else str(path or "")
	if not text:
		return False
	full = os.path.abspath(text)
	return any(full.startswith(folder) and "/" not in full[len(folder) :] for folder in _log_folders())


def _appends_to_a_log(args):
	"""An open that only appends to the process's own log file; allowed."""
	import os

	path, mode, flags = (list(args) + [None, None, None])[:3]
	if mode:
		appends = "a" in str(mode) and "+" not in str(mode)
	else:
		appends = isinstance(flags, int) and bool(flags & os.O_APPEND) and not flags & (os.O_TRUNC | os.O_RDWR)
	return appends and _a_log(path)


def _rotates_a_log(event, args):
	import sys

	if event not in ("os.rename", "os.remove"):
		return False
	paths = [a for a in args if isinstance(a, (str, bytes))]
	if not paths or not all(_a_log(p) for p in paths):
		return False
	frame = sys._getframe(1)
	while frame is not None:
		code = frame.f_code
		if code.co_name in ("doRollover", "rotate") and code.co_filename.replace("\\", "/").endswith("logging/handlers.py"):
			return True
		frame = frame.f_back
	return False


def _duck(connect):
	if getattr(connect, "_caffyne", False):
		return connect

	def guarded(database=":memory:", read_only=False, *args, **kwargs):
		place = str(database or ":memory:")
		try:
			Try_on = frappe.local.flags.get("caffyne_try") is not None
		except (AttributeError, RuntimeError):
			Try_on = False
		if Try_on and not read_only and not place.startswith(":memory:") and not _scratch(place):
			_note({"kind": "store"}, True)
			raise PermissionError(HELD_HERE)
		return connect(database, read_only, *args, **kwargs)

	guarded._caffyne = True
	return guarded


def _duck_watched():
	"""Guards duckdb.connect, now or when DuckDB is imported."""
	import sys

	if "duckdb" in sys.modules:
		sys.modules["duckdb"].connect = _duck(sys.modules["duckdb"].connect)
		return
	if any(isinstance(f, _DuckFinder) for f in sys.meta_path):
		return
	sys.meta_path.insert(0, _DuckFinder())


class _DuckFinder:

	def find_spec(self, name, path=None, target=None):
		if name != "duckdb":
			return None
		import importlib.util
		import sys

		sys.meta_path.remove(self)
		spec = importlib.util.find_spec(name)
		if spec is None or spec.loader is None:
			return spec
		load = spec.loader.exec_module

		def exec_module(module):
			load(module)
			module.connect = _duck(module.connect)

		spec.loader.exec_module = exec_module
		return spec


HELD_HERE = "Not done: a Try changes no file and runs no program outside the site's database."


def _inside_one():
	"""Whether an outbound call already recorded is opening its socket now."""
	try:
		return bool(frappe.local.flags.get("caffyne_out"))
	except (AttributeError, RuntimeError):
		return False


@contextmanager
def _said_once():
	try:
		flags = frappe.local.flags
	except (AttributeError, RuntimeError):
		yield
		return
	was = flags.get("caffyne_out")
	flags.caffyne_out = (was or 0) + 1
	try:
		yield
	finally:
		if was is None:
			flags.pop("caffyne_out", None)
		else:
			flags.caffyne_out = was


_SQLITE = []


def _sqlite_reads():
	"""SQLite actions that persist nothing."""
	import sqlite3

	return frozenset(getattr(sqlite3, name) for name in ("SQLITE_READ", "SQLITE_SELECT", "SQLITE_FUNCTION", "SQLITE_PRAGMA", "SQLITE_TRANSACTION", "SQLITE_SAVEPOINT", "SQLITE_RECURSIVE") if hasattr(sqlite3, name))


_SCHEMA_TABLES = frozenset(("sqlite_master", "sqlite_schema", "sqlite_temp_master", "sqlite_temp_schema"))


def _guarded_sqlite():
	"""An SQLite connection class whose writes are held during a Try."""
	if _SQLITE:
		return _SQLITE[0]
	import sqlite3

	reads = _sqlite_reads()

	def judged(conn):
		def authorize(action, arg1, arg2, database, inner):
			if action == sqlite3.SQLITE_PRAGMA and str(arg1 or "").lower() == "writable_schema" and arg2 is not None:
				conn._caffyne_schema_writable = str(arg2).strip().lower() not in ("0", "off", "false", "no")
			if frappe.local.flags.get("caffyne_undo") is None or action in reads or database == "temp":
				return sqlite3.SQLITE_OK
			# A schema-table update alone writes nothing, unless writable_schema is on.
			if action == sqlite3.SQLITE_UPDATE and str(arg1 or "").lower() in _SCHEMA_TABLES and not conn._caffyne_schema_writable:
				return sqlite3.SQLITE_OK
			conn._caffyne_refused = True
			return sqlite3.SQLITE_DENY

		return authorize

	def held(conn, run):
		conn._caffyne_refused = False
		try:
			return run()
		except sqlite3.DatabaseError:
			if not conn._caffyne_refused:
				raise
			_note({"kind": "store"}, True)
			return None
		finally:
			conn._caffyne_refused = False

	class Cursor(sqlite3.Cursor):
		def execute(self, query, *args, **kwargs):
			out = held(self.connection, lambda: super(Cursor, self).execute(query, *args, **kwargs))
			return self if out is None else out

		def executemany(self, query, *args, **kwargs):
			out = held(self.connection, lambda: super(Cursor, self).executemany(query, *args, **kwargs))
			return self if out is None else out

		def executescript(self, script, *args, **kwargs):
			out = held(self.connection, lambda: super(Cursor, self).executescript(script, *args, **kwargs))
			return self if out is None else out

	class Connection(sqlite3.Connection):
		def __init__(self, *args, **kwargs):
			super().__init__(*args, **kwargs)
			self._caffyne_refused = self._caffyne_schema_writable = False
			self.set_authorizer(judged(self))

		def cursor(self, factory=None):
			return super().cursor(factory or Cursor)

		def execute(self, query, *args, **kwargs):
			return self.cursor().execute(query, *args, **kwargs)

		def executemany(self, query, *args, **kwargs):
			return self.cursor().executemany(query, *args, **kwargs)

		def executescript(self, script, *args, **kwargs):
			return self.cursor().executescript(script, *args, **kwargs)

	_SQLITE.append(Connection)
	return Connection


_FIRST = re.compile(r"(?:\s+|\(|/\*.*?\*/|--[^\n]*(?:\n|$)|#[^\n]*(?:\n|$))*([A-Za-z]*)(\s+[A-Za-z]+)?", re.S)
_READS = frozenset(("select", "show", "explain", "describe", "desc", "with", "savepoint", "release"))
_ROWS = frozenset(("insert", "update", "delete", "replace", "merge"))
_CHANGES_ROWS = re.compile(r"\b(insert|update|delete|replace|merge)\b", re.I)


def _kind(query):
	"""A statement's effect on the transaction: "reads", "rows", "structure" or "ends". Unknown is "ends"."""
	m = _FIRST.match(query or "")
	first, second = (m.group(1) or "").lower(), (m.group(2) or "").strip().lower()
	if first == "with":
		return "rows" if _CHANGES_ROWS.search(query) else "reads"
	if first in _READS:
		return "reads"
	if first == "rollback" and second == "to":
		return "reads"
	if first == "set":
		return "ends" if "autocommit" in query.lower() else "reads"
	if first == "pragma":
		return _pragma_kind(query)
	if first in ("create", "drop") and second == "temporary":
		return "reads"
	if first in _ROWS:
		return "rows"
	return "structure" if first in ("create", "alter", "drop", "truncate", "rename") else "ends"


# SQLite's PRAGMAs: Frappe's SQLite database reads its schema with them. Reading one, or setting one that lasts only
# for the connection, changes nothing in the site's file; these write it, and so does setting any other.
_PRAGMA = re.compile(r"\s*pragma\s+(?:\w+\s*\.\s*)?(\w+)\s*(=)?", re.I)
_PRAGMA_WRITES = frozenset(("wal_checkpoint", "optimize", "incremental_vacuum"))
_PRAGMA_CONNECTION = frozenset((
	"busy_timeout", "cache_size", "cache_spill", "temp_store", "mmap_size", "foreign_keys", "defer_foreign_keys",
	"query_only", "case_sensitive_like", "recursive_triggers", "analysis_limit", "threads", "soft_heap_limit",
	"hard_heap_limit", "reverse_unordered_selects",
))


def _pragma_kind(query):
	m = _PRAGMA.match(query or "")
	name, sets = ((m.group(1) or "").lower(), bool(m.group(2))) if m else ("", True)
	if name in _PRAGMA_WRITES or (sets and name not in _PRAGMA_CONNECTION):
		return "ends"
	return "reads"


_LOCKING = re.compile(r"\bfor\s+(?:update|share)\b|\block\s+in\s+share\s+mode\b", re.I)


def _statement(db, query):
	"""Counts the statement; inside together(), refuses one that would end the transaction or persist at once."""
	kind = _kind(query)
	if kind == "reads":
		if frappe.local.flags.get("caffyne_locks") is not None and _LOCKING.search(query or ""):
			frappe.local.flags.caffyne_locks += 1
		return None
	# A raw COMMIT in a Try is held like frappe.db.commit, not counted.
	if kind == "ends" and (_FIRST.match(query or "").group(1) or "").lower() == "commit" and _a_commit_held():
		return "held"
	if kind == "rows" and frappe.local.flags.get("caffyne_marking") and not (frappe.local.flags.get("caffyne_undo") is not None and _target(query) in _not_undone(db)):
		# Frappe's bookkeeping writes (seen-by, tags) are not counted.
		return None
	db._caffyne_writes = getattr(db, "_caffyne_writes", 0) + 1
	if kind == "rows":
		from caffyne_connect import rights

		rights.before_a_write(_target(query))
	targets = frappe.local.flags.get("caffyne_targets")
	if targets is not None:
		targets.append(_target(query) if kind == "rows" else kind)
	wrote = frappe.local.flags.get("caffyne_wrote")
	if wrote is not None and kind == "rows":
		wrote.append(_target(query))
	# In a Try, rows of a non-transactional table are never written.
	if kind == "rows" and frappe.local.flags.get("caffyne_undo") is not None and _target(query) in _not_undone(db):
		return "held"
	if kind == "structure" and frappe.local.flags.get("caffyne_schema_held") is not None:
		frappe.local.flags.caffyne_schema_held.append(_target(query) or "structure")
		return "held"
	if kind != "rows":
		refused = frappe.local.flags.get("caffyne_together")
		if refused is not None:
			said = "structure" if kind == "structure" else "saves_at_once"
			refused.append(said)
			refuse(AtOnce, what=said)



def writes():
	"""The number of modifying statements this connection has run."""
	_guard()
	return getattr(frappe.db, "_caffyne_writes", 0)


_TARGET = re.compile(
	r"""^\s*(?:(?:insert|replace)\s+(?:(?:low_priority|delayed|high_priority|ignore)\s+)*(?:into\s+)?|update\s+(?:(?:low_priority|ignore)\s+)*|delete\s+(?:(?:low_priority|quick|ignore)\s+)*from\s+)(?:`([^`]+)`|"([^"]+)"|([\w$]+))""",
	re.I,
)
_ENGINES = {}


def _target(query):
	m = _TARGET.match(query or "")
	return next((g for g in m.groups() if g), "") if m else ""


def _not_undone(db):
	"""The site's tables a rollback cannot undo, read again every ten minutes."""
	import time

	if getattr(db, "db_type", "mariadb") != "mariadb":
		return frozenset()
	name = getattr(db, "cur_db_name", "") or ""
	at, tables = _ENGINES.get(name, (0, frozenset()))
	if time.monotonic() - at > 600:
		rows = _raw_sql(db, "select table_name, engine from information_schema.tables where table_schema = database() and table_type = 'BASE TABLE'")
		tables = frozenset(str(t) for t, e in rows if str(e or "").lower() != "innodb")
		_ENGINES[name] = (time.monotonic(), tables)
	return tables


def _raw_sql(db, query):
	"""The unwrapped Database.sql, neither counted nor held."""
	from frappe.database.database import Database

	return getattr(Database.sql, "_real", Database.sql)(db, query)


# ---- the cache in a Try: writes kept in the request ----

_COMMANDS = {}
_GONE = object()


def _name(word):
	return (word.decode() if isinstance(word, bytes) else str(word)).split(" ")[0].lower()


def _bytes(value):
	if isinstance(value, bytes):
		return value
	return str(value).encode()


def _describe_all():
	"""Every cache command, described once per process as a Try starts."""
	if _COMMANDS:
		return
	try:
		got = _raw_redis(frappe.cache, "COMMAND")
	except Exception:  # noqa: BLE001 - no Redis now: each command is described as it comes
		return
	for name, info in (got.items() if isinstance(got, dict) else ()):
		if isinstance(info, dict) and info.get("flags") is not None:
			flags = frozenset((f.decode() if isinstance(f, bytes) else str(f)).lower() for f in info.get("flags") or ())
			_COMMANDS[_name(name)] = (flags, int(info.get("first_key_pos") or 0), int(info.get("last_key_pos") or 0), int(info.get("step_count") or 0))


def _described(redis, name):
	if name not in _COMMANDS:
		info = None
		try:
			info = _as_described(_raw_redis(redis, "COMMAND", "INFO", name), name)
		except Exception:  # noqa: BLE001 - unavailable now: held this time
			return None
		if not info:
			return None
		flags = frozenset((f.decode() if isinstance(f, bytes) else str(f)).lower() for f in info.get("flags") or ())
		_COMMANDS[name] = (flags, int(info.get("first_key_pos") or 0), int(info.get("last_key_pos") or 0), int(info.get("step_count") or 0))
	return _COMMANDS[name]


def _as_described(got, name):
	return got.get(name) if isinstance(got, dict) else None


def _keys_of(args, first, last, step):
	if first <= 0 or step <= 0 or len(args) <= first:
		return []
	end = len(args) + last if last < 0 else last
	return [_bytes(k) for k in args[first : end + 1 : step]]


_COUNTERS = {"incr": 1, "decr": -1, "incrby": 1, "decrby": -1}
_PUSHES = frozenset(("lpush", "rpush", "lpushx", "rpushx", "linsert"))


def _throttling():
	"""Whether the cache write under way is Frappe's rate limiter counting this request."""
	import sys

	frame = sys._getframe(2)
	while frame is not None:
		if frame.f_globals.get("__name__") == "frappe.rate_limiter":
			return True
		frame = frame.f_back
	return False


def _held_redis(answer=None):
	_note({"kind": "cache"}, True)
	return True, answer


def _overlaid(redis, mine, args):
	"""(True, reply) when the command is answered in the request; (False, None) when it goes to Redis unchanged."""
	name = _name(args[0])
	info = _described(redis, name)
	if info is None:
		return _held_redis()
	flags, first, last, step = info
	keys = _keys_of(args, first, last, step)
	if "write" not in flags:
		if "may_replicate" in flags or "movablekeys" in flags:
			return _held_redis(0 if "pubsub" in flags else None)
		if not any(k in mine for k in keys):
			return False, None
		return _read_mine(redis, mine, name, keys, args)
	if not keys or "movablekeys" in flags:
		return _held_redis()
	return _write_mine(redis, mine, name, keys, list(args[2:]))


def _now(redis, mine, key):
	"""A key as the Try sees it."""
	if key in mine:
		got = mine[key]
		return None if got is _GONE else got
	kind = _raw_redis(redis, "TYPE", key)
	kind = kind.decode() if isinstance(kind, bytes) else str(kind)
	if kind == "string":
		return ("str", _raw_redis(redis, "GET", key))
	if kind == "hash":
		return ("hash", dict(_raw_redis(redis, "HGETALL", key) or {}))
	if kind == "set":
		return ("set", set(_raw_redis(redis, "SMEMBERS", key) or ()))
	if kind == "list":
		return ("list", list(_raw_redis(redis, "LRANGE", key, 0, -1) or ()))
	if kind == "none":
		return None
	return ("other", None)


def _write_mine(redis, mine, name, keys, rest):
	key = keys[0]
	if name in ("del", "unlink"):
		n = 0
		for k in keys:
			n += _now(redis, mine, k) is not None
			mine[k] = _GONE
		return True, n
	if len(keys) > 1:
		return _held_redis()
	now = _now(redis, mine, key)
	if name in ("lpush", "rpush", "lpushx", "rpushx", "lpop", "rpop", "blpop", "brpop") and (now is None or now[0] == "list"):
		items = list(now[1]) if now else []
		if name in ("blpop", "brpop", "lpop", "rpop") and frappe.local.flags.get("caffyne_locks") is not None:
			# A semaphore token in a Try is only simulated.
			frappe.local.flags.caffyne_locks += 1
		if name in ("blpop", "brpop"):
			if not items:
				return True, None
			got = items.pop(0 if name == "blpop" else -1)
			mine[key] = ("list", items) if items else _GONE
			return True, [key, got]
		if name in ("lpop", "rpop"):
			if rest:
				return _held_redis()
			if not items:
				return True, None
			got = items.pop(0 if name == "lpop" else -1)
			mine[key] = ("list", items) if items else _GONE
			return True, got
		if name.endswith("x") and not items:
			return True, 0
		values = [_bytes(v) for v in rest]
		items = (list(reversed(values)) + items) if name.startswith("l") else items + values
		mine[key] = ("list", items)
		return True, len(items)
	if name in _PUSHES:
		try:
			length = int(_raw_redis(redis, "LLEN", key) or 0)
		except Exception:  # noqa: BLE001 - not a list
			return _held_redis()
		return _held_redis(length + (len(rest) if name != "linsert" else 1))
	if name in _COUNTERS and (now is None or now[0] == "str"):
		try:
			counted = int(now[1] if now else 0) + _COUNTERS[name] * (int(rest[0]) if rest else 1)
		except (TypeError, ValueError):
			return _held_redis()
		if _throttling():
			mine[key] = ("str", str(counted).encode())
			return True, counted
		return _held_redis(counted)
	if now is not None and now[0] == "other":
		return _held_redis()
	if name in ("set", "setex", "psetex", "setnx", "getset"):
		value = rest[1] if name in ("setex", "psetex") else rest[0] if rest else b""
		options = {_name(x) for x in rest[1:]} if name == "set" else set()
		if (name == "setnx" or "nx" in options) and now is not None:
			return True, (0 if name == "setnx" else None)
		if "xx" in options and now is None:
			return True, None
		old = now[1] if now and now[0] == "str" else None
		mine[key] = ("str", _bytes(value))
		return True, (old if name == "getset" or "get" in options else (1 if name == "setnx" else True))
	if name in ("hset", "hmset", "hsetnx", "hdel"):
		fields = dict(now[1]) if now and now[0] == "hash" else {}
		if now is not None and now[0] != "hash":
			return _held_redis()
		if name == "hdel":
			n = sum(1 for f in rest if _bytes(f) in fields)
			for f in rest:
				fields.pop(_bytes(f), None)
			mine[key] = ("hash", fields) if fields else _GONE
			return True, n
		pairs = list(zip(rest[0::2], rest[1::2]))
		if name == "hsetnx" and _bytes(pairs[0][0]) in fields:
			return True, False
		new = sum(1 for f, _ in pairs if _bytes(f) not in fields)
		fields.update({_bytes(f): _bytes(v) for f, v in pairs})
		mine[key] = ("hash", fields)
		return True, (True if name == "hmset" else bool(new) if name == "hsetnx" else new)
	if name in ("sadd", "srem"):
		if now is not None and now[0] != "set":
			return _held_redis()
		members = set(now[1]) if now else set()
		given = {_bytes(m) for m in rest}
		n = len(given - members) if name == "sadd" else len(given & members)
		members = members | given if name == "sadd" else members - given
		mine[key] = ("set", members) if members else _GONE
		return True, n
	if name in ("expire", "pexpire", "expireat", "pexpireat", "persist"):
		return True, now is not None
	return _held_redis()


def _read_mine(redis, mine, name, keys, args):
	"""A read of a key the Try wrote, from its own writes; held where that is not possible."""
	rest = list(args[2:])
	if name in ("exists", "touch"):
		return True, sum(_now(redis, mine, k) is not None for k in keys)
	if name == "mget":
		return True, [(n[1] if n and n[0] == "str" else None) for n in (_now(redis, mine, k) for k in keys)]
	now = _now(redis, mine, keys[0])
	kind = now[0] if now else None
	if name == "type":
		return True, {"str": b"string", "hash": b"hash", "set": b"set", "list": b"list", None: b"none"}.get(kind, b"none")
	if name in ("ttl", "pttl"):
		return True, (-2 if now is None else -1)
	if name in ("get", "strlen") and kind in ("str", None):
		value = now[1] if now else None
		return True, (value if name == "get" else len(value or b""))
	if kind in ("hash", None) and name in ("hget", "hmget", "hgetall", "hexists", "hkeys", "hvals", "hlen"):
		fields = now[1] if now else {}
		if name == "hget":
			return True, fields.get(_bytes(rest[0]))
		if name == "hmget":
			return True, [fields.get(_bytes(f)) for f in rest]
		if name == "hexists":
			return True, _bytes(rest[0]) in fields
		return True, {"hgetall": dict(fields), "hkeys": list(fields), "hvals": list(fields.values()), "hlen": len(fields)}[name]
	if kind in ("list", None) and name in ("llen", "lrange", "lindex"):
		items = now[1] if now else []
		if name == "llen":
			return True, len(items)
		if name == "lindex":
			i = int(rest[0])
			return True, (items[i] if -len(items) <= i < len(items) else None)
		start, stop = int(rest[0]), int(rest[1])
		stop = len(items) - 1 if stop == -1 else stop
		return True, items[start : stop + 1] if start >= 0 else items[start:][: (stop - start + 1) if stop >= 0 else None]
	if kind in ("set", None) and name in ("smembers", "sismember", "scard", "smismember"):
		members = now[1] if now else set()
		if name == "sismember":
			return True, _bytes(rest[0]) in members
		if name == "smismember":
			return True, [_bytes(m) in members for m in rest]
		return True, (set(members) if name == "smembers" else len(members))
	return _held_redis()


def _forgotten(mine):
	"""After a Try: drops its request-local cache values and every cached copy of those keys."""
	local = getattr(frappe.local, "cache", None)
	client = getattr(frappe, "client_cache", None)
	for key in list(mine):
		for k in {key, key.decode() if isinstance(key, bytes) else str(key)}:
			if isinstance(local, dict):
				local.pop(k, None)
			if client is not None and hasattr(client, "_pop"):
				with client.lock:
					client._pop(k)
	mine.clear()


def _raw_redis(redis, *op):
	"""A cache command through the unwrapped client."""
	from frappe.utils.redis_wrapper import RedisWrapper

	return getattr(RedisWrapper.execute_command, "_real", RedisWrapper.execute_command)(redis, *op)




def _own_service(address):
	"""Whether an address is one of the site's own services, by its config."""
	if not isinstance(address, tuple) or len(address) < 2:
		return True
	conf = frappe.local.conf or {}
	own = {(str(conf.get("db_host") or "127.0.0.1"), int(conf.get("db_port") or 3306))}
	if conf.get("replica_host"):
		own.add((str(conf.get("replica_host")), int(conf.get("replica_db_port") or conf.get("db_port") or 3306)))
	for k in ("redis_cache", "redis_queue", "redis_socketio"):
		u = urlparse(str(conf.get(k) or ""))
		if u.hostname:
			own.add((u.hostname, int(u.port or 6379)))
	host, port = str(address[0]), int(address[1])
	if (host, port) in own or (host in ("localhost", "127.0.0.1", "::1") and any(h in ("localhost", "127.0.0.1", "::1") and p == port for h, p in own)):
		return True
	return any(p == port and host in _addresses(h) for h, p in own)


_LOOKED_UP = {}


def _addresses(host):
	if host not in _LOOKED_UP:
		import socket

		try:
			_LOOKED_UP[host] = frozenset(str(a[4][0]) for a in socket.getaddrinfo(host, None))
		except OSError:
			_LOOKED_UP[host] = frozenset()
	return _LOOKED_UP[host]


def _at_commit():
	"""The Webhooks queued for the commit, with their target hosts."""
	out = []
	for e in getattr(frappe.local, "_webhook_queue", None) or []:
		hook = e.get("webhook") or {}
		url = hook.get("request_url") or (frappe.db.get_value("Webhook", hook.get("name"), "request_url") if hook.get("name") else "")
		if url:
			out.append({"kind": "call", "to": urlparse(str(url)).hostname or "", "at": "commit"})
	return out


def _outward(held):
	"""What would have left the site (or did, for an observed write), each once. Background jobs are not reported."""
	mails = any(h["kind"] == "mail" and h.get("by") != "connection" for h in held)
	hosts = {h.get("to") for h in held if h["kind"] == "mail" and h.get("by") == "connection"}
	seen, out = set(), []
	for h in held:
		if h["kind"] in ("job", "cache", "store", "file", "program", "commit"):
			continue
		if h.get("by") == "connection" and (h["kind"] == "call" and h.get("to") in hosts or h["kind"] == "mail" and mails):
			continue
		key = json.dumps([h["kind"], h.get("to") or "", h.get("at") or "", h.get("about") or ""], sort_keys=True, default=str)
		if key not in seen:
			seen.add(key)
			out.append({k: v for k, v in h.items() if k not in ("refused", "by")})
	return out


@contextmanager
def observed():
	"""During a real write, records what the site sends or queues. Yields a list filled once the write is done."""
	_guard()
	outer = _seen()
	if outer is not None:
		yield outer
		return
	seen = frappe.local.flags.caffyne_seen = []
	said = []
	try:
		yield said
	finally:
		frappe.local.flags.caffyne_seen = None
	said.extend(_outward(seen + _at_commit()))




def _no_commit():
	"""Before-commit hook for a commit forced from inside: refused inside together(); re-registers itself."""
	refused = frappe.local.flags.get("caffyne_together")
	if refused is not None:
		_before_commit(_no_commit)
		refused.append("structure")
		refuse(AtOnce, what="structure")


def _before_commit(fn):
	frappe.db.before_commit.add(fn)


def at_its_end(committed, rolled_back):
	"""Runs `committed` on commit or `rolled_back` on rollback; whichever happens cancels the other."""
	frappe.db.after_commit.add(committed)
	frappe.db.after_rollback.add(rolled_back)


@contextmanager
def together(on=True, in_a_try=False):
	"""Nothing commits inside this block: its work is kept or undone as one."""
	if not on:
		yield
		return
	_guard()
	_before_commit(_no_commit)
	had = frappe.local.flags.get("caffyne_together")
	refused = frappe.local.flags.caffyne_together = _TheTries() if in_a_try else []
	try:
		yield
	finally:
		frappe.local.flags.caffyne_together = had
		# A together() nested in a Try belongs to the Try: its refusals refuse the Try too.
		if refused and isinstance(had, _TheTries):
			had.extend(x for x in refused if x not in had)
	if refused:
		refuse(AtOnce, what=refused[0])






def wants_its_own_commit():
	"""Whether a command run inside together() asked to commit the site's work at once, on its own (saves_at_once)."""
	refused = frappe.local.flags.get("caffyne_together")
	return isinstance(refused, list) and not isinstance(refused, _TheTries) and "saves_at_once" in refused


@contextmanager
def apart():
	"""Inside together(): the site's own commits go through, for the one command it saves at once, on its own; together
	again after, with nothing of it left refused."""
	flags = frappe.local.flags
	had = flags.get("caffyne_together")
	flags.caffyne_together = None
	try:
		yield
	finally:
		if isinstance(had, list):
			had.clear()
		flags.caffyne_together = had
		if had is not None:
			_before_commit(_no_commit)


@contextmanager
def only_builds(explained=None):
	"""Code inside may only build an unsaved record: writes, sends, jobs and calls out refuse the block.
	`explained(made)`: whether the site's own way of making explains records it inserted."""
	from frappe.model.document import Document

	_guard()
	outer = _held()
	held = outer if outer is not None else []
	at, before = len(held), writes()
	if outer is None:
		frappe.local.flags.caffyne_try = held
	made = []
	inserting = Document.db_insert

	def noted(self, *args, **kwargs):
		if not self.get("parent"):
			made.append((self.doctype, self.name))
		return inserting(self, *args, **kwargs)

	Document.db_insert = noted
	failed = None
	try:
		with together():
			yield made
	except Exception as err:  # noqa: BLE001 - re-raised below unless the guard caused it
		failed = err
	finally:
		Document.db_insert = inserting
		if outer is None:
			frappe.local.flags.caffyne_try = None
	wrote = writes() > before and not (failed is None and made and explained is not None and explained(list(made)))
	if len(held) > at or wrote:
		del held[at:]
		refuse(MadeFrom, what="wrote_or_sent")
	if failed is not None:
		raise failed






# The guard's parts, in installation order.
_PARTS = (
	_jobs_held,
	_requests_held,
	_mail_connections_held,
	_screen_messages_held,
	_connections_held,
	_fence_up,
	_queued_mail_said,
	_statements_watched,
	_commits_held,
	_rollbacks_watched,
	_redis_in_the_request,
	_client_cache_to_redis,
	_site_memos_in_the_request,
	_fires_watched,
	_locks_in_the_request,
	_lru_everywhere,
	_sqlite_guarded,
)




@contextmanager
def read_only():
	"""Runs the block in a read-only transaction. Yields a function saying whether anything was written. Refused when
	the open transaction holds writes."""
	db = frappe.db
	own = getattr(db, "read_only", None)
	if own is not None:
		with own():
			yield lambda: bool(db.transaction_writes)
		return
	waiting = getattr(db.after_commit, "_functions", db.after_commit)
	if db.transaction_writes or len(waiting) or getattr(db, "_disable_transaction_control", 0):
		refuse(Unsettled, what="open_transaction")
	from caffyne_connect.ends import undo

	was = frappe.flags.read_only
	frappe.flags.read_only = True
	try:
		_session(db, True)
		undo()
		yield lambda: bool(db.transaction_writes)
	finally:
		frappe.flags.read_only = was
		_session(db, False)
		undo()


def _session(db, read_only):
	if db.db_type == "mariadb":
		db.sql(f"SET SESSION TRANSACTION {'READ ONLY' if read_only else 'READ WRITE'}")
