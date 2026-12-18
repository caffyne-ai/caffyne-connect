"""Commands run on the site as the person, many in one call.

A batch of reads runs in one read-only transaction. A batch with any write runs all or none in one transaction, through
the one write path (act.records): the person's approval level, the card's yes, the routine's grant, each
record's form and workflow, and the record of what was done through Caffyne. Answers are data: values, the site's own
messages as given, and for a refusal the exception's kind, its cause and which command it was.

A command's value may be {"from": i, "path": [...]}: the answer of command i (0-based, earlier in the batch), followed
along the path (keys, list places, and "*" for every item of a list); or {"from": i, "column": c}: the distinct values
of column c of a list's answer. {"first": [value, ...]} is the first of its values that is set, references among them
that name nothing passed over. A list with keep false answers only how many rows, {keys, rows, cut?}; later commands
still name its rows."""

import inspect
import json
import time

import frappe

from caffyne_connect import timed
from caffyne_connect.api import door, from_server, idempotency_key, opened
from caffyne_connect.refusing import MadeFrom, Misshapen, NotAllowed, RoutineBound, TryBound, Unknown, Unsaid, Unsettled, refuse

# 4: the `stamp` read (what a kind's definition as the person's desk loads it depends on).
# 5: a routine's grant acts as its person alone; a read for one of its readers says `held_by` (what both may read).
# 6: the `boot` read (what a profile of the site is made from, the desk's own boot for the person).
# 7: a `get` gives each table's first page and how many rows it has (`__tables`); the `rows` read gives the others.
VERSION = 7

READS = ("get", "rows", "list", "count", "meta", "report", "code", "job", "rights", "deleted", "new", "mapped", "transitions", "links", "came_from", "picture", "address", "definitions", "stamp", "printable", "sheet", "template", "imported", "most_kept", "modules", "desk", "sizes", "file", "attachment", "mail_preview", "named", "named_whole", "boot")
WRITES = ("make", "change", "submit", "cancel", "delete", "move", "rename", "comment", "tag", "assign", "share", "follow", "attach")
# Writes that commit on their own: each is the only command of its batch, once per key.
ALONE = ("mail", "keep_sheet", "import", "file_opened")
# `call` is a read when the method is marked read-only, otherwise a write.
COMMANDS = (*READS, *WRITES, *ALONE, "call")

MOST_COMMANDS = 50
MOST_IN_BACKGROUND = 500
MOST_ROWS = 20000
MOST_BYTES = 5_000_000
# A record's table is given a page at a time, as a list is: a table of any size never makes its record too large to read.
TABLE_PAGE = 100
MOST_TABLE_PAGE = 1000
# A batch of reads stops taking new commands after this long; each query is also bounded (ask.SECONDS).
SECONDS = 20


class Refused(frappe.ValidationError):
	"""A batch the site would not run. What was refused, and why, is in the answer's `kernel`."""


class NotARead(frappe.ValidationError):
	"""A call asked as a read of a method that is not marked read-only, or that wrote. facts: {method, wrote?}."""


class _Waits(Exception):
	def __init__(self, at):
		super().__init__(at)
		self.at = at


@opened
def run(commands=None, agreed=None, files=None, background=0, check=0, preview=0, tell="", run="", user=""):
	"""Runs a batch of commands as the person. Reads: one read-only transaction. Writes: all or none, held to the
	approval level (`upto`) and the card's yes (`agreed`, [{at, shown?}] by 0-based place). background: a write batch
	as the site's job ({job}; ask with {"do": "job"}, which can wait for its end). check: whether the batch with this
	Idempotency-Key went.
	preview: a routine's Try, rolled back."""
	from caffyne_connect import kept

	started = time.monotonic()
	if int(check or 0):
		door(user, reading=True)
		return {"kernel": VERSION, "check": kept.done(idempotency_key())}
	commands = _commands(commands, bool(int(background or 0)))
	if not any(_writes(c) for c in commands):
		door(user, reading=True)
		return _read_batch(commands, started)
	trying = bool(int(preview or 0))
	if trying and not from_server():
		refuse(RoutineBound, what="try_only")
	if any(c["do"] in ALONE for c in commands):
		if trying and commands[0]["do"] == "mail":
			refuse(TryBound, what="send")
		door(user, run="" if trying else run)
		return _alone(commands, started, trying)
	door(user, run="" if trying else run)
	from caffyne_connect.routine import held_if_routine

	held_if_routine(trying)
	return _write_batch(commands, agreed, files, int(background or 0), tell, trying, started)


def _commands(commands, background):
	commands = frappe.parse_json(commands) if isinstance(commands, str) else commands
	most = MOST_IN_BACKGROUND if background else MOST_COMMANDS
	if not isinstance(commands, list) or not commands or not all(isinstance(c, dict) for c in commands):
		refuse(Misshapen, what="commands")
	if len(commands) > most:
		refuse(Misshapen, what="commands", most=most, given=len(commands))
	for at, c in enumerate(commands):
		if c.get("do") not in COMMANDS:
			refuse(Unsaid, needs="do", at=at, one_of=list(COMMANDS))
		if c["do"] in ALONE and len(commands) > 1:
			refuse(Misshapen, what="alone", at=at, do=c["do"])
		for v in _refs(c):
			if not isinstance(v.get("from"), int) or isinstance(v.get("from"), bool) or not 0 <= v["from"] < at:
				refuse(Misshapen, what="reference", at=at, names=v.get("from"))
	return commands


def _writes(command):
	if command["do"] in WRITES or command["do"] in ALONE:
		return True
	if command["do"] == "call":
		from caffyne_connect import act

		return not (int(command.get("read") or 0) or (not command.get("doctype") and act.reads(command.get("method"))))
	return False


# ---- references ----


def _is_ref(v):
	return isinstance(v, dict) and "from" in v and set(v) <= {"from", "path", "column"}


def _refs(value):
	if _is_ref(value):
		yield value
	elif isinstance(value, dict):
		for v in value.values():
			yield from _refs(v)
	elif isinstance(value, list):
		for v in value:
			yield from _refs(v)


NOTHING = "\x00nothing"


def _is_first(v):
	return isinstance(v, dict) and set(v) == {"first"} and isinstance(v["first"], list)


def resolved(value, answer_of):
	"""value with each reference replaced by what it names. answer_of(i): command i's answer, or raises _Waits(i)."""
	if _is_first(value):
		for v in value["first"]:
			try:
				got = resolved(v, answer_of)
			except (_Waits, frappe.ValidationError):
				continue
			if got not in (None, "", [], {}, [NOTHING]):
				return got
		return None
	if _is_ref(value):
		got = answer_of(value["from"])
		if "column" in value:
			# A list read kind by kind (`each`) names the values of every kind's rows.
			lists = (got.get("each") if "each" in got else [got]) if isinstance(got, dict) else []
			lists = [one for one in lists if isinstance(one, dict) and one.get("values")]
			if not lists:
				# A list that found nothing names nothing (the site's list gives no keys with no rows).
				return [NOTHING]
			found = []
			for one in lists:
				keys = one.get("keys")
				if not isinstance(keys, list) or value["column"] not in keys:
					refuse(Unknown, what="column", at=value["from"], name=value["column"])
				at = keys.index(value["column"])
				found += [row[at] for row in one["values"] if row[at] is not None]
			return list(dict.fromkeys(found)) or [NOTHING]
		return _followed(got, value.get("path") or [], value["from"])
	if isinstance(value, dict):
		return {k: resolved(v, answer_of) for k, v in value.items()}
	if isinstance(value, list):
		return [resolved(v, answer_of) for v in value]
	return value


def _followed(got, path, at):
	path = [path] if isinstance(path, (str, int)) else path
	for i, step in enumerate(path):
		if step == "*":
			if not isinstance(got, list):
				refuse(Unknown, what="answer_list", at=at, path=path[:i])
			return [_followed(item, path[i + 1 :], at) for item in got]
		try:
			got = got[step]
		except (KeyError, IndexError, TypeError):
			refuse(Unknown, what="answer_path", at=at, path=path[: i + 1])
	return got


# ---- answers as data ----


def messages():
	"""The site's own messages so far in this command, as it gave them."""
	out = []
	for m in frappe.local.message_log or []:
		try:
			m = json.loads(m) if isinstance(m, str) else m
		except ValueError:
			pass
		said = m.get("message") if isinstance(m, dict) else m
		if said:
			out.append({"message": str(said), **({"title": str(m["title"])} if isinstance(m, dict) and m.get("title") else {}), **({"indicator": str(m["indicator"])} if isinstance(m, dict) and m.get("indicator") else {}),
				**({"alert": 1} if isinstance(m, dict) and m.get("alert") else {})})
	return out


def error(err, said=None):
	"""An exception as data: its kind, its cause, its message, the site's messages, where a fault in one of the site's
	own apps was raised, and its facts: those of a refusal of its own kind, beside what any refusal shows
	(routine.refused)."""
	from caffyne_connect.api import broke_in, refusal_cause
	from caffyne_connect.routine import refused

	where = broke_in(err)
	return {
		"kind": type(err).__name__,
		"cause": refusal_cause(err),
		"message": str(err),
		"messages": messages() if said is None else said,
		"status": int(getattr(err, "http_status_code", 500) or 500),
		**({"where": where} if where else {}),
		"facts": {**refused(err), **(err.facts if isinstance(getattr(err, "facts", None), dict) else {})},
	}


