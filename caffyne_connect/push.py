"""Tells Caffyne at once when something a published routine watches happens on this site. Each watched save writes a
row, sent in order after the commit and tried again until Caffyne has it."""

import json
import time
from datetime import timedelta

import frappe
from caffyne_connect.refusing import Misshapen, refuse

from caffyne_connect import settings, timed
from caffyne_connect.api import from_platform

# What is watched and where to deliver; site-wide, cached.
WATCHED = "caffyne_watched"
CACHE = "caffyne_connect:watched"
TABLE = "__caffyne_outbox"
EVENTS = {"after_insert": "Created", "on_update": "Saved", "on_update_after_submit": "Saved", "on_submit": "Submitted", "on_cancel": "Cancelled", "on_trash": "Deleted"}
# A field's value change.
CHANGES = "on_change"
KEEP_DAYS = 7
BATCH = 200
# How long a process keeps the list it read: one read before a change is never kept for longer.
CACHE_SECONDS = 60


def _watched():
	"""What is watched, read from its row: a request that changed it reads its own change (the site's caches may hold
	what another process read before it), and every other reads it cached."""
	own = frappe.local.flags.get("caffyne_watched_own")
	got = None if own else frappe.cache().get_value(CACHE)
	if got is None:
		try:
			got = json.loads(settings.stored(WATCHED) or "{}")
		except Exception:
			got = {}
		if not own:
			timed.keep(CACHE, got, CACHE_SECONDS)
	return got if isinstance(got, dict) else {}


def forget_watched():
	"""What is watched is read again: by this request from its row from now on, and by every other once this
	transaction commits (a reader in between read the list as it stood before)."""
	frappe.local.flags.caffyne_watched_own = True
	frappe.cache().delete_value(CACHE)
	frappe.db.after_commit.add(lambda: frappe.cache().delete_value(CACHE))


def caffyne_addresses(given_path, own_path):
	"""Where to reach Caffyne for one call, in order: each address Caffyne gave, else its own."""
	given = str(_watched().get("deliver") or "").split()
	return [f"{at}{given_path}" for at in given] or [f"{settings.caffyne()}{own_path}"]


def ensure_table():
	"""Ensures the outbox table: on migrate, and whenever Caffyne sends its list."""
	frappe.db.commit()
	_table()


def _table():
	"""The outbox table."""
	frappe.db.sql(
		f"""create table if not exists `{TABLE}` (
			name varchar(40) not null primary key,
			`key` varchar(120) not null,
			kind varchar(140) not null,
			record varchar(140) not null,
			event varchar(20) not null,
			created {"timestamp(6)" if frappe.db.db_type == "postgres" else "datetime(6)"} not null,
			data text
		)"""
	)


def watch(watched, deliver, dropped_seen=0, beat=""):
	"""Takes Caffyne's complete list of what its routines watch, the delivery address and the beat address. Returns the
	DocTypes listened to and how many rows were dropped."""
	from_platform()
	kinds = json.loads(watched) if isinstance(watched, str) else watched
	if not isinstance(kinds, dict):
		refuse(Misshapen, what="watched")
	ensure_table()
	# One address, or several to try in order.
	frappe.db.set_global(WATCHED, json.dumps({"kinds": kinds, "deliver": " ".join(x.rstrip("/") for x in str(deliver or "").split()), "beat": str(beat or "")}))
	forget_watched()
	frappe.db.commit()
	dropped = int(settings.site_value("caffyne_outbox_dropped") or 0)
	return {"listening": sorted(kinds), "dropped": dropped}


def _plain(v):
	"""A field's value as a plain value to send."""
	return v if v is None or isinstance(v, (str, int, float, bool)) else str(v)


def _changed(doc, field):
	"""A field's value before and after this save; None when new or unchanged."""
	before = doc.get_doc_before_save() if hasattr(doc, "get_doc_before_save") else None
	if before is None:
		return None
	was, now = _plain(before.get(field)), _plain(doc.get(field))
	return None if was == now or (was in (None, "") and now in (None, "")) else (was, now)


