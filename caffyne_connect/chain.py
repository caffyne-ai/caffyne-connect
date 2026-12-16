"""The record of Caffyne's calls, sealed row by row so any change to it shows. `verify` says where it breaks."""

import hashlib
import hmac
import json

import frappe

DOCTYPE = "Caffyne Call"
TABLE = "tabCaffyne Call"
UNSEALED = "(seq = 0 or seq is null)"
OWN = ("seq", "prev_hash", "row_hash")
# The anchor: "seq:seal" of the last row the prune removed.
ANCHOR = "caffyne_call_chain_anchor"
LOCK = "caffyne-call-chain"
# How often a seal waiting for the chain asks again.
POLL = 0.005
BATCH = 500
PAGE = 2000
# A row still unsealed this long after it was written is reported.
UNSEALED_SECONDS = 60


def _fields():
	from frappe.model import no_value_fields

	return sorted(f.fieldname for f in frappe.get_meta(DOCTYPE).fields if f.fieldtype not in no_value_fields and f.fieldname not in OWN)


def _key():
	from frappe.utils.password import get_encryption_key

	return hashlib.sha256(b"caffyne-call-chain:" + str(get_encryption_key()).encode()).digest()


def _when(value):
	return frappe.utils.get_datetime(value).strftime("%Y-%m-%d %H:%M:%S.%f")


def digest(row, prev, key, fields):
	"""The seal of a row after the seal before it."""
	body = {f: row.get(f) for f in fields if row.get(f) not in (None, "", 0)}
	body.update({"name": str(row["name"]), "creation": _when(row["creation"]), "seq": int(row["seq"]), "prev": str(prev or "")})
	return hmac.new(key, json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str).encode(), hashlib.sha256).hexdigest()


def _anchor():
	from caffyne_connect.settings import stored

	got = str(stored(ANCHOR) or "")
	seq, _, seal = got.partition(":")
	return (int(seq), seal) if seq.isdigit() else (0, "")


def _columns(fields):
	return ", ".join(f"`{f}`" for f in ["name", "creation", *OWN, *fields])


def _locked():
	cache = frappe.cache()
	return cache.lock(cache.make_key(LOCK), timeout=60, blocking_timeout=10, sleep=POLL)


def seal():
	"""Seals every row not yet sealed, oldest first, and commits."""
	if not frappe.db.has_column(DOCTYPE, "row_hash"):
		return
	lock = _locked()
	if not lock.acquire():
		frappe.logger("caffyne_connect").warning("The record of Caffyne's calls could not be sealed just now")
		return
	try:
		fields = _fields()
		last = frappe.db.sql(f"select seq, row_hash from `{TABLE}` where seq > 0 order by seq desc limit 1")
		seq, prev = (int(last[0][0]), str(last[0][1] or "")) if last else _anchor()
		rows = frappe.db.sql(f"select {_columns(fields)} from `{TABLE}` where {UNSEALED} order by creation, name limit {BATCH}", as_dict=True)
		key = _key()
		for row in rows:
			seq += 1
			row["seq"] = seq
			own = digest(row, prev, key, fields)
			frappe.db.sql(f"update `{TABLE}` set seq = %s, prev_hash = %s, row_hash = %s where name = %s", (seq, prev, own, row["name"]))
			prev = own
		if rows:
			frappe.db.commit()  # nosemgrep: frappe-manual-commit
	finally:
		try:
			lock.release()
		except Exception:  # noqa: BLE001
			pass


def cut(before):
	"""Removes rows written before `before`, keeping the last one removed as the anchor. The caller commits."""
	lock = _locked()
	if not lock.acquire():
		return
	try:
		last = frappe.db.sql(f"select seq, row_hash from `{TABLE}` where seq > 0 and creation < %s order by seq desc limit 1", (before,))
		if last:
			frappe.db.set_global(ANCHOR, f"{int(last[0][0])}:{last[0][1]}")
			frappe.db.sql(f"delete from `{TABLE}` where seq > 0 and seq <= %s", (int(last[0][0]),))
		frappe.db.sql(f"delete from `{TABLE}` where {UNSEALED} and creation < %s", (before,))
	finally:
		try:
			lock.release()
		except Exception:  # noqa: BLE001
			pass


def check():
	"""The chain read whole: {whole, rows, first, last, broken, broken_count, unsealed}."""
	fields = _fields()
	key = _key()
	start, prev = _anchor()
	expect, after = start + 1, start
	broken, rows, last = [], 0, None
	while True:
		page = frappe.db.sql(f"select {_columns(fields)} from `{TABLE}` where seq > %s order by seq limit {PAGE}", (after,), as_dict=True)
		if not page:
			break
		for row in page:
			seq = int(row["seq"])
			if seq != expect:
				broken.append({"seq": expect, "to": seq - 1, "name": "", "why": "removed"})
			elif str(row.get("prev_hash") or "") != prev:
				broken.append({"seq": seq, "name": row["name"], "why": "moved"})
			if digest(row, row.get("prev_hash"), key, fields) != str(row.get("row_hash") or ""):
				broken.append({"seq": seq, "name": row["name"], "why": "changed"})
			prev, expect, last = str(row.get("row_hash") or ""), seq + 1, row
			rows += 1
		after = int(page[-1]["seq"])
	since = frappe.utils.add_to_date(frappe.utils.now_datetime(), seconds=-UNSEALED_SECONDS)
	unsealed = int(frappe.db.sql(f"select count(*) from `{TABLE}` where {UNSEALED} and creation < %s", (since,))[0][0])
	return {
		"whole": not broken and not unsealed,
		"rows": rows,
		"first": start + 1 if rows else None,
		"last": {"seq": int(last["seq"]), "at": str(last["creation"]), "seal": str(last["row_hash"])} if last else None,
		"broken": broken[:20],
		"broken_count": len(broken),
		"unsealed": unsealed,
	}


def head(seen=0):
	"""The latest row, the first row kept, and the seal of row `seen` now, for Caffyne's server."""
	from caffyne_connect import api

	api.from_platform()
	seen = int(seen or 0)
	last = frappe.db.sql(f"select seq, row_hash from `{TABLE}` where seq > 0 order by seq desc limit 1")
	at = frappe.db.sql(f"select row_hash from `{TABLE}` where seq = %s", (seen,)) if seen > 0 else ()
	first = frappe.db.sql(f"select min(seq) from `{TABLE}` where seq > 0")[0][0]
	return {
		"last": {"seq": int(last[0][0]), "seal": str(last[0][1] or "")} if last else None,
		"first": int(first) if first else None,
		"at": {"seq": seen, "seal": str(at[0][0] or "")} if at else None,
	}


@frappe.whitelist(methods=["GET", "POST"])
def verify():
	"""For a System Manager on the site: whether the record of Caffyne's calls is as it was written (check)."""
	frappe.only_for("System Manager")
	return check()