class _Sized:
	"""Keeps the answer under MOST_BYTES, saying which results were left out."""

	def __init__(self):
		self.used = 0
		self.over = []

	def fit(self, at, value):
		size = len(json.dumps(value, default=str))
		if self.used + size > MOST_BYTES:
			self.over.append(at)
			return {"ok": False, "error": {"kind": "TooLarge", "cause": "bound", "message": f"{size} bytes", "messages": [], "status": 413}}
		self.used += size
		return value


def _limits():
	return {"commands": MOST_COMMANDS, "in_background": MOST_IN_BACKGROUND, "rows": MOST_ROWS, "bytes": MOST_BYTES, "seconds": SECONDS}


# ---- reads ----


def _read_batch(commands, started):
	from caffyne_connect.ask import _time_limit, primary
	from caffyne_connect.transaction import read_only

	results, sized, late, unsent = [], _Sized(), [], {}

	def answer_of(i):
		r = results[i]
		if not r.get("ok"):
			raise _Waits(i)
		return unsent.get(i, r["value"])

	with primary(), _time_limit(), read_only() as wrote:
		for at, c in enumerate(commands):
			if time.monotonic() - started > SECONDS:
				late.append(at)
				results.append({"ok": False, "error": {"kind": "OverTime", "cause": "bound", "message": f"{SECONDS} s", "messages": [], "status": 408}})
				continue
			frappe.local.message_log = []
			try:
				asked = resolved(c, answer_of)
				value = held_by(asked) if asked.get("held_by") else read(asked)
				if c["do"] == "list" and c.get("keep") is False:
					unsent[at] = value
					lists = value.get("each") or [value]
					value = {"keys": next((one["keys"] for one in lists if one.get("keys")), []), "rows": sum(len(one.get("values") or []) for one in lists),
						**({"cut": True} if any(one.get("cut") for one in lists) else {}), **({"across": value["across"]} if "across" in value else {})}
				results.append(sized.fit(at, {"ok": True, "value": value, **({"messages": m} if (m := messages()) else {})}))
			except _Waits as w:
				results.append({"ok": False, "waits_on": w.at})
			except Exception as err:  # noqa: BLE001 - one read refused: the others still answer
				results.append({"ok": False, "error": error(err)})
		if wrote():
			refuse(Unsettled, what="read_wrote")
	frappe.local.message_log = []
	return {"kernel": VERSION, "results": results, "ms": round((time.monotonic() - started) * 1000), "limits": _limits(),
		**({"over_time": late} if late else {}), **({"too_large": sized.over} if sized.over else {})}


def read(c):
	"""One read command, as the person, with its references already resolved."""
	do = c["do"]
	if do == "get":
		# Loaded once, as frappe.client.get loads it: what the form loads beside it is read before the fields above
		# the person's level are taken off.
		held = frappe.get_doc(_needs(c, "doctype"), _needs(c, "name"))
		held.check_permission("read")
		beside = {"__" + part: made(held) for part, made in (("docinfo", _docinfo), ("connections", _connections), ("open_for", _open_for), ("print", _print_options), ("print_seen", _print_seen)) if int(c.get(part) or 0)}
		if isinstance(c.get("may"), list):
			beside["__may"] = {p: bool(held.has_permission(p)) for p in c["may"] if p in PERMISSIONS}
		if int(c.get("mails") or 0):
			beside["__mails"] = _mails(held, c.get("open"))
		held.apply_fieldlevel_read_permissions()
		if int(c.get("currencies") or 0):
			from caffyne_connect.routine import _currencies

			beside["__currencies"] = _currencies(held)
		fields = c.get("fields")
		doc = {k: held.get(k) for k in fields if held.get(k) is not None} if isinstance(fields, list) else held.as_dict()
		# Each table as its first page, with how many rows it holds where that is more (`__tables`); the rest by `rows`.
		page = _table_page(c.get("rows"))
		cut = {}
		for df in held.meta.get_table_fields():
			rows = doc.get(df.fieldname)
			if isinstance(rows, list) and len(rows) > page:
				cut[df.fieldname] = len(rows)
				doc[df.fieldname] = rows[:page]
		if cut:
			beside["__tables"] = cut
		if int(c.get("onload") or 0):
			doc["__onload"] = _onload(c["doctype"], c["name"])
		return {**doc, **beside}
	if do == "rows":
		# A page of one of a record's tables, read as the record is (its rights, the person's levels): rows from start
		# (0 the first), and how many the table holds.
		held = frappe.get_doc(_needs(c, "doctype"), _needs(c, "name"))
		held.check_permission("read")
		held.apply_fieldlevel_read_permissions()
		table = _needs(c, "table")
		if table not in [df.fieldname for df in held.meta.get_table_fields()]:
			refuse(Unknown, what="table", name=table, doctype=c["doctype"])
		rows = held.get(table) or []
		start = max(0, int(c.get("start") or 0))
		return {"rows": [r.as_dict() for r in rows[start : start + _table_page(c.get("limit"))]], "count": len(rows), "start": start}
	if do == "list":
		from caffyne_connect import listing

		return listing.listed(c, MOST_ROWS)
	if do == "named":
		from caffyne_connect import listing

		return listing.named(c, MOST_ROWS)
	if do == "named_whole":
		from caffyne_connect import listing

		return listing.named_whole(c, MOST_ROWS)
	if do == "count":
		from caffyne_connect.api import _counted

		return _counted(_needs(c, "doctype"), c.get("filters") or {}, frappe.session.user)
	if do == "meta":
		doctype = _needs(c, "doctype")
		holders = _holders(doctype)
		if not (frappe.has_permission(doctype, "read") or frappe.has_permission(doctype, "create") or holders):
			refuse(NotAllowed, right="read", doctype=doctype)
		meta = frappe.get_meta(doctype)
		keys, field_keys = c.get("keys"), c.get("field_keys")
		if isinstance(keys, list):
			out = {k: meta.get(k) for k in keys if k not in MADE_PARTS}
			if "fields" in keys and not isinstance(field_keys, list):
				out["fields"] = [df.as_dict(no_nulls=True) for df in meta.fields]
			# Whether its records decide who may do what (rights.governs).
			if "governs_access" in keys:
				from caffyne_connect.rights import governs

				out["governs_access"] = governs(doctype)
			# The pair of fields its calendar keeps a time in (_calendar).
			if "calendar" in keys:
				out["calendar"] = _calendar(doctype)
		else:
			out = meta.as_dict(no_nulls=True)
		if isinstance(field_keys, list) and (not isinstance(keys, list) or "fields" in keys):
			out["fields"] = [{k: df.get(k) for k in field_keys if df.get(k) not in (None, "")} for df in meta.fields]
		if isinstance(c.get("fieldnames"), list) and isinstance(out.get("fields"), list):
			named = {str(f) for f in c["fieldnames"]}
			out["fields"] = [f for f in out["fields"] if f.get("fieldname") in named]
		if int(c.get("holders") or 0):
			out["holders"] = holders
		if int(c.get("workflow") or 0):
			out["workflow"] = _workflow(doctype)
		if c.get("children"):
			wanted = c["children"] if isinstance(c["children"], list) else None
			out["children"] = {df.options: _child(df.options, doctype, field_keys, c.get("child_keys")) for df in meta.get_table_fields() if wanted is None or df.options in wanted}
		if int(c.get("signature") or 0):
			out["signature"] = _form_signature(doctype)
		if int(c.get("code") or 0):
			out["code"] = _kind_code(doctype, c.get("unless"))
		if int(c.get("permitted") or 0):
			out["permitted"] = bool(meta.get_permissions())
		if int(c.get("levels") or 0):
			out["levels"] = sorted(set(meta.get_permlevel_access("read") or []) | {0})
		if int(c.get("status_map") or 0):
			out["status_map"] = _status_map(doctype)
		if int(c.get("write_levels") or 0):
			out["write_levels"] = sorted(set(meta.get_permlevel_access("write", user=frappe.session.user) or []) | {0})
		if int(c.get("role_permissions") or 0):
			out["role_permissions"] = _role_permissions(meta)
		if int(c.get("dashboard") or 0):
			out["dashboard"] = _dashboard(meta)
		if int(c.get("restricted") or 0):
			out["restricted"] = _restricted(meta)
		if int(c.get("fills") or 0):
			from caffyne_connect.act import fill_ways

			out["fills"] = fill_ways(doctype)
		return {k: out.get(k) for k in keys} if isinstance(keys, list) else out
	if do == "report":
		from frappe.desk.query_report import run as run_report

		from caffyne_connect import clock, grants

		name = _needs(c, "report_name")
		grants.runs(name)
		filters = c.get("filters") or {}
		if not isinstance(filters, dict):
			refuse(Misshapen, what="report_filters")
		with clock.moment(c.get("now")), grants.reading_report(name):
			return run_report(name, filters=filters, ignore_prepared_report=True, are_default_filters=False) or {}
	if do == "code":
		from caffyne_connect import site_code

		return site_code.read(_needs(c, "what"), **{k: v for k, v in c.items() if k not in ("do", "what") and k in site_code.TAKES})
	if do == "job":
		from caffyne_connect import act

		return act.job_stop(_needs(c, "job")) if int(c.get("stop") or 0) else act.job(_needs(c, "job"), c.get("wait") or 0, c.get("seen"))
	if do == "call":
		from caffyne_connect import act

		own = own_method(_needs(c, "method"))
		if own is not None:
			return own_run(own, c.get("args"), reading=True)
		got = act.read(c["method"], c.get("args"))
		if got.get("asks"):
			refuse(NotARead, method=c["method"])
		return got["result"]
	if do == "rights":
		return _rights(c)
	if do == "deleted":
		return _deleted(_needs(c, "doctype"), _needs(c, "since"))
	if do in ("file", "attachment"):
		from caffyne_connect import routine

		if do == "file":
			return routine.file(_needs(c, "file"), int(c.get("most") or 0))
		return routine.attachment(_needs(c, "doctype"), _needs(c, "name"), c.get("kind") or "pdf", c.get("print_format") or "", letterhead=c.get("letterhead") or "")
	if do == "new":
		return _new(_needs(c, "doctype"))
	if do == "mapped":
		return _mapped(_needs(c, "doctype"), c.get("method"), c.get("sources"), c.get("source_doctype"), c.get("rows"))
	if do == "transitions":
		return _transitions(_needs(c, "doctype"), _needs(c, "name"))
	if do == "definitions":
		return _definitions(c.get("unless"))
	if do == "stamp":
		return {"stamp": _definitions_stamp()}
	if do == "boot":
		return _boot(c.get("unless"))
	if do == "printable":
		return _printable(_needs(c, "doctype"), c.get("names") or [])
	if do == "sizes":
		return _sizes(c.get("doctypes") or [], int(c.get("over") or 0))
	if do == "links":
		among = c.get("among")
		return _links_among(c["doctype"], among, bool(int(c.get("tables") or 0))) if isinstance(among, list) else _links(_needs(c, "doctype"))
	if do == "came_from":
		from caffyne_connect.records import came_from

		return came_from(_needs(c, "doctype"))
	if do == "desk":
		return _desk(_needs(c, "method"), c.get("args"))
	if do == "picture":
		from caffyne_connect import mail

		return mail.picture(_needs(c, "url"))
	if do == "address":
		from caffyne_connect import mail

		return mail.address_shown(_needs(c, "name"))
	if do == "mail_preview":
		from caffyne_connect import mail

		return mail.preview(_needs(c, "notification"), _needs(c, "doctype"), c.get("name") or None, c.get("values"))
	if do in ("sheet", "template", "imported", "most_kept", "modules"):
		from caffyne_connect import lists

		if do == "sheet":
			return lists.sheet(_needs(c, "doctype"), _needs(c, "file"))
		if do == "template":
			return lists.template(_needs(c, "doctype"), c.get("fields"), c.get("type") or "Excel")
		if do == "imported":
			return lists.imported(_needs(c, "run"))
		return lists.most_kept() if do == "most_kept" else lists.modules()
	refuse(Unknown, what="read", name=do)