LONG = 2000
ROOM = 20000
SKIP = ("Password",)


def _values(doc):
	"""The record's plain values at the moment of the event, sent with it."""
	from frappe.model import no_value_fields, table_fields

	out = {"creation": _plain(doc.get("creation")), "modified": _plain(doc.get("modified")), "docstatus": doc.get("docstatus")}
	size = 0
	for df in doc.meta.fields:
		if df.fieldtype in no_value_fields or df.fieldtype in table_fields or df.fieldtype in SKIP:
			continue
		v = _plain(doc.get(df.fieldname))
		if isinstance(v, str) and len(v) > LONG:
			continue
		size += len(json.dumps(v, default=str)) + len(df.fieldname) + 4
		if size > ROOM:
			break
		out[df.fieldname] = v
	return out


def on_event(doc, method=None):
	"""Document event hook for every DocType: one outbox row per matching trigger of a watched DocType."""
	try:
		w = _watched()
		todo = ((w.get("kinds") or {}).get(doc.doctype)) if w else None
		if not todo:
			return
		event = EVENTS.get(method or "")
		at, now = time.time(), frappe.utils.now_datetime()
		said = {"at": at, "on": str(now), "by": str(frappe.flags.get("caffyne_run") or "")}
		try:
			said["values"] = json.dumps(_values(doc), default=str)
		except Exception:
			pass
		rows = []
		made = method == CHANGES and doc.get_doc_before_save() is None and not doc.flags.get("_caffyne_made") and bool(doc.creation) and str(doc.creation) == str(doc.modified)
		if made:
			doc.flags._caffyne_made = True
		for x in todo:
			names = x.get("events") or []
			if event in names:
				rows.append((str(x.get("key")), event, said))
			elif method == CHANGES and "A field changes" in names and x.get("field") and made:
				# The first value, to compare a later change with.
				rows.append((str(x.get("key")), "A field changes", {**said, "field": x["field"], "after": _plain(doc.get(x["field"])), "made": True}))
			elif method == CHANGES and "A field changes" in names and x.get("field"):
				moved = _changed(doc, x["field"])
				# One row per change.
				before = doc.get_doc_before_save()
				once = (str(x.get("key")), x["field"], json.dumps(moved, default=str))
				heard = getattr(before, "_caffyne_heard", None)
				if heard is None and before is not None:
					heard = set()
					before._caffyne_heard = heard
				if moved is not None and once not in heard:
					heard.add(once)
					rows.append((str(x.get("key")), "A field changes", {**said, "field": x["field"], "before": moved[0], "after": moved[1]}))
		if not rows:
			return
		_write([(k, doc.doctype, doc.name, ev, data) for k, ev, data in rows], now)
	except Exception:
		frappe.log_error(title="Caffyne could not note a change")


def _write(rows, now):
	"""Inserts rows into the outbox and queues their delivery for after the commit."""
	for k, kind, record, ev, data in rows:
		frappe.db.sql(f"insert into `{TABLE}` (name, `key`, kind, record, event, created, data) values (%s, %s, %s, %s, %s, %s, %s)", (frappe.generate_hash(length=20), k, kind, record, ev, now, json.dumps(data, default=str)))
	frappe.enqueue("caffyne_connect.push.deliver", queue="short", enqueue_after_commit=True, deduplicate=True, job_id="caffyne-outbox")


def tell(key, kind, record, event, data):
	"""Reports an event that is not a record save (a background job's progress) to Caffyne, like a save's rows. Errors
	are logged and suppressed."""
	try:
		if not key or not _watched().get("deliver"):
			return False
		now = frappe.utils.now_datetime()
		_write([(str(key), str(kind), str(record), str(event), {"at": time.time(), "on": str(now), **data})], now)
		return True
	except Exception:
		frappe.log_error(title="Caffyne could not be told of a background job")
		return False


def deliver():
	"""Sends the outbox in order, one sender at a time."""
	from frappe.utils.synchronization import LockTimeoutError, filelock

	try:
		with filelock("caffyne_outbox", timeout=1):
			while _deliver():
				pass
	except LockTimeoutError:
		return