def own_method(method):
	"""One of the connector's own methods by its path; None for any other."""
	if not str(method or "").startswith("caffyne_connect."):
		return None
	try:
		fn = frappe.get_attr(str(method))
	except Exception:  # noqa: BLE001 - not one of the connector's: called as any other method
		return None
	return fn if getattr(fn, "caffyne_method", False) else None


def own_run(fn, args, reading=False):
	"""Runs one of the connector's own methods as the person the batch acts for."""
	args = frappe.parse_json(args) if isinstance(args, str) else (args or {})
	takes = inspect.signature(fn).parameters
	if from_server() and "user" not in takes:
		refuse(RoutineBound, what="own_page")
	given = {k: v for k, v in args.items() if k in takes or any(p.kind is p.VAR_KEYWORD for p in takes.values())}
	if "user" in takes:
		given["user"] = frappe.session.user
	run = frappe.flags.get("caffyne_run")
	if "run" in takes and run and not given.get("run"):
		given["run"] = run
	if "key" in takes and not given.get("key"):
		given["key"] = idempotency_key()
	if not reading:
		from caffyne_connect.routine import _as

		_as(frappe.session.user, run=run or "")
	return fn(**given)


# The parts of a kind's meta the kernel makes, rather than reads off its definition.
MADE_PARTS = ("fields", "holders", "workflow", "children", "levels", "status_map", "signature", "permitted", "code", "write_levels", "role_permissions", "dashboard", "restricted", "fills")

PERMISSIONS = ("read", "select", "write", "create", "delete", "submit", "cancel", "amend", "print", "email", "report", "import", "export", "share")
# Frappe's own reads the desk calls that Frappe does not mark read-only, run as the desk calls them.
DESK_READS = (
	"frappe.desk.search.search_link",
	"frappe.desk.search.get_names_for_mentions",
	"frappe.client.get_value",
	"frappe.client.get_count",
	"frappe.desk.form.linked_with.get_submitted_linked_docs",
	"frappe.desk.query_report.get_script",
	"frappe.desk.form.linked_with.get_linked_doctypes",
	# Each person's name and picture, as the desk shows who is viewing a record.
	"frappe.desk.form.load.get_user_info_for_viewers",
)


def _desk(method, args):
	"""One of the desk's own reads (DESK_READS) with the arguments it takes of those given."""
	if method not in DESK_READS:
		refuse(Unknown, what="desk_read", name=method, among=list(DESK_READS))
	fn = frappe.get_attr(method)
	given = frappe.parse_json(args) if isinstance(args, str) else (args or {})
	takes = inspect.signature(fn).parameters
	return fn(**{k: v for k, v in given.items() if k in takes and k != "debug"})


# The reads a routine may make for one of its readers (held_by), and how each is narrowed to what both may read.
HELD_BY = ("rights", "meta", "list", "get", "report", "attachment")


def held_by(c):
	"""A read for one of a routine's readers, made as the routine's person: what both may read. The reader's rights only
	narrow it (asked inside this call, never returned whole), so a role others hold never widens a routine's reads."""
	from caffyne_connect import grants

	if c["do"] not in HELD_BY:
		refuse(Misshapen, what="held_by", do=c["do"], among=list(HELD_BY))
	user = grants.reader(c.get("held_by"))
	asked = {k: v for k, v in c.items() if k != "held_by"}
	if c["do"] == "attachment":
		from caffyne_connect import routine

		with grants.as_reader(user):
			levels = routine.levels_of(asked["doctype"], asked["name"])
		return routine.attachment(_needs(asked, "doctype"), _needs(asked, "name"), asked.get("kind") or "pdf", asked.get("print_format") or "", levels, asked.get("letterhead") or "")
	own = read(asked)
	with grants.as_reader(user):
		theirs = read(asked)
	return _both(c["do"], own, theirs)


def _both(do, own, theirs):
	"""What two answers of one read both hold: the reader's, kept to what the routine's person read."""
	if do == "rights":
		mine = own.get("kinds") or {}
		return {"kinds": {d: {p: bool(v and (mine.get(d) or {}).get(p)) for p, v in ps.items()} for d, ps in (theirs.get("kinds") or {}).items()}}
	if do == "meta":
		out = dict(own)
		for part in ("levels", "write_levels"):
			if part in own:
				out[part] = sorted(set(own[part]) & set(theirs.get(part) or [0]))
		return out
	if do == "get":
		return {k: v for k, v in own.items() if k in theirs and theirs[k] == v}
	if do == "list":
		if not (isinstance(own, dict) and isinstance(theirs, dict) and isinstance(own.get("values"), list) and own.get("keys") == theirs.get("keys")):
			refuse(Misshapen, what="held_by_list")
		held = {json.dumps(r, default=str) for r in theirs.get("values") or []}
		return {**own, "values": [r for r in own["values"] if json.dumps(r, default=str) in held]}
	# A report: the reader's rows the person's own run holds too, on the reader's columns.
	keys = _report_keys(theirs.get("columns") or [])
	mine = {_report_row(r, _report_keys(own.get("columns") or []), keys) for r in own.get("result") or []}
	return {**theirs, "result": [r for r in theirs.get("result") or [] if _report_row(r, keys, keys) in mine]}


def _report_keys(columns):
	"""Each column of a report's answer by its key: its fieldname, else its label (a "Label:Type" column's first part)."""
	out = []
	for c in columns:
		if isinstance(c, dict):
			out.append(str(c.get("fieldname") or c.get("label") or ""))
		else:
			out.append(str(c).split(":", 1)[0])
	return out


def _report_row(row, keys, wanted):
	"""A report row's values on the columns wanted, as one comparable whole."""
	got = dict(row) if isinstance(row, dict) else dict(zip(keys, row if isinstance(row, (list, tuple)) else [], strict=False))
	return json.dumps([got.get(k) for k in wanted], default=str)


def _rights(c):
	"""The person as the desk boots them: roles, language, defaults, what they may read, their User Permissions, and
	what they may do on each DocType asked. defaults: the keys whose user and global default are asked. messages: the
	translations of their language, with their stamp, left out when it is one of `unless`. boot: the parts of the desk's boot for them named. keys: only these parts."""
	from frappe import translate
	from frappe.core.doctype.user_permission.user_permission import get_user_permissions

	user = frappe.session.user
	keys = [str(k) for k in c.get("defaults") or []][:50]
	kinds = [str(d) for d in c.get("doctypes") or []][:200]
	out = {
		"user": user,
		"frappe": frappe.__version__,
		"roles": frappe.get_roles(),
		"lang": translate.get_user_lang(user) or "en",
		"can_read": list(frappe.get_user().get_can_read()),
		"now": str(frappe.utils.now_datetime()),
		"follow_notify": int(frappe.db.get_value("User", user, "document_follow_notify") or 0),
		"connector": _connector_version(),
		"site": _stamped("site"),
		"routines_make": _routines_make(),
		"user_permissions": get_user_permissions(user) or {},
		"defaults": {
			"all": frappe.defaults.get_defaults() or {},
			"user": {k: frappe.defaults.get_user_default(k) for k in keys},
			"global": {k: frappe.defaults.get_global_default(k) for k in keys},
		},
		"kinds": {d: {p: bool(frappe.has_permission(d, p)) for p in PERMISSIONS} for d in kinds if frappe.db.exists("DocType", d)},
	}
	if int(c.get("messages") or 0):
		out["messages_stamp"] = _stamped(out["lang"], frappe.utils.get_build_version(), *frappe.db.sql("select max(modified), count(*) from `tabTranslation`")[0])
		if out["messages_stamp"] not in (c.get("unless") or []):
			out["messages"] = translate.get_all_translations(out["lang"]) or {}
	if c.get("boot"):
		out["boot"] = _booted([str(k) for k in c["boot"]] if isinstance(c["boot"], list) else [str(c["boot"])])
	keys = c.get("keys")
	return {k: out.get(k) for k in keys} if isinstance(keys, list) else out


def _connector_version():
	from caffyne_connect import __version__

	return __version__


def _routines_make():
	"""Whether the site lets routines make records (its Caffyne page)."""
	from caffyne_connect import settings

	return bool(settings.routines_make_records())


def _booted(keys):
	"""These parts of the desk's own boot for the person (frappe.boot.get_bootinfo), as data."""
	from frappe.boot import get_bootinfo

	booted = get_bootinfo()
	return frappe.parse_json(frappe.as_json({k: booted.get(k) for k in keys}))


def _deleted(doctype, since):
	"""Records of a DocType deleted since a time, as they were, each only if the person could read it, with only the
	fields at their levels: [{name, at, values}]."""
	if not frappe.has_permission(doctype, "read"):
		refuse(NotAllowed, right="read", doctype=doctype)
	meta = frappe.get_meta(doctype)
	levels = set(meta.get_permlevel_access("read", user=frappe.session.user) or [0])
	if not frappe.has_permission("Deleted Document", "read"):
		refuse(NotAllowed, right="read", doctype="Deleted Document")
	found = frappe.get_list("Deleted Document", filters={"deleted_doctype": doctype, "creation": [">=", since]}, fields=["deleted_name", "data", "creation"], order_by="creation asc", limit_page_length=200)
	out = []
	for d in found:
		try:
			data = json.loads(d.data or "{}")
			was = frappe.get_doc({**data, "doctype": doctype})
		except Exception:  # noqa: BLE001 - stored data that cannot be loaded is left out
			continue
		if not frappe.has_permission(doctype, "read", doc=was, user=frappe.session.user):
			continue
		values = {}
		for k, v in data.items():
			df = meta.get_field(k)
			if isinstance(v, (list, dict)) or (df is not None and int(df.permlevel or 0) not in levels):
				continue
			values[k] = v
		out.append({"name": d.deleted_name, "at": str(d.creation), "values": values})
	return out


def _given(value):
	return frappe.parse_json(value) if isinstance(value, str) and value[:1] in "[{" else value


def _new(doctype):
	"""A new record as the site starts one for the person, before anything is entered: its fields' defaults, the
	person's defaults and what their permissions name (frappe.new_doc). Nothing is saved."""
	meta = frappe.get_meta(doctype)
	if meta.istable or meta.issingle:
		refuse(Unknown, what="records_of_its_own", doctype=doctype)
	if not (frappe.has_permission(doctype, "create") or frappe.has_permission(doctype, "read")):
		refuse(NotAllowed, right="read", doctype=doctype)
	out = frappe.new_doc(doctype).as_dict(convert_dates_to_str=True)
	out["__islocal"] = 1
	return out


def _mapped(doctype, method, sources, source_doctype=None, rows=None):
	"""The unsaved record a way of its Create menu starts from these records, as the person. rows: the source rows the
	person chose (a quote's chosen option), handed to the maker as its form's dialog hands them (routine._rows_chosen)."""
	import inspect

	from frappe.model.document import Document
	from frappe.model.mapper import make_mapped_doc, map_docs

	from caffyne_connect import routine
	from caffyne_connect.act import _in_its_place, served

	sources = _given(sources) or []
	sources = [str(x) for x in ([sources] if isinstance(sources, str) else sources) if isinstance(x, (str, int)) and str(x).strip()]
	if not method or not sources:
		refuse(Unsaid, needs="method_and_sources", do="mapped")
	if not frappe.has_permission(doctype, "create"):
		refuse(NotAllowed, right="create", doctype=doctype)
	takes = None
	if "source_name" not in inspect.signature(frappe.get_attr(_in_its_place(str(method)))).parameters:
		of = routine._made_from(str(method), source_doctype or None)
		takes = routine._record_takes(str(method), of)
		if not takes or len(sources) > 1:
			refuse(MadeFrom, what="one_each", of=of, method=method)
	was = {k: frappe.flags[k] for k in ("args", "selected_children") if k in frappe.flags}
	try:
		if takes:
			frappe.get_doc(of, sources[0]).check_permission("read")
			doc = served(frappe.get_attr(_in_its_place(str(method))), **{arg: of if part == "doctype" else sources[0] for arg, part in takes.items()})
		else:
			chosen = {}
			if rows:
				given, ticked = routine._rows_chosen(routine._made_from(str(method), source_doctype or None), sources, rows, str(method))
				chosen = {**({"args": json.dumps(given, default=str)} if given else {}), **({"selected_children": json.dumps(ticked)} if ticked else {})}
			doc = served(make_mapped_doc, method=str(method), source_name=sources[0], **chosen)
		for more in sources[1:]:
			doc = served(map_docs, method=str(method), source_names=json.dumps([more]), target_doc=doc)
	finally:
		# Puts back what the request held.
		for k in ("args", "selected_children"):
			frappe.flags.pop(k, None)
		frappe.flags.update(was)
	out = doc.as_dict(convert_dates_to_str=True) if isinstance(doc, Document) else frappe._dict(doc or {})
	if out.get("doctype") != doctype:
		refuse(MadeFrom, what="gave_none", doctype=doctype)
	out["__islocal"] = 1
	return out


def _onload(doctype, name):
	"""What a record's form is given as it loads (its `__onload`)."""
	from frappe.desk.form.load import run_onload

	from caffyne_connect.through import ONLOAD

	doc = frappe.get_doc(doctype, name)
	doc.check_permission("read")
	run_onload(doc)
	given = frappe.parse_json(frappe.as_json(doc.get("__onload") or {}))
	# What the desk draws its marks from, not part of the record.
	given.pop(ONLOAD, None)
	return given


def _transitions(doctype, name):
	"""The workflow steps the record's state opens to the person: [{action, next_state, allowed, ...}]."""
	from frappe.model.workflow import get_transitions, get_workflow_name

	doc = frappe.get_doc(doctype, name)
	doc.check_permission("read")
	if not get_workflow_name(doctype):
		return []
	return [dict(t) for t in get_transitions(doc)]


# How long the site's links to a kind are kept: its definitions change rarely, and reading them all takes a while.
LINKS_KEPT = 600


def _links(doctype):
	"""The link fields of the site's definitions that point at a DocType the person may read: [{doctype, fieldname,
	label, custom, submittable, table, parents: [{doctype, fieldname}]}], parents being where a table kind sits."""
	if not frappe.has_permission(doctype, "read"):
		refuse(NotAllowed, right="read", doctype=doctype)
	key = f"{timed.READ}links|{doctype}"
	kept = frappe.cache().get_value(key)
	if kept is None:
		kept = _links_found(doctype)
		timed.keep(key, kept, LINKS_KEPT)
	return kept


def _links_found(doctype):
	link = {"fieldtype": "Link", "options": doctype}
	found = [(r.parent, r.fieldname, r.label, 0) for r in frappe.get_all("DocField", filters={**link, "parenttype": "DocType"}, fields=["parent", "fieldname", "label"], limit_page_length=0)]
	found += [(r.dt, r.fieldname, r.label, 1) for r in frappe.get_all("Custom Field", filters=link, fields=["dt", "fieldname", "label"], limit_page_length=0)]
	out = []
	for kind, fieldname, label, custom in found:
		if not kind or not frappe.db.exists("DocType", kind):
			continue
		meta = frappe.get_meta(kind, cached=True)
		if meta.issingle or getattr(meta, "is_virtual", 0):
			continue
		said = {"doctype": kind, "fieldname": fieldname, "label": label or fieldname, "custom": custom, "submittable": int(meta.is_submittable or 0), "table": int(meta.istable or 0)}
		if meta.istable:
			tables = {"fieldtype": ["in", ["Table", "Table MultiSelect"]], "options": kind}
			held = [(r.parent, r.fieldname) for r in frappe.get_all("DocField", filters={**tables, "parenttype": "DocType"}, fields=["parent", "fieldname"])]
			held += [(r.dt, r.fieldname) for r in frappe.get_all("Custom Field", filters=tables, fields=["dt", "fieldname"])]
			said["parents"] = [{"doctype": p, "fieldname": f} for p, f in sorted(set(held))]
		out.append(said)
	return out