def _sealed(r):
	"""The body as sent, and its seal."""
	import hashlib
	import hmac

	raw = json.dumps(_body(r), separators=(",", ":"), default=str).encode()
	mac = hmac.new(settings.key_for("push").encode(), b"v1." + str(r["key"]).encode() + b"." + raw, hashlib.sha256).hexdigest()
	return raw, "v1=" + mac


def _deliver():
	"""One delivery pass, in order; returns True when another pass is due."""
	import requests

	w = _watched()
	base = str(w.get("deliver") or "")
	if not base:
		return False
	ensure_table()
	old = frappe.utils.now_datetime() - timedelta(days=KEEP_DAYS)
	gone = frappe.db.sql(f"select count(*) from `{TABLE}` where created < %s", (old,))[0][0]
	if gone:
		frappe.db.sql(f"delete from `{TABLE}` where created < %s", (old,))
		frappe.db.set_global("caffyne_outbox_dropped", int(settings.site_value("caffyne_outbox_dropped") or 0) + int(gone))
		frappe.db.commit()
	rows = frappe.db.sql(f"select name, `key`, kind, record, event, data from `{TABLE}` order by created, name limit {BATCH}", as_dict=True)
	try:
		ready = [(r, *_sealed(r)) for r in rows]
	except Exception:
		return False
	frappe.db.commit()
	for r, raw, sealed in ready:
		got = None
		for at in base.split():
			try:
				got = requests.post(f"{at}/v1/in", headers={"Authorization": f"Bearer {r['key']}", "Content-Type": "application/json", "Idempotency-Key": r["name"], "X-Caffyne-Seal": sealed}, data=raw, timeout=120)
				break
			except requests.exceptions.ConnectionError:
				continue
			except Exception:
				return False
		if got is None:
			return False
		if got.status_code >= 300:
			if 400 <= got.status_code < 500 and got.status_code not in (408, 429):
				# Refused by Caffyne: the row is dropped.
				frappe.db.sql(f"delete from `{TABLE}` where name=%s", (r["name"],))
				frappe.db.commit()
				continue
			return False
		frappe.db.sql(f"delete from `{TABLE}` where name=%s", (r["name"],))
		frappe.db.commit()
	return bool(rows)


def _body(r):
	try:
		data = json.loads(r.get("data") or "{}")
	except ValueError:
		data = {}
	return {**(data if isinstance(data, dict) else {}), "kind": r["kind"], "record": r["record"], "event": r["event"], "id": r["name"]}


BEAT = "Beat"


def beat():
	"""Every minute: one beat row behind every event before it. Only the newest beat waits."""
	try:
		w = _watched()
		key = str(w.get("beat") or "")
		if not key or not w.get("deliver"):
			return
		ensure_table()
		now = frappe.utils.now_datetime()
		frappe.db.sql(f"delete from `{TABLE}` where `key`=%s", (key,))
		frappe.db.sql(
			f"insert into `{TABLE}` (name, `key`, kind, record, event, created, data) values (%s, %s, %s, %s, %s, %s, %s)",
			(frappe.generate_hash(length=20), key, "", "", BEAT, now, json.dumps({"at": time.time(), "on": str(now), "every": _every()})),
		)
		frappe.db.commit()  # nosemgrep: frappe-manual-commit
		deliver()
	except Exception:
		frappe.log_error(title="Caffyne could not be told this site is alive")


def _every():
	"""How often this site's scheduler beats, in seconds."""
	try:
		from frappe.utils.scheduler import get_scheduler_tick

		return max(60, int(get_scheduler_tick()))
	except Exception:
		return 240


def retry():
	"""Retries delivery only while the outbox holds rows."""
	try:
		if not _watched().get("deliver"):
			return
		ensure_table()
		if frappe.db.sql(f"select 1 from `{TABLE}` limit 1"):
			deliver()
	except Exception:
		frappe.log_error(title="Caffyne could not be told of a change")