def _links_among(doctype, among, tables=False):
	"""The link fields pointing at a DocType in these DocTypes or in the tables they hold, from their definitions:
	[{doctype, fieldname, label, submittable, table}] for a DocType's own fields and [{doctype (the table's kind),
	fieldname, label, table: 1, parent, parentfield}] for a table's; with tables, a table's only."""
	if not frappe.has_permission(doctype, "read"):
		refuse(NotAllowed, right="read", doctype=doctype)
	out = []
	for kind in dict.fromkeys(str(k) for k in among[:200]):
		if not frappe.db.exists("DocType", kind):
			continue
		meta = frappe.get_meta(kind)
		if not tables:
			out += [{"doctype": kind, "fieldname": df.fieldname, "label": df.label or df.fieldname, "submittable": int(meta.is_submittable or 0), "table": 0}
				for df in meta.fields if df.fieldtype == "Link" and df.options == doctype]
		for held in meta.get_table_fields():
			out += [{"doctype": held.options, "fieldname": df.fieldname, "label": df.label or df.fieldname, "table": 1, "parent": kind, "parentfield": held.fieldname}
				for df in frappe.get_meta(held.options).fields if df.fieldtype == "Link" and df.options == doctype]
	return out


# The fields that lay a form out and hold no value: left out of the definitions.
LAYOUT_FIELDS = ("Section Break", "Column Break", "Tab Break", "HTML", "Button", "Heading", "Fold")


def _stamped(*parts):
	"""A short mark of this site (by what it is known by at any address) and these parts: it changes when any of them
	does, and no two sites share one."""
	import hashlib

	from caffyne_connect.api import identity

	return hashlib.sha256("\n".join(str(p) for p in (identity(), *parts)).encode()).hexdigest()[:20]


def _apps():
	"""Each installed app with its version: what the site's code is."""
	out = []
	for app in frappe.get_installed_apps():
		try:
			out.append(app + " " + str(frappe.get_attr(app + ".__version__")))
		except Exception:  # noqa: BLE001 - an app that states no version is marked by its name
			out.append(app)
	return out


# The site's defaults a profile of it reads (System Settings, Global Defaults), as the desk boots them.
BOOT_DEFAULTS = ("number_format", "date_format", "time_format", "first_day_of_the_week", "float_precision", "currency_precision", "country",
	"company", "currency", "company_currency", "use_number_format_from_currency")


def _boot(unless=None):
	"""A profile of the site and the person, made by the functions the desk's own boot calls for each part (the page
	reads the same in frappe.boot), read as the person and written nowhere: the whole boot also makes what a person who
	never opened the desk lacks (their notification settings). The site's part comes with its stamp, only the stamp
	where it is one of `unless`; the person's part always, with their language's words only where their stamp is not
	one of `unless`."""
	from frappe import translate
	from frappe.boot import get_app_logo
	from frappe.core.doctype.user_permission.user_permission import get_user_permissions
	from frappe.utils.change_log import get_versions

	from caffyne_connect.boot import add

	hooked = frappe._dict()
	add(hooked)
	defaults = frappe.defaults.get_defaults() or {}
	held = getattr(frappe, "client_cache", None) or frappe.cache
	versions = {k: v["version"] for k, v in get_versions().items()}
	currencies = frappe.get_all("Currency", filters={"enabled": 1}, fields=["name", "symbol", "symbol_on_right", "number_format"], order_by="name asc")
	site = {
		"versions": versions,
		"metadata_version": held.get_value("metadata_version") or frappe.reset_metadata_version(),
		"app_titles": {app: str(t[0]) for app in versions if (t := frappe.get_hooks("app_title", app_name=app))},
		"logo": get_app_logo(),
		"defaults": {k: defaults.get(k) for k in BOOT_DEFAULTS},
		"time_zone": frappe.utils.get_system_timezone(),
		"setup_complete": bool(frappe.is_setup_complete()),
		"currencies": [dict(c) for c in currencies],
		"skills": hooked.get("caffyne_skills") or [],
		"rule_kinds": hooked.get("caffyne_rule_kinds") or [],
		"routines_make": _routines_make(),
	}
	stamp = _stamped("boot", json.dumps(site, sort_keys=True, default=str))
	user = frappe.session.user
	lang = translate.get_user_lang(user) or "en"
	company = frappe.defaults.get_user_default("Company") or defaults.get("company") or ""
	words = _stamped(lang, frappe.utils.get_build_version(), *frappe.db.sql("select max(modified), count(*) from `tabTranslation`")[0])
	person = {
		"user": user,
		"user_name": frappe.utils.get_fullname(user),
		"manages_site": "System Manager" in frappe.get_roles(user),
		"lang": lang,
		# Its words' stamp, as the person's translations are kept (_rights' messages_stamp), and the words themselves
		# where Caffyne does not hold that stamp.
		"words": words,
		**({} if words in (unless or []) else {"messages": translate.get_all_translations(lang) or {}}),
		"company": company,
		"company_currency": (frappe.get_cached_value("Company", company, "default_currency") if company and frappe.db.exists("Company", company) else None) or None,
		"can_read": sorted(frappe.get_user().get_can_read()),
		"user_permissions": get_user_permissions(user) or {},
		"access": hooked.get("caffyne_access") or {},
		"tools": hooked.get("caffyne_tools") or [],
	}
	return {"stamp": stamp, "person": person, **({"same": 1} if stamp in (unless or []) else {"site": site})}


def _definitions_stamp():
	"""A mark of every kind's definition as this person's desk loads it: it changes when a definition, its fields,
	properties or permissions change (Frappe's own metadata version, renewed by each), the apps, which records the site
	holds to their own people (User Permissions), or the person's roles, language and words."""
	from frappe import translate

	# Where the desk's boot reads it: Frappe 16's client cache, Frappe 15's cache.
	held = getattr(frappe, "client_cache", None) or frappe.cache
	version = held.get_value("metadata_version") or frappe.reset_metadata_version()
	user = frappe.session.user
	return _stamped("definitions", version, *_apps(), user, *sorted(frappe.get_roles(user)), translate.get_user_lang(user) or "en",
		frappe.utils.get_build_version(), *frappe.db.sql("select (select max(modified) from `tabTranslation`), (select count(*) from `tabTranslation`),"
		" (select max(modified) from `tabUser Permission`), (select count(*) from `tabUser Permission`)")[0])


def _definitions(unless=None):
	"""Every kind's fields as the site loads them, in its form's order, what each kind
	is (ABOUT), which kinds are tables, and their stamp; {stamp, same} where the stamp is one of `unless`. Each field is [fieldname, label, fieldtype, options, description,
	permlevel]. levels: the levels the person may read the kinds at that have fields above the first."""
	stamp = _stamped(ABOUT, *_apps(), *frappe.db.sql(
		"select (select max(modified) from `tabDocType`), (select count(*) from `tabDocType`),"
		" (select max(modified) from `tabCustom Field`), (select count(*) from `tabCustom Field`),"
		" (select max(modified) from `tabProperty Setter`), (select count(*) from `tabProperty Setter`)")[0])
	levels = _levels_above(stamp)
	if stamp in (unless or []):
		return {"stamp": stamp, "same": 1, "levels": levels}
	key = f"{timed.READ}definitions|{stamp}"
	kept = frappe.cache().get_value(key)
	if kept is None:
		kept = _definitions_built()
		timed.keep(key, kept, DEFINITIONS_KEPT)
	return {"stamp": stamp, **kept, "levels": levels}


# How long the site's definitions, once gathered, are kept by their stamp.
DEFINITIONS_KEPT = 24 * 60 * 60
# What each kind is said by in definitions' `about`, in this order; title_kept: its title field holds a value of its own
# (neither fetched nor virtual).
ABOUT = ("description", "is_submittable", "title_field", "search_fields", "issingle", "is_virtual", "in_create", "is_tree", "custom", "title_kept")


def _definitions_built():
	"""The site's definitions gathered: {tables, kinds, about}."""
	keys = ["fieldname", "label", "fieldtype", "options", "description", "permlevel"]
	kinds = {}
	for d in frappe.get_all("DocField", filters=[["parenttype", "=", "DocType"], ["fieldtype", "not in", list(LAYOUT_FIELDS)]], fields=["parent", *keys], order_by="parent asc, idx asc", limit_page_length=0):
		kinds.setdefault(d.parent, []).append([d[k] for k in keys[:5]] + [int(d.permlevel or 0)])
	# A kind the site changes is read as it loads it: its own fields and the site's, in its form's order.
	changed = set(frappe.get_all("Custom Field", pluck="dt", distinct=True)) | set(frappe.get_all("Property Setter", filters={"doc_type": ["is", "set"]}, pluck="doc_type", distinct=True))
	for name in changed:
		try:
			meta = frappe.get_meta(name)
		except Exception:  # noqa: BLE001 - a kind the site cannot load is left as stored
			continue
		kinds[name] = [[df.fieldname, df.label, df.fieldtype, df.options, df.description, int(df.permlevel or 0)] for df in meta.fields if df.fieldtype not in LAYOUT_FIELDS]
	fetched = {(d.parent, d.fieldname) for d in frappe.get_all("DocField", filters=[["parenttype", "=", "DocType"], ["fetch_from", "is", "set"]], fields=["parent", "fieldname"], limit_page_length=0)}
	fetched |= {(d.parent, d.fieldname) for d in frappe.get_all("DocField", filters=[["parenttype", "=", "DocType"], ["is_virtual", "=", 1]], fields=["parent", "fieldname"], limit_page_length=0)}
	about = {}
	for d in frappe.get_all("DocType", fields=["name", *ABOUT[:-1]], limit_page_length=0):
		about[d.name] = [d.get(k) for k in ABOUT[:-1]] + [int(bool(d.title_field) and (d.name, d.title_field) not in fetched)]
	for name in changed:
		try:
			meta = frappe.get_meta(name)
		except Exception:  # noqa: BLE001 - a kind the site cannot load is said as stored
			continue
		title = meta.get_field(meta.title_field) if meta.title_field else None
		about[name] = [meta.get(k) for k in ABOUT[:-1]] + [int(bool(title) and not title.fetch_from and not title.get("is_virtual"))]
	tables = frappe.get_all("DocType", filters={"istable": 1}, pluck="name", limit_page_length=0)
	return {"tables": sorted(tables), "kinds": kinds, "about": about}


def _levels_above(stamp):
	"""The levels the person may read each kind at, for the kinds with fields above the first level; kept with the
	definitions' stamp and the person's roles."""
	key = f"{timed.READ}levels|{stamp}|{_stamped(*sorted(frappe.get_roles()))}"
	kept = frappe.cache().get_value(key)
	if kept is None:
		kept = {k: sorted(set(frappe.get_meta(k).get_permlevel_access("read") or []) | {0}) for k in _kinds_above_the_first_level(stamp) if frappe.has_permission(k, "read")}
		timed.keep(key, kept, LINKS_KEPT)
	return kept


def _kinds_above_the_first_level(stamp):
	"""The kinds some field of which is above the first permission level, kept with the definitions' stamp."""
	key = f"{timed.READ}above|{stamp}"
	kept = frappe.cache().get_value(key)
	if kept is None:
		kept = sorted(
			set(frappe.get_all("DocField", filters=[["permlevel", ">", 0], ["parenttype", "=", "DocType"]], pluck="parent", distinct=True))
			| set(frappe.get_all("Custom Field", filters=[["permlevel", ">", 0]], pluck="dt", distinct=True))
			| set(frappe.get_all("Property Setter", filters=[["property", "=", "permlevel"], ["value", "not in", ["0", ""]]], pluck="doc_type", distinct=True)))
		timed.keep(key, kept, LINKS_KEPT)
	return kept


def _printable(doctype, names):
	"""For each record, why the site would not give the person its PDF ("" when it would). Nothing is printed."""
	from caffyne_connect.routine import _unprintable

	out = {}
	for name in [str(n) for n in names][:500]:
		try:
			doc = frappe.get_doc(doctype, name)
			doc.check_permission("read")
		except (frappe.PermissionError, frappe.DoesNotExistError) as err:
			frappe.local.message_log = []
			out[name] = frappe.utils.strip_html(str(err)) or frappe._("Not permitted")
			continue
		out[name] = _unprintable(doc)
	return out


def _child(doctype, parent, field_keys=None, keys=None):
	"""A table kind's definition as it sits in a kind: its fields, the levels the person reads it at there, and whether
	that kind gives it rights of its own. keys: these parts of its definition beside its fields."""
	meta = frappe.get_meta(doctype)
	out = meta.as_dict(no_nulls=True) if not isinstance(field_keys, list) else {"name": doctype, "fields": [{k: df.get(k) for k in field_keys if df.get(k) not in (None, "")} for df in meta.fields]}
	if isinstance(keys, list):
		out.update({k: meta.get(k) for k in keys if k not in MADE_PARTS})
	out["levels"] = sorted(set(meta.get_permlevel_access("read", parent) or []) | {0})
	out["permitted"] = bool(meta.get_permissions(parent))
	return out


def _docinfo(doc):
	"""What a record's form loads beside it (Frappe's get_docinfo): its files, history, shares, assignments, tags and the
	people named in them, as the person may see it."""
	from frappe.desk.form import load

	held = frappe.response.get("docinfo")
	load.get_docinfo(doc)
	info = frappe.response.pop("docinfo", None) or {}
	if held is not None:
		frappe.response["docinfo"] = held
	return frappe.parse_json(frappe.as_json(info))


def _connections(doc):
	"""The groups under a record's form Connections, and how many records each kind holds for it (Frappe's own count)."""
	from frappe.desk.notifications import get_open_count

	try:
		data = doc.meta.get_dashboard_data() or {}
	except Exception:  # noqa: BLE001 - no dashboard can be built: none listed, as the desk lists none
		return {"groups": [], "counts": {}}
	groups = [{"label": g.get("label") or "", "items": list(g.get("items") or [])} for g in data.get("transactions") or [] if isinstance(g, dict)]
	counts = {}
	if groups:
		try:
			found = (get_open_count(doc.doctype, doc.name) or {}).get("count") or {}
			for row in (found.get("external_links_found") or []) + (found.get("internal_links_found") or []):
				counts[row.get("doctype")] = counts.get(row.get("doctype"), 0) + frappe.utils.cint(row.get("count"))
		except Exception:  # noqa: BLE001 - the counts could not be worked out: the groups are given without them
			counts = {}
	return {"groups": groups, "counts": counts}


def _open_for(doc):
	"""What lists a record's open records, as its form's Connections count them: [{doctype, filters}] for each kind
	holding some, the filters Frappe's own count uses."""
	from frappe.desk.notifications import get_dynamic_link_filters, get_filters_for, get_open_count

	try:
		found = ((get_open_count(doc.doctype, doc.name) or {}).get("count") or {}).get("external_links_found") or []
		links = doc.meta.get_dashboard_data() or {}
	except Exception:  # noqa: BLE001 - no dashboard: nothing is said open
		return []
	out = []
	for x in found:
		kind = x.get("doctype")
		if not x.get("open_count") or not kind:
			continue
		field = x.get("fieldname") or (links.get("non_standard_fieldnames") or {}).get(kind, links.get("fieldname"))
		if x.get("names"):
			by = {"name": ["in", list(x["names"])]}
		elif field and frappe.get_meta(kind).has_field(field):
			by = {**(get_dynamic_link_filters(kind, links, field) or {}), field: doc.name}
		else:
			continue
		out.append({"doctype": kind, "filters": {**(get_filters_for(kind) or {}), **by}})
	return out


def _sizes(doctypes, over):
	"""The kinds among these whose table holds more than `over` rows, by the database's own estimate."""
	out = []
	for kind in [str(d) for d in doctypes][:2000]:
		try:
			if frappe.db.estimate_count(kind) > over:
				out.append(kind)
		except Exception:  # noqa: BLE001 - a kind with no estimate is not said large
			continue
	return out


def _print_options(doc):
	"""How the site's print page offers a record to the person: whether they may print it, its formats, letter heads
	and languages, and the record's own letter head and language."""
	doctype = doc.doctype
	if not frappe.has_permission(doctype, "print", doc=doc):
		return {"may": False}
	return {
		"may": True,
		"raw": frappe.utils.cint(frappe.db.get_single_value("Print Settings", "enable_raw_printing")),
		"formats": [dict(r) for r in frappe.get_all("Print Format", filters={"doc_type": doctype, "disabled": 0}, fields=["name", "print_format_type", "raw_printing"], order_by="name asc")],
		"letter_heads": [dict(r) for r in frappe.get_all("Letter Head", filters={"disabled": 0}, fields=["name", "is_default"], order_by="name asc")],
		"languages": [dict(r) for r in frappe.get_all("Language", filters={"enabled": 1}, fields=["language_code", "language_name"], order_by="language_name asc")],
		"letter_head": doc.get("letter_head") if doc.meta.has_field("letter_head") else "",
		"language": doc.get("language") if doc.meta.has_field("language") else "",
	}


def _print_seen(doc):
	"""What the record's print in the person's first choice carries (its letter head and pictures, any that would not
	load); None where they may not print it or the site would not print it now. The print is made for it."""
	from caffyne_connect.routine import _unprintable, print_seen

	options = _print_options(doc)
	if not options.get("may"):
		return None
	formats = ["Standard"] + [r["name"] for r in options["formats"] if r["name"] != "Standard" and r.get("print_format_type") != "JS" and (options["raw"] or not r.get("raw_printing"))]
	usual = doc.meta.default_print_format or ""
	heads, own = options["letter_heads"], options.get("letter_head") or ""
	head = own if own and any(h["name"] == own for h in heads) else next((h["name"] for h in heads if h.get("is_default")), "")
	try:
		if _unprintable(doc):
			return None
		return print_seen(frappe.get_doc(doc.doctype, doc.name), usual if usual in formats else "Standard", head or None)
	except Exception:  # noqa: BLE001 - a print the site would not make now is said as none
		frappe.local.message_log = []
		return None


# The most emails of a record read at once.
MAILS_MOST = 60
_MAIL_FIELDS = """
	C.name, C.communication_type, C.communication_medium, C.communication_date, C.creation AS creation,
	C.sender, C.sender_full_name, C.subject, C.sent_or_received, C.delivery_status, C.read_by_recipient
"""


def _mails(doc, open=None):
	"""A record's emails as its form lists them for the person, newest first (at most MAILS_MOST, `more` past it), each
	one's files, the whole of the newest and of those asked (`open`), which senders the site knows (a contact's or a
	user's address), whether the site can send for this kind, and the record's title."""
	from email.utils import parseaddr

	from frappe.desk.form.load import get_communication_data

	rows = get_communication_data(doc.doctype, doc.name, start=0, limit=MAILS_MOST + 1, fields=_MAIL_FIELDS)
	rows = [dict(r) for r in rows if (r.get("communication_medium") or "Email") == "Email"]
	more = len(rows) > MAILS_MOST
	rows = rows[:MAILS_MOST]
	ids = [str(r.get("name")) for r in rows]
	asked = [str(i) for i in (open if isinstance(open, list | tuple) else [open] if open else [])]
	whole = [i for i in dict.fromkeys(ids[:1] + asked) if i in ids]
	files = {}
	if ids:
		for f in frappe.get_all("File", filters={"attached_to_doctype": "Communication", "attached_to_name": ["in", ids]},
								fields=["name", "file_name", "file_url", "is_private", "file_size", "attached_to_name"], order_by="creation asc"):  # fmt: skip
			files.setdefault(str(f.attached_to_name), []).append(dict(f))
	contents = {str(c.name): dict(c) for c in frappe.get_all("Communication", filters={"name": ["in", whole]}, fields=["name", "content", "recipients", "cc"])} if whole else {}
	senders = sorted({(parseaddr(str(r.get("sender") or ""))[1] or "").lower() for r in rows if r.get("sent_or_received") != "Sent"} - {""})
	known = set()
	if senders:
		known = set(frappe.get_all("Contact Email", filters={"email_id": ["in", senders]}, pluck="email_id"))
		known |= set(frappe.get_all("User", filters={"name": ["in", senders]}, pluck="name"))
	try:
		from frappe.email.doctype.email_account.email_account import EmailAccount

		sends = bool(EmailAccount.find_outgoing(match_by_doctype=doc.doctype))
	except Exception:  # noqa: BLE001 - no account that sends: said as none
		sends = False
	return frappe.parse_json(frappe.as_json({
		"rows": rows, "more": more, "files": files, "contents": contents, "known": sorted(a.lower() for a in known), "sends": sends,
		"title": str((doc.get_title() if hasattr(doc, "get_title") else "") or doc.name),
	}))


# The largest file of code read for a kind.
CODE_BIGGEST = 600_000


def _kind_code(doctype, unless=None):
	"""The code that sets a kind's fields, as text: its controller's classes (Python) and Server Scripts on its
	documents, and its form script and enabled form Client Scripts (JavaScript); {stamp, same} where its stamp is one
	of `unless`. Its stamp is kept ten minutes."""
	import inspect
	import os

	from frappe.model.base_document import get_controller
	from frappe.modules import get_module_path, scrub

	from caffyne_connect.source import app_text

	key = f"{timed.READ}code_stamp|{doctype}"
	stamp = frappe.cache().get_value(key)
	if stamp is not None and stamp in (unless or []):
		return {"stamp": stamp, "same": 1}
	scripts = frappe.get_all("Server Script", filters={"reference_doctype": doctype, "disabled": 0, "script_type": "DocType Event"}, fields=["script", "modified"]) if frappe.db.table_exists("Server Script") else []
	clients = [r for r in frappe.get_all("Client Script", filters={"dt": doctype, "enabled": 1}, fields=["script", "view", "modified"]) if str(r.view or "Form") == "Form"]
	stamp = _stamped(_form_signature(doctype), *sorted(str(r.modified) for r in scripts))
	timed.keep(key, stamp, LINKS_KEPT)
	if stamp in (unless or []):
		return {"stamp": stamp, "same": 1}

	def read(path):
		try:
			return "" if os.path.getsize(path) > CODE_BIGGEST else app_text(path) or ""
		except OSError:
			return ""

	files = []
	try:
		for cls in inspect.getmro(get_controller(doctype)):
			module = getattr(cls, "__module__", "") or ""
			if module.startswith("frappe.model.") or module == "builtins":
				continue
			path = inspect.getsourcefile(cls)
			if path and path not in files:
				files.append(path)
	except Exception:  # noqa: BLE001 - a kind with no controller file has no code to read
		pass
	python = [read(p) for p in files] + [str(r.script or "") for r in scripts]
	javascript = [str(r.script or "") for r in clients]
	try:
		meta = frappe.get_meta(doctype)
		javascript.insert(0, read(os.path.join(get_module_path(meta.module), "doctype", scrub(doctype), scrub(doctype) + ".js")))
	except Exception:  # noqa: BLE001 - a kind made on the site has no form script file
		pass
	return {"stamp": stamp, "python": [t for t in python if t], "javascript": [t for t in javascript if t]}


def _form_signature(doctype):
	"""A short mark of everything that decides what this kind's form shows; it changes when any of it does."""
	import hashlib

	parts = [frappe.utils.get_build_version(), *_apps()]
	parts.append(str(frappe.db.get_value("DocType", doctype, "modified") or ""))
	for kind, field in (("Client Script", "dt"), ("Custom Field", "dt"), ("Property Setter", "doc_type")):
		newest = frappe.get_all(kind, filters={field: doctype}, fields=["modified"], order_by="modified desc", limit=1)
		parts.append(str(newest[0].modified) if newest else "")
	return hashlib.sha256("\n".join(parts).encode()).hexdigest()[:16]


def _holders(doctype):
	"""For a table kind, each kind holding it that the person may read, with the levels they may read it at."""
	from caffyne_connect import listing

	if not frappe.db.exists("DocType", doctype) or not frappe.get_meta(doctype).istable:
		return {}
	return {h: sorted(listing.levels(h)) for h in listing.holders_of([doctype]).get(doctype, []) if frappe.has_permission(h, "read")}


def _calendar(doctype):
	"""The pair of fields a kind keeps a time in, as its calendar declares it: {start, end}, the fieldnames its
	<kind>_calendar.js field_map gives, read as written from the desk's form meta (never run); None where it declares
	none."""
	import re

	from frappe.desk.form.meta import get_meta as form_meta

	js = str(form_meta(doctype).get("__calendar_js") or "")
	found = re.search(r"field_map\s*:\s*\{([^}]*)\}", js)
	pair = {k: (re.search(r"\b" + k + r"\s*:\s*[\"']([A-Za-z0-9_]+)[\"']", found.group(1)) if found else None) for k in ("start", "end")}
	return {k: m.group(1) for k, m in pair.items()} if all(pair.values()) else None


def _workflow(doctype):
	"""The workflow the kind follows here, as its definition holds it; None where it follows none."""
	from frappe.model.workflow import get_workflow_name

	try:
		name = get_workflow_name(doctype)
	except Exception:  # noqa: BLE001 - a kind the site cannot resolve follows none
		name = None
	if not name:
		return None
	wf = frappe.get_cached_doc("Workflow", name)
	return {
		"name": name,
		"state_field": wf.workflow_state_field or "workflow_state",
		"states": [s.state for s in wf.states if s.state],
		"each_state": [{"state": s.state, "doc_status": int(s.doc_status or 0), "allow_edit": s.allow_edit or ""} for s in wf.states if s.state],
		"transitions": [{"state": t.state, "action": t.action, "next_state": t.next_state, "allowed": t.allowed} for t in wf.transitions if t.action and t.state and t.next_state],
	}


def _role_permissions(meta):
	"""What the person's roles let them do on the kind, as the desk's permission check reads it."""
	from frappe.permissions import get_role_permissions

	got = get_role_permissions(meta, user=frappe.session.user) or {}
	return {k: (v if isinstance(v, (int, bool, str)) else dict(v)) for k, v in got.items() if isinstance(v, (int, bool, str, dict))}


def _dashboard(meta):
	"""The kind's Connections as its dashboard data has them; {} where none can be built."""
	try:
		data = meta.get_dashboard_data() or {}
	except Exception:  # noqa: BLE001 - dashboard data cannot be built: none, as the desk shows none
		return {}
	return frappe.parse_json(frappe.as_json(data))


def _restricted(meta):
	"""Whether the site holds the kind to each person's own records: a kind given in User Permissions that names its
	user, or a required link to one."""
	held = {k for k in frappe.get_all("User Permission", fields=["allow"], distinct=True, pluck="allow", ignore_permissions=True)
		if any(df.fieldtype == "Link" and df.options == "User" for df in frappe.get_meta(k).fields)}
	return meta.name in held or any(df.fieldtype == "Link" and df.reqd and df.options in held for df in meta.fields)


def _status_map(doctype):
	"""The rules the kind's controller sets its status by (its module's status_map), as written: [[status, test]];
	None where the controller works its status out another way."""
	import sys

	from frappe.model.base_document import get_controller

	try:
		mro = get_controller(doctype).__mro__
	except Exception:  # noqa: BLE001 - a kind with no controller of its own has no rules
		return None
	maps = [getattr(sys.modules.get(k.__module__), "status_map", None) for k in mro]
	at = next((i for i, m in enumerate(maps) if isinstance(m, dict) and doctype in m), None)
	if at is None or any("get_status" in vars(k) for k in mro[:at]):
		return None
	rules = maps[at][doctype]
	if not isinstance(rules, (list, tuple)) or not all(isinstance(r, (list, tuple)) and len(r) == 2 and isinstance(r[0], str) and (r[1] is None or isinstance(r[1], str)) for r in rules):
		return None
	return [[r[0], r[1]] for r in rules]


def _table_page(asked):
	"""How many of a table's rows one read gives: as asked, up to MOST_TABLE_PAGE; TABLE_PAGE when none is asked."""
	try:
		n = int(asked)
	except (TypeError, ValueError):
		return TABLE_PAGE
	return max(1, min(n, MOST_TABLE_PAGE))


def _needs(c, key):
	if c.get(key) in (None, ""):
		refuse(Unsaid, needs=key, do=c["do"])
	return c[key]


# ---- writes ----


def action(c):
	"""A write command as the write path takes it (act.records' action)."""
	out = {k: v for k, v in c.items() if k not in ("doctype",)}
	if c.get("doctype"):
		out["type"] = c["doctype"]
	return out


class Steps:
	"""What the write path tells the kernel as it goes, place by place (1-based there, 0-based here). Each record is
	read once the whole batch is done (settled), a Try's before it is rolled back."""

	def __init__(self, commands):
		self.commands = commands
		self.results = [None] * len(commands)

	def answer_of(self, i):
		r = self.results[i]
		if r is None or not r.get("ok"):
			raise _Waits(i)
		return r["value"] if "value" in r else _written(r["out"])

	def place(self, action_, at):
		"""The action at its place, its references filled from the answers before it."""
		return resolved(action_, self.answer_of)

	def waits_on(self, action_):
		"""The earliest refused command this one names, or None."""
		named = sorted({v["from"] for v in _refs(action_)})
		return next((i for i in named if self.results[i] is not None and not self.results[i].get("ok")), None)

	def went(self, at, out):
		said = {"messages": m} if (m := messages()) else {}
		self.results[at - 1] = {"ok": True, "out": out, **said}

	def settled(self):
		"""Each command's answer read now, as the batch left each record."""
		for r in self.results:
			if r is not None and r.get("ok") and "value" not in r:
				r["value"] = _written(r.pop("out"))

	def refused(self, at, err):
		self.results[at - 1] = {"ok": False, "error": error(err)}

	def waited(self, at, on):
		self.results[at - 1] = {"ok": False, "waits_on": on}

	def answer(self):
		sized, out = _Sized(), []
		for at, r in enumerate(self.results):
			if r is None:
				out.append({"ok": False, "not_run": True})
			elif r.get("ok"):
				value = r["value"] if "value" in r else _written(r["out"])
				out.append(sized.fit(at, {"ok": True, "value": value, **({"messages": r["messages"]} if r.get("messages") else {})}))
			else:
				out.append(r)
		return out, sized.over


def _written(out):
	"""A write's answer as data: what was done to which record, and the record as the person now reads it, whole, with
	what only the site can tell of it (routine.record)."""
	if isinstance(out, dict) and "read" in out:
		return out["read"]
	if not isinstance(out, dict) or "did" not in out:
		return out
	value = {**{k: v for k, v in out.items() if k != "type"}, "doctype": out.get("type")}
	if out["did"] != "deleted" and out.get("type") and out.get("name") and frappe.db.exists(out["type"], out["name"]):
		from caffyne_connect.routine import record

		value.update(record(out["type"], out["name"]))
	return value


def _agreed(agreed, commands):
	"""The card's yes by 0-based place, as the write path takes it (1-based), reads counted as agreed."""
	given = frappe.parse_json(agreed) if isinstance(agreed, str) and agreed else agreed
	if not given:
		return None
	if not isinstance(given, list) or not all(isinstance(a, dict) and isinstance(a.get("at"), int) and not isinstance(a.get("at"), bool) for a in given):
		refuse(Misshapen, what="agreed", first=0)
	out = [{**a, "at": a["at"] + 1} for a in given]
	named = {a["at"] for a in given}
	out += [{"at": at + 1} for at, c in enumerate(commands) if at not in named and not _writes(c)]
	return out


def _write_batch(commands, agreed, files, background, tell, trying, started):
	from caffyne_connect import act

	actions = [action(c) for c in commands]
	agreed = _agreed(agreed, commands)
	key = idempotency_key()
	if background:
		return {"kernel": VERSION, **act.records(actions, key, None, agreed, files, 1, tell)}
	steps = Steps(commands)
	try:
		if trying:
			from caffyne_connect.trial import tried

			def tried_out():
				out = act.records(actions, "", None, agreed, files, steps=steps)
				steps.settled()
				return out

			done = tried(tried_out)
		else:
			done = act.records(actions, key, None, agreed, files, steps=steps)
	except Exception as err:
		results, _ = steps.answer()
		run_ = any("error" in r or "waits_on" in r for r in results)
		whole = {} if run_ else {"error": error(err, [])}
		frappe.local.message_log = []
		frappe.response["kernel"] = {"kernel": VERSION, "refused": True, "results": results, **whole,
			"ms": round((time.monotonic() - started) * 1000)}
		raise Refused("refused") from err
	ms = round((time.monotonic() - started) * 1000)
	if all(r is None for r in steps.results):
		# A retry of a batch that went: its first answer, as the site kept it, each record read as it is now.
		again = {**done, "done": [_written(d) for d in done.get("done") or []]} if isinstance(done, dict) else done
		return {"kernel": VERSION, "again": again, "ms": ms}
	results, over = steps.answer()
	frappe.local.message_log = []
	tried_ = {k: done[k] for k in ("untried", "held", "fires") if isinstance(done, dict) and k in done}
	moved = {k: done[k] for k in ("moves", "move_counts") if isinstance(done, dict) and done.get(k)}
	return {"kernel": VERSION, "results": results, "ms": ms, "limits": _limits(), **({"too_large": over} if over else {}),
		**({"tried": tried_ or True} if trying else {}), **moved, **_batch(done)}


def _batch(done):
	"""What the write path says of the batch as a whole, beside each command's answer."""
	told = {k: v for k, v in done.items() if k not in ("done", "untried", "held", "fires", "preview", "moves", "move_counts")} if isinstance(done, dict) else {}
	return {"batch": told} if told else {}


def _alone(commands, started, trying=False):
	"""A command that keeps its own transaction (ALONE), once per key: its answer, or the batch refused with its error."""
	c = commands[0]
	try:
		value = _alone_run(c, trying)
	except Exception as err:
		frappe.local.message_log = []
		frappe.response["kernel"] = {"kernel": VERSION, "refused": True, "results": [{"ok": False, "error": error(err)}],
			"ms": round((time.monotonic() - started) * 1000)}
		raise Refused("refused") from err
	frappe.local.message_log = []
	return {"kernel": VERSION, "results": [{"ok": True, "value": value}], "ms": round((time.monotonic() - started) * 1000), "limits": _limits()}


def _alone_run(c, trying=False):
	if c["do"] == "mail":
		from caffyne_connect import mail

		return mail.sent(_needs(c, "draft"), idempotency_key())
	if c["do"] in ("keep_sheet", "import"):
		# A sheet kept as the person's own file, or rows added with the site's Data Import, once per key; a routine's
		# only where the site lets routines make records.
		from caffyne_connect import kept, lists
		from caffyne_connect.routine import held_if_routine

		held_if_routine(trying)

		if c["do"] == "keep_sheet":
			return kept.once(idempotency_key(), lambda: lists.keep_sheet(_needs(c, "doctype"), c.get("name"), _needs(c, "content")))
		return kept.once(idempotency_key(), lambda: lists.add(_needs(c, "doctype"), c.get("cols"), c.get("rows")))
	if c["do"] == "file_opened":
		# The site's Access Log entry for a file the person read through Caffyne, once per key.
		from caffyne_connect import kept
		from caffyne_connect.routine import file_opened

		return kept.once(idempotency_key(), lambda: file_opened(_needs(c, "file")))
	refuse(Unknown, what="command", name=c["do"])


def in_job(actions=None, agreed=None, files=None):
	"""A write batch in the site's job (act.in_job): its answer is kept as the job's result."""
	from caffyne_connect import act

	steps = Steps(actions)
	try:
		done = act.records_in_job(actions, agreed, files, steps=steps)
	except Exception as err:
		# Each command's own refusal, kept with the job's failure.
		err.kernel = {"kernel": VERSION, "refused": True, "results": steps.answer()[0]}
		raise
	results, over = steps.answer()
	return {"kernel": VERSION, "results": results, **({"too_large": over} if over else {}), **_batch(done)}
