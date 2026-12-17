"""Actions Caffyne takes on this site for the signed-in person (make, change, delete, submit, cancel, move, assign,
comment), with the site's own methods and the person's permissions, all or none."""

import inspect
import json
import re
import time
from contextlib import contextmanager

import frappe

from caffyne_connect import ends, timed
from caffyne_connect.refusing import ChangedSince, Gone, MadeFrom, Misshapen, NotAllowed, RecordStands, Unknown, Unsaid, Unsettled, refuse
from caffyne_connect.transaction import _held as _a_try, apart, at_its_end, together, wants_its_own_commit
from caffyne_connect.routine import _as_held, _build, _came_to, _record, _save, _tables_its_buttons_fill, _with_parts_changed, refused, rows_as_the_form_adds_them

DOES = ("make", "change", "delete", "submit", "cancel", "move", "assign", "comment", "rename", "tag", "share", "follow", "attach", "call")


def _form(doc, action):
	"""Saves, submits or cancels through the form's own path (savedocs), and reads the document back."""
	from frappe.desk.form.save import savedocs

	frappe.response.setdefault("docs", [])
	savedocs(json.dumps(as_the_form_sends(doc), default=str), action)
	return frappe.get_doc(doc.doctype, doc.name)


def as_the_form_sends(doc):
	"""The document as its form sends it to be saved."""
	from frappe.model import optional_fields

	rows_as_the_form_adds_them(doc)
	sent = doc.as_dict()
	for f in optional_fields:
		if f not in sent and doc.get(f) is not None:
			sent[f] = doc.get(f)
	return sent


def _holds_as_shown(doc, since, sets):
	"""Whether a settings record (a single) saved since it was shown still holds the fields the card sets as shown."""
	if not doc.meta.issingle:
		return False
	touched = set()
	for v in since:
		try:
			data = json.loads(v.data or "{}")
		except (ValueError, TypeError):
			return False
		touched |= {str(c[0]) for c in data.get("changed") or [] if c}
		touched |= {str(c[0]) for key in ("added", "removed", "row_changed") for c in data.get(key) or [] if c}
	return not touched & set(sets)


def _as_shown(doc, seen, sets=()):
	"""Checks the document is still as the person saw it when approving, and holds it until the request ends."""
	if not seen:
		return
	from frappe.utils import get_datetime

	try:
		asked = get_datetime(seen)
	except Exception:  # noqa: BLE001 - an unparseable time never matches
		asked = None
	now = frappe.db.get_value(doc.doctype, doc.name, "modified", for_update=True)
	if asked is not None and now is not None and get_datetime(now) == asked:
		if get_datetime(doc.modified) != asked:
			doc.reload()
		doc.modified = now
		if hasattr(doc, "_original_modified"):
			doc._original_modified = now
		return
	changed = []
	levels = set(doc.meta.get_permlevel_access("read") or [0]) if hasattr(doc.meta, "get_permlevel_access") else {0}
	# The Version entry of the shown save itself is not a later change.
	moment = frappe.utils.add_to_date(asked, seconds=1) if asked is not None else None
	since = [v for v in frappe.get_all("Version", filters={"ref_doctype": doc.doctype, "docname": doc.name, "creation": [">", asked or seen]}, fields=["data", "creation"], order_by="creation asc")
		if not (moment is not None and now is not None and get_datetime(v.creation) < min(get_datetime(now), moment))]
	if sets and asked is not None and now is not None and _holds_as_shown(doc, since, sets):
		doc.reload()
		doc.modified = now
		if hasattr(doc, "_original_modified"):
			doc._original_modified = now
		return
	for v in since:
		try:
			for field, *_ in (json.loads(v.data or "{}").get("changed") or []):
				df = doc.meta.get_field(field)
				if df is None or int(df.permlevel or 0) not in levels:
					continue
				label = df.label or field
				if label not in changed:
					changed.append(label)
		except (ValueError, TypeError):
			continue
	refuse(ChangedSince, doctype=doc.doctype, name=str(doc.name), fields=changed[:6])


def _sets(action):
	values = action.get("values")
	return [str(k) for k in values] if action.get("do") == "change" and isinstance(values, dict) else []


def _unvalued(action):
	"""An action as the first check reads it: its record, and the fields it sets with no values."""
	values = action.get("values")
	return {**action, "values": dict.fromkeys(values)} if isinstance(values, dict) else action


def _shown_first(action):
	"""Reads one document of the batch as the user, and checks and locks it against the approved version."""
	if not action.get("type") or not action.get("name"):
		refuse(Unsaid, needs="record", do=action.get("do"))
	doc = frappe.get_doc(action["type"], action["name"])
	doc.check_permission("read")
	_as_shown(doc, action.get("modified"), _sets(action))


def _python_checked(doc):
	"""Refuses Python a record carries (a server script) that uses more than the site's sandbox offers."""
	from caffyne_connect.checks import problems_in

	for df in doc.meta.fields:
		if df.fieldtype == "Code" and str(df.options or "").lower() == "python" and doc.get(df.fieldname):
			found = problems_in(doc.get(df.fieldname), doc.get("script_type") or "")
			if found:
				refuse(Misshapen, what="script", field=df.label or df.fieldname, problems=found)


def _same(a, b):
	if a in (None, "") and b in (None, ""):
		return True
	try:
		return float(a) == float(b)
	except (TypeError, ValueError):
		return str(a if a is not None else "").strip() == str(b if b is not None else "").strip()


def _row_facts(row, meta, keys=()):
	"""A row as facts for Caffyne to show: the values its list shows (every value where it shows none), the keys a
	change gave, its place."""
	shown = [df.fieldname for df in meta.fields if df.in_list_view and df.fieldtype not in frappe.model.no_value_fields] or [
		df.fieldname for df in meta.fields if df.fieldtype not in frappe.model.no_value_fields]
	out = {k: row.get(k) for k in dict.fromkeys([*shown, *keys]) if row.get(k) not in (None, "")}
	return {**out, **({"idx": row["idx"]} if row.get("idx") else {})}


def _titles(meta, rows):
	"""The titles of the records these rows link to in the columns their list shows, where the kind has a title of its
	own: {column: {name: title}}."""
	out = {}
	for df in meta.fields:
		if df.fieldtype != "Link" or not df.options or not df.in_list_view:
			continue
		names = sorted({str(r.get(df.fieldname)) for r in rows if r.get(df.fieldname)})
		if not names:
			continue
		try:
			field = frappe.get_meta(df.options).get_title_field()
			if not field or field == "name":
				continue
			got = {str(n): str(t).strip() for n, t in frappe.get_all(df.options, filters={"name": ["in", names[:200]]}, fields=["name", field], as_list=True) if t and str(t).strip()}
		except Exception:  # noqa: BLE001 - no title to read: each by its name
			continue
		if got:
			out[df.fieldname] = got
	return out


def _amended(action):
	"""A cancelled record made again as its form's Amend makes it: its copy, linked to it, with the values given
	changed on it as on a draft."""
	kind, name = str(action.get("type") or ""), str(action.get("amends") or "")
	was = frappe.get_doc(kind, name)
	was.check_permission("read")
	if was.docstatus != 2:
		refuse(RecordStands, doctype=kind, name=name, state="not_cancelled", wants="amend")
	if not frappe.has_permission(kind, "amend", was):
		refuse(NotAllowed, right="amend", doctype=kind, name=name)
	doc = frappe.copy_doc(was)
	doc.amended_from = was.name
	doc.docstatus = 0
	# Names held only while the rows given find theirs.
	for at, row in enumerate(doc.get_all_children()):
		row.name = f"amending-{at}"
	if action.get("values"):
		values, _rows = _rows_meant(doc, _as_held(kind, action["values"]))
		doc.update(values)
	for row in doc.get_all_children():
		if str(row.name or "").startswith("amending-"):
			row.name = None
	return doc


def _rows_meant(doc, values):
	"""A change's rows for each table, as the change means them: a list adds or changes rows; {"remove": [...]} takes
	rows out; {"all": [...]} replaces the table. Returns (the values with each table whole, each table's change as facts:
	its rows added, changed ({was, given}) and taken out, how many stay, and the titles of what they link to)."""
	out, said = dict(values or {}), {}
	for key, given in (values or {}).items():
		df = doc.meta.get_field(key)
		if not df or df.fieldtype not in frappe.model.table_fields:
			continue
		label = df.label or df.fieldname
		asked = {"rows": given} if isinstance(given, list) else given if isinstance(given, dict) else None
		if asked is None or set(asked) - {"rows", "remove", "all"} or ("all" in asked and len(asked) > 1) or not all(isinstance(asked[k], list) for k in asked):
			refuse(Misshapen, what="rows", label=label)
		meta = frappe.get_meta(df.options)
		there = list(doc.get(key) or [])
		by_name, by_idx = {r.name: r for r in there}, {int(r.idx or 0): r for r in there}
		table = {r.name: r.as_dict() for r in there}
		added, changed, removed, new = [], [], [], []

		def named(row):
			if row.get("name") not in (None, ""):
				if row["name"] not in by_name:
					refuse(Unknown, what="row", label=label, name=row["name"])
				return by_name[row["name"]]
			if row.get("idx") not in (None, ""):
				at = int(row["idx"]) if str(row["idx"]).strip().isdigit() else 0
				if at not in by_idx:
					refuse(Unknown, what="row_at", label=label, at=row["idx"], rows=len(there))
				return by_idx[at]
			return None

		def gives(row):
			return {k: v for k, v in row.items() if k not in ("idx", "name")}

		if "all" in asked:
			rows = asked["all"]
			if not all(isinstance(r, dict) for r in rows):
				refuse(Misshapen, what="rows", label=label)
			in_place = bool(there) and len(rows) == len(there) and not any(r.get("name") or r.get("idx") for r in rows)
			kept_names, whole = set(), []
			for at, row in enumerate(rows):
				old = there[at] if in_place else named(row)
				if old is None and gives(row):
					old = next((r for r in there if r.name not in kept_names and all(_same(r.get(k), v) for k, v in gives(row).items())), None)
				if old is not None:
					kept_names.add(old.name)
					if any(not _same(old.get(k), v) for k, v in gives(row).items()):
						changed.append({"was": _row_facts(table[old.name], meta, gives(row)), "given": gives(row)})
					whole.append({**table[old.name], **gives(row)})
				else:
					added.append(_row_facts(row, meta))
					whole.append(gives(row))
			removed = [_row_facts(table[r.name], meta) for r in there if r.name not in kept_names]
		else:
			gone = set()
			for one in asked.get("remove") or []:
				if isinstance(one, dict) and not (one.get("name") or one.get("idx")):
					hit = [r for r in there if one and all(_same(r.get(k), v) for k, v in one.items())]
					if not hit:
						refuse(Unknown, what="row_holding", label=label, holds=one)
				else:
					hit = [named(one if isinstance(one, dict) else {"idx": one} if str(one).strip().isdigit() else {"name": one})]
				gone.update(r.name for r in hit)
			for row in asked.get("rows") or []:
				if not isinstance(row, dict):
					refuse(Misshapen, what="rows", label=label)
				old = named(row)
				if old is not None and old.name in gone:
					refuse(Misshapen, what="row_twice", label=label)
				if old is not None:
					if any(not _same(old.get(k), v) for k, v in gives(row).items()):
						changed.append({"was": _row_facts(table[old.name], meta, gives(row)), "given": gives(row)})
					table[old.name] = {**table[old.name], **gives(row)}
				elif not any(r.name not in gone and gives(row) and all(_same(r.get(k), v) for k, v in gives(row).items()) for r in there):
					added.append(_row_facts(row, meta))
					new.append(gives(row))
			removed = [_row_facts(table[r.name], meta) for r in there if r.name in gone]
			whole = [table[r.name] for r in there if r.name not in gone] + new
		for at, row in enumerate(whole, 1):
			row["idx"] = at
		out[key] = whole
		if added or changed or removed:
			said[df.fieldname] = {"added": added, "changed": changed, "removed": removed, "stay": len(there) - len(removed), **({"titles": titles} if (titles := _titles(meta, [*added, *(c["was"] for c in changed), *(c["given"] for c in changed), *removed])) else {})}
	return out, said


def _one(action):
	do = action.get("do")
	from caffyne_connect import kernel

	if do in kernel.READS or (do == "call" and not kernel._writes({**action, "doctype": action.get("type")})):
		return {"read": kernel.read({**action, "doctype": action.get("type")})}
	if do not in DOES:
		refuse(Unsaid, needs="do", one_of=list(DOES))
	if do == "call":
		return _called_in_batch(action)
	if do == "make":
		making = frappe.local.flags.caffyne_making
		given = _files_put(action.get("type"), action.get("values"))
		doc = _amended({**action, "values": given}) if action.get("amends") else _build({**action, "values": given})
		frappe.local.caffyne_built = doc
		filled = _filled(doc, action.get("fill"))
		_python_checked(doc)
		pressed = list(doc.flags.get("caffyne_pressed") or [])
		frappe.local.flags.caffyne_made_with = None
		saved = _save(doc, sending=(lambda name: making.update(sent_as=str(name))) if making else None)
		filed = _filed(action.get("values"), given)
		on_the_way = [{"doctype": dt, "name": dn} for dt, dn in doc.flags.get("caffyne_made_on_the_way") or []]
		# Records the site made along with this one belong to this make.
		made_with = [{"type": dt, "name": dn} for dt, dn in frappe.local.flags.get("caffyne_made_with") or []]
		frappe.local.flags.caffyne_made_with = None
		ways = _ways_facts(saved.doctype)
		return {**_record(saved), "did": "made", **({"pressed": pressed} if pressed else {}), **({"filled": filled} if filled else {}), **({"files": filed} if filed else {}),
			**({"made_on_the_way": on_the_way} if on_the_way else {}), **({"made_with": made_with} if made_with else {}), **({"ways": ways} if ways else {})}
	kind, name = action.get("type"), action.get("name")
	if not kind or not name:
		refuse(Unsaid, needs="record", do=do)
	doc = frappe.get_doc(kind, name)
	# Read permission first.
	doc.check_permission("read")
	_as_shown(doc, action.get("modified"), _sets(action))
	if do == "change":
		if doc.docstatus == 1:
			return _updated_after_submit(doc, action)
		if doc.docstatus != 0:
			refuse(RecordStands, doctype=kind, name=name, state="cancelled", wants="change")
		given = _files_put(kind, action.get("values") or {})
		filed = _filed(action.get("values"), given)
		values, rows = _rows_meant(doc, _with_parts_changed(doc, _as_held(kind, given), action.get("edits")))
		# A value the record already holds is no change.
		held = [k for k, v in values.items() if _holds_already(doc, k, v)]
		values = {k: v for k, v in values.items() if k not in held}
		if held and not values and not rows and not action.get("edits"):
			return {**_record(doc), "did": "unchanged", "already": held}
		before = {df.fieldname: doc.get(df.fieldname) for df in doc.meta.fields if df.fieldtype not in frappe.model.no_value_fields and df.fieldtype not in frappe.model.table_fields}
		# What its save moves with nothing given is not part of this change.
		idle = _moved_by_its_own_save(doc, before) if frappe.local.flags.caffyne_try is not None else {}
		doc.update(values)
		_tables_its_buttons_fill(doc, given)
		frappe.local.caffyne_built = doc
		_python_checked(doc)
		saved = _form(doc, "Save")
		moved = {k: v for k, v in _moved_by_the_save(saved, before, values).items() if k not in idle}
		return {**_record(saved), "did": "changed", **({"rows": rows} if rows else {}), **({"files": filed} if filed else {}), **({"moved": moved} if moved else {})}
	if do == "assign":
		return _assigned(doc, action)
	if do == "comment":
		return _commented(doc, action)
	if do in RECORD_ACTS:
		return RECORD_ACTS[do](doc, action)
	if do == "submit" and doc.docstatus == 1:
		return {**_record(doc), "did": "submitted", "already": True}
	if do in ("submit", "cancel"):
		# Only where the form offers the action (flow.py).
		from caffyne_connect.flow import refuse_unless_offered

		refuse_unless_offered(doc, do)
	if do == "submit":
		_form(doc, "Submit")
		return _came_to(doc, 1, "submitted")
	if do == "cancel":
		from frappe.desk.form.save import cancel

		cancel(kind, name)
		return _came_to(doc, 2, "cancelled")
	if do == "delete":
		_links_now()
		frappe.delete_doc(kind, name)
		_links_kept(doc)
		return {"type": kind, "name": name, "did": "deleted"}
	from frappe.model.workflow import apply_workflow

	from caffyne_connect.flow import refuse_a_step_not_theirs

	refuse_a_step_not_theirs(doc, str(action.get("action") or ""))
	apply_workflow(doc, str(action.get("action") or ""))
	return {**_record(doc), "did": "moved"}


def _assigned(doc, action):
	"""Assigns the record, as the form's Assign To does. to: user IDs; note: what it says."""
	from frappe.desk.form.assign_to import add

	to = action.get("to")
	to = frappe.parse_json(to) if isinstance(to, str) and to.startswith("[") else ([to] if isinstance(to, str) else to)
	to = [str(x) for x in to or [] if str(x or "").strip()]
	if not to:
		refuse(Unsaid, needs="to", do="assign")
	served(add, args={"doctype": doc.doctype, "name": doc.name, "assign_to": to, "description": str(action.get("note") or "")})
	return {"type": doc.doctype, "name": doc.name, "did": "assigned", "assigned": to}


def _commented(doc, action):
	"""Comments on the record, as the form's comment box does."""
	from frappe.desk.form.utils import add_comment

	text = str(action.get("text") or "").strip()
	if not text:
		refuse(Unsaid, needs="text", do="comment")
	user = frappe.session.user
	served(add_comment, reference_doctype=doc.doctype, reference_name=doc.name, content=frappe.utils.escape_html(text), comment_email=user,
		comment_by=frappe.utils.get_fullname(user))
	return {"type": doc.doctype, "name": doc.name, "did": "commented"}


def _called_in_batch(action):
	"""A method that changes data, called in a batch as the person: a whitelisted method; a record's own (type and name
	given, a method of the record) as its form runs it; or a function about a record (type and name given, a dotted
	path, its arguments as given), held to what a routine's grant lets it do with that record. With `values`, a record
	the call gives back unsaved is saved as its form saves a new one, with these values (`made`)."""
	from caffyne_connect import kernel

	own = kernel.own_method(action.get("method"))
	if own is not None:
		return {"type": action.get("type"), "name": action.get("name"), "did": "called", "result": kernel.own_run(own, action.get("args"))}
	args = frappe.parse_json(action.get("args")) if isinstance(action.get("args"), str) else (action.get("args") or {})
	if action.get("type") and action.get("name"):
		from caffyne_connect import grants, routine

		routine._kind(action["type"], routine=routine.a_routine(frappe.local.flags.caffyne_try is not None))
		grants.calls(action["type"])
		if "." in str(action.get("method") or ""):
			fn = _function(action["method"])
		else:
			fn, args = _runs_a_records_method(), {"dt": action["type"], "dn": action["name"], "method": action.get("method"), "args": frappe.as_json(args)}
	else:
		fn = _function(action.get("method"))
	noted = frappe.local.caffyne_saved
	before = len(noted or [])
	# Where a record's own method puts the record it ran on: one list for each call of a batch.
	frappe.response["docs"] = []
	result = _answer(served(fn, **args))
	# A record's own method run on the record as given (run_doc_method's docs: a tool's form, never saved): the record
	# as the method left it, for its next method.
	after = frappe.response.pop("docs", None) if isinstance(args, dict) and args.get("docs") else None
	frappe.response.pop("docs", None)
	frappe.response.pop("docinfo", None)
	made = _made_by_the_call(result, action["values"]) if isinstance(action.get("values"), dict) else None
	# What the site saved while this call ran, each document once, and what its own code caught.
	mine = {(d, n) for _w, d, n in list(noted or [])[before:]}
	saved = [one for one in said_saved(noted) if (one["doctype"], one["name"]) in mine] if noted is not None else []
	record = frappe.parse_json(frappe.as_json(after[0])) if isinstance(after, list) and after else None
	return {"type": action.get("type"), "name": action.get("name"), "did": "called", "result": None if made else result, "saved": saved[:30], **({"record": record} if record else {}),
		**({"more_saved": len(saved) - 30} if len(saved) > 30 else {}), **(caught_said(noted) if noted is not None else {}), **({"made": made} if made else {})}


def _made_by_the_call(result, values):
	"""A record a call gave back unsaved, saved as its form saves a new one with these values, read whole; None where it
	gave back none."""
	from frappe.model.document import Document

	from caffyne_connect.routine import _as_held, _save, record

	if not (isinstance(result, Document) or (isinstance(result, dict) and result.get("doctype") and not frappe.db.exists(result.get("doctype"), result.get("name") or ""))):
		return None
	new = result if isinstance(result, Document) else frappe.get_doc(result)
	if not new.is_new() and frappe.db.exists(new.doctype, new.name):
		return None
	if values:
		new.update(_as_held(new.doctype, values, made=True))
	saved = _save(new)
	return record(saved.doctype, saved.name)


def _renamed(doc, action):
	"""Renames the record, as its form's title does (frappe.client.rename_doc). merge: into the record of that name."""
	from frappe.client import rename_doc

	new = str(action.get("new_name") or "").strip()
	if not new:
		refuse(Unsaid, needs="new_name", do="rename")
	_links_now()
	got = served(rename_doc, doctype=doc.doctype, old_name=doc.name, new_name=new, merge=bool(action.get("merge")))
	_links_kept(doc)
	return {"type": doc.doctype, "name": str(got or new), "did": "renamed", "was": doc.name}


def _links_now():
	"""Frappe keeps which kinds a dynamic link names once a request; a rename or delete later in a batch reads them again
	when anything was written since they were read, so it sees what the batch wrote before it."""
	at = _writes_so_far()
	if at is None or getattr(frappe.local, "caffyne_links_at", None) != at:
		frappe.local.dynamic_link_map = None


def _links_kept(doc):
	"""After a rename or delete: what it wrote changes no kind a dynamic link names, unless the record is a kind itself."""
	frappe.local.caffyne_links_at = _writes_so_far() if doc.doctype != "DocType" else None


def _writes_so_far():
	writes = getattr(frappe.db, "transaction_writes", None)
	return None if writes is None else (id(frappe.db), writes)


def _tagged(doc, action):
	"""Adds a tag to the record, or takes it off (remove), as the form's tags do; needs the right to change it."""
	from frappe.desk.doctype.tag.tag import add_tag, remove_tag

	tag = str(action.get("tag") or "").strip()
	if not tag:
		refuse(Unsaid, needs="tag", do="tag")
	doc.check_permission("write")
	if action.get("remove"):
		served(remove_tag, tag=tag, dt=doc.doctype, dn=doc.name)
	else:
		served(add_tag, tag=tag, dt=doc.doctype, dn=doc.name)
	return {"type": doc.doctype, "name": doc.name, "did": "untagged" if action.get("remove") else "tagged", "tag": tag}


def _shared(doc, action):
	"""Shares the record with a user (read, write, submit, share), or stops sharing it (remove), as the form's Share
	does."""
	import frappe.share

	user = str(action.get("user") or "").strip()
	everyone = 1 if action.get("everyone") else 0
	if not user and not everyone:
		refuse(Unsaid, needs="user", do="share")
	if action.get("remove"):
		for right in ("read", "write", "submit", "share"):
			served(frappe.share.set_permission, doctype=doc.doctype, name=doc.name, user=user, permission_to=right, value=0, everyone=everyone)
		return {"type": doc.doctype, "name": doc.name, "did": "unshared", "user": user}
	rights = {r: 1 if action.get(r) else 0 for r in ("write", "submit", "share")}
	served(frappe.share.add, doctype=doc.doctype, name=doc.name, user=user or None, read=1, everyone=everyone, notify=1 if action.get("notify") else 0, **rights)
	return {"type": doc.doctype, "name": doc.name, "did": "shared", "user": user}


def _followed(doc, action):
	"""Follows the record, or stops following it (remove), as the person, as the form's Follow does."""
	import inspect

	from frappe.desk.form import document_follow

	fn = document_follow.unfollow_document if action.get("remove") else document_follow.follow_document
	args = {"doctype": doc.doctype, "doc_name": doc.name}
	if "user" in inspect.signature(fn).parameters:
		args["user"] = frappe.session.user
	served(fn, **args)
	return {"type": doc.doctype, "name": doc.name, "did": "unfollowed" if action.get("remove") else "followed"}


def _attached(doc, action):
	"""Attaches a file sent with the batch (files, by its name) to the record, as the form's Attach does."""
	import base64

	name = str(action.get("file") or "")
	given = (frappe.local.flags.caffyne_files or {}).get(name)
	if not isinstance(given, dict):
		refuse(Unsaid, needs="file", do="attach")
	doc.check_permission("write")
	private = action.get("private")
	f = frappe.get_doc({"doctype": "File", "file_name": name, "attached_to_doctype": doc.doctype, "attached_to_name": doc.name,
		"is_private": (0 if doc.meta.make_attachments_public else 1) if private is None else (1 if private else 0),
		"content": base64.b64decode(str(given.get("content") or ""))})
	f.insert()
	return {"type": doc.doctype, "name": doc.name, "did": "attached", "file": f.name, "file_url": f.file_url}


RECORD_ACTS = {"rename": _renamed, "tag": _tagged, "share": _shared, "follow": _followed, "attach": _attached}


def _holds_already(doc, key, value):
	"""Whether a draft already holds a value given for one of its own fields."""
	df = doc.meta.get_field(key)
	if not df or df.fieldtype in frappe.model.table_fields or isinstance(value, (list, dict)):
		return False
	now = doc.get(key)
	try:
		if df.fieldtype == "Date":
			return bool(now) and bool(value) and frappe.utils.getdate(now) == frappe.utils.getdate(value)
		if df.fieldtype == "Datetime":
			return bool(now) and bool(value) and frappe.utils.get_datetime(now) == frappe.utils.get_datetime(value)
		if df.fieldtype in ("Int", "Check"):
			return frappe.utils.cint(now) == frappe.utils.cint(value)
		if df.fieldtype in frappe.model.float_like_fields:
			return value not in (None, "") and abs(frappe.utils.flt(now) - frappe.utils.flt(value)) < 1e-9
	except Exception:  # noqa: BLE001 - a value its type cannot read is a change, as given
		return False
	return str(now if now is not None else "") == str(value if value is not None else "")


def _files_put(kind, values):
	"""A file sent with the batch, given by name as a file field's value: kept on the site as the kind's form keeps one,
	and its address put in the field."""
	files = frappe.local.flags.caffyne_files
	if not files or not kind or not isinstance(values, dict):
		return values
	meta = frappe.get_meta(kind)
	out = dict(values)
	for key, value in values.items():
		df = meta.get_field(key)
		if df and df.fieldtype in ("Attach", "Attach Image") and isinstance(value, str) and isinstance(files.get(value), dict):
			out[key] = _kept_file(value, files[value], meta)
			out.update({k: v for k, v in _sized(key, files[value], meta).items() if k not in values})
	return out


# The room Frappe's print editor fits a picture into.
PICTURE_ROOM = (200, 80)


def _sized(key, given, meta):
	"""A picture's size, where its kind keeps one (`<field>_width`, `<field>_height`), fitted as Frappe's print editor
	fits it."""
	import base64
	import io

	fields = [meta.get_field(f"{key}_{side}") for side in ("width", "height")]
	if not all(df and df.fieldtype in ("Float", "Int", "Currency", "Percent") for df in fields):
		return {}
	try:
		from PIL import Image

		with Image.open(io.BytesIO(base64.b64decode(str(given.get("content") or "")))) as im:
			width, height = im.size
	except Exception:
		return {}
	if not width or not height:
		return {}
	most_wide, most_high = PICTURE_ROOM
	wide = min(width, most_wide)
	high = wide * height / width
	if high > most_high:
		high, wide = most_high, most_high * width / height
	return {fields[0].fieldname: round(wide, 1), fields[1].fieldname: round(high, 1)}


def _filed(asked, given):
	if not isinstance(asked, dict) or not isinstance(given, dict) or asked is given:
		return {}
	return {k: v for k, v in given.items() if k in asked and asked.get(k) != v}


def _kept_file(name, given, meta):
	import base64

	kept = frappe.local.flags.caffyne_files_kept
	if kept is None:
		kept = frappe.local.flags.caffyne_files_kept = {}
	if name not in kept:
		f = frappe.get_doc({"doctype": "File", "file_name": name, "folder": "Home/Attachments", "is_private": 0 if meta.make_attachments_public else 1,
		                    "content": base64.b64decode(str(given.get("content") or ""))})
		f.insert()
		kept[name] = f.file_url
	return kept[name]


def _updated_after_submit(doc, action):
	"""A submitted record changed as its form does: allow-on-submit fields through the form's Update, and rows through
	the record's own way (_rows_way). Read back."""
	values = _as_held(doc.doctype, action.get("values") or {})
	open_after = [df.fieldname for df in doc.meta.fields if df.allow_on_submit and df.fieldtype not in frappe.model.no_value_fields]
	tables_of = [df.fieldname for df in doc.meta.fields if df.fieldtype in frappe.model.table_fields]
	open_rows = {}
	for key in tables_of:
		columns = [c.fieldname for c in frappe.get_meta(doc.meta.get_field(key).options).fields if c.allow_on_submit]
		if columns:
			open_rows[key] = columns
	may = open_after + [f"{t}.{c}" for t, cs in open_rows.items() for c in cs]
	ways = {key: _rows_way(doc, key) for key in tables_of if key in values}
	may += [f"{key} (its rows, by {w[0].rsplit('.', 1)[-1]})" for key, w in ways.items() if w]
	held = [f for f in values if f not in open_after and f not in open_rows and not ways.get(f)]
	if held or action.get("edits"):
		refuse(RecordStands, doctype=doc.doctype, name=str(doc.name), state="submitted", fields=held, may=list(may))
	tables, rows_said = _rows_meant(doc, {k: v for k, v in values.items() if k in tables_of})
	by_way = {}
	for key, rows in tables.items():
		there = {r.name: r for r in doc.get(key) or []}
		names = [r.get("name") for r in rows]
		moved_rows = [(row, [c for c, v in row.items() if c not in ("idx", "name") and c in frappe.get_meta(there[row["name"]].doctype).get_valid_columns() and not _same(there[row["name"]].get(c), v)]) for row in rows if row.get("name") in there]
		reshaped = len(rows) != len(there) or set(names) != set(there)
		closed = [c for _, moved in moved_rows for c in moved if c not in open_rows.get(key, [])]
		if (reshaped or closed) and ways.get(key):
			by_way[key] = rows
			continue
		if reshaped:
			refuse(RecordStands, doctype=doc.doctype, name=str(doc.name), state="submitted", rows_of=key, may=list(may))
		if closed:
			refuse(RecordStands, doctype=doc.doctype, name=str(doc.name), state="submitted", fields=[f"{key}.{c}" for c in dict.fromkeys(closed)], may=list(may))
		for row, moved in moved_rows:
			for c in moved:
				there[row["name"]].set(c, row[c])
	for key, rows in by_way.items():
		_rows_changed_its_way(doc, key, rows, ways[key])
	if by_way:
		doc = frappe.get_doc(doc.doctype, doc.name)
	rest = {k: v for k, v in values.items() if k not in tables_of}
	if rest or (set(tables) - set(by_way)):
		doc.update(rest)
		doc = _form(doc, "Update")
	return {**_record(doc), "did": "changed", **({"rows": rows_said} if rows_said else {})}


def _rows_way(doc, key):
	"""The record's own way of changing a table's rows once submitted (an order's Update Items): (path, function,
	{record, kind, table, rows}), or None."""
	from caffyne_connect.routine import _kind_arg, _offered

	try:
		offered = _offered(doc.doctype)
	except Exception:  # noqa: BLE001 - a kind whose offers cannot be read: no way
		return None
	tables = {df.fieldname for df in doc.meta.fields if df.fieldtype in frappe.model.table_fields}
	for o in offered:
		if o.get("own") or o.get("workflow") or not o.get("record"):
			continue
		try:
			fn = _function(o["method"])
			params = inspect.signature(inspect.unwrap(fn)).parameters.values()
		except Exception:  # noqa: BLE001 - not a function its rows go through
			continue
		names = [p.name for p in params]
		kind = _kind_arg(o["record"], names)
		if not kind:
			continue
		table = next((p.name for p in params if p.default is not p.empty and p.default in tables), "")
		left = [p.name for p in params if p.default is p.empty and p.name not in (o["record"], kind, table) and p.kind not in (p.VAR_POSITIONAL, p.VAR_KEYWORD)]
		if table and len(left) == 1:
			return o["method"], fn, {"record": o["record"], "kind": kind, "table": table, "rows": left[0]}
	return None


def _row_keys(fn, columns):
	"""The keys a row way opens a row by that are not columns of the row, read from its code."""
	try:
		code = inspect.getsource(inspect.unwrap(fn))
	except Exception:  # noqa: BLE001 - code not readable: only the row's columns are given
		return []
	keys = re.findall(r"get_doc\([^()]*?\w+\.get\(\s*[\"'](\w+)[\"']\s*\)", code) + re.findall(r"get_doc\([^()]*?\w+\[\s*[\"'](\w+)[\"']\s*\]", code)
	return [k for k in dict.fromkeys(keys) if k not in columns]


def _rows_changed_its_way(doc, key, rows, way):
	"""A submitted record's rows changed through its own way, then read back; a value not held after is refused."""
	path, fn, args = way
	before = {r.name: r for r in doc.get(key) or []}
	meta = frappe.get_meta(doc.meta.get_field(key).options)
	columns = set(meta.get_valid_columns())
	keys = _row_keys(fn, columns)
	sent = []
	for row in rows:
		one = {c: v for c, v in row.items() if c in columns or c == "name"}
		if row.get("name"):
			one.update({k: row["name"] for k in keys})
		else:
			one.pop("name", None)
		sent.append(one)
	given = {args["record"]: doc.name, args["kind"]: doc.doctype, args["table"]: key, args["rows"]: frappe.as_json(sent, indent=None)}
	served(fn, **given)
	after = {r.name: r for r in frappe.get_doc(doc.doctype, doc.name).get(key) or []}
	for row in rows:
		if not row.get("name"):
			continue
		got = after.get(row["name"])
		was = before.get(row["name"])
		asked = [c for c, v in row.items() if c in columns and c not in ("idx", "name") and was is not None and not _same(was.get(c), v)]
		wrong = [c for c in asked if got is None or not _same(got.get(c), row[c])]
		if wrong:
			refuse(Unsettled, what="row_after", doctype=doc.doctype, name=str(doc.name), method=path.rsplit(".", 1)[-1], row=row.get("idx") or row["name"], table=key, fields=wrong)


class NoScripts(frappe.ValidationError):
	"""A Server Script made or changed on a site that runs none, so it would never run. facts: {}."""


def records(actions, key="", upto=None, agreed=None, files=None, in_background=0, tell="", steps=None):
	"""Applies these actions as the signed-in user, once, all or none, and reads back what was saved. key: idempotency
	key. upto: the approval level (1 submitted, 0 drafts, -1 no writes). agreed: [{at, shown?}], the user's yes on the
	card. files: {name: {type, content}}. actions: [{do, type, name?, from?, values?, action?, to?, note?, text?}].
	in_background: queue it once as a job under the same level (job, job_stop; made and of while it runs); tell: the
	Caffyne endpoint for its progress. steps: told each place's answer as it goes (kernel.Steps); a background batch
	runs as the kernel's job (kernel.in_job)."""
	from caffyne_connect.api import at_the_end, putting_back

	put_back = putting_back()
	try:
		if int(in_background or 0):
			from caffyne_connect.kept import once

			given = {"actions": actions, "agreed": agreed, "files": files}
			out = once(key, lambda: _queue(given, key, tell))
		else:
			_files_given(files)
			out = _records(actions, key, upto, agreed, steps)
	except BaseException:
		put_back()
		raise
	finally:
		# The record being built is the write's own, never the next call's.
		frappe.local.caffyne_built = None
	at_the_end(put_back)
	return out


KERNEL_JOB = "caffyne_connect.kernel.in_job"


def records_in_job(actions=None, agreed=None, files=None, steps=None):
	"""A queued write, run in its job as the person (in_job): its key was spent on queueing it."""
	_files_given(files)
	return _records(actions, "", None, agreed, steps)


def _files_given(files):
	if files:
		files = frappe.parse_json(files) if isinstance(files, str) else files
		frappe.local.flags.caffyne_files = files if isinstance(files, dict) else None
		frappe.local.flags.caffyne_files_kept = None


def _records(actions, key, upto, agreed, hook=None):
	actions = frappe.parse_json(actions) if isinstance(actions, str) else actions
	if not actions or not isinstance(actions, list) or not all(isinstance(a, dict) for a in actions):
		refuse(Unsaid, needs="actions")
	if any(a.get("do") in ("make", "change") and a.get("type") == "Server Script" for a in actions):
		from frappe.utils.safe_exec import is_safe_exec_enabled

		if not is_safe_exec_enabled():
			refuse(NoScripts)
	if upto not in (None, ""):
		frappe.local.flags.caffyne_upto = clamped(upto)
	making = _agreeing(actions, agreed)
	frappe.local.flags.caffyne_carded = bool(frappe.parse_json(agreed) if isinstance(agreed, str) and agreed else agreed)
	# The documents these actions target: never deleted under a limit unless approved.
	frappe.local.flags.caffyne_asked = [*(frappe.local.flags.caffyne_asked or []), *((str(a["type"]), str(a["name"])) for a in actions if a.get("type") and a.get("name") and not _is_ref(a["name"]))]

	def go():
		done = []
		# Records what the site saves while the actions run; a background batch's job keeps them as it goes.
		by_job = getattr(frappe.local, "caffyne_saved", None)
		frappe.local.caffyne_saved = by_job if isinstance(by_job, _JobNoted) else Noted()
		# Every approved document is checked and locked before any action runs.
		# A record named by an earlier command's answer is made in this batch: nothing shown to check first.
		steps = [(at, _shown_first, a) for at, a in enumerate(actions, 1) if a.get("modified") and a.get("do") != "make" and not _is_ref(a.get("name"))]
		steps += [(at, _one, {**a, "modified": ""}) for at, a in enumerate(actions, 1)]
		# After a refusal the rest are still tried, each undone alone, so the refusal names every cause at once.
		refusals, went, first = [], [], None
		# Where the site committed its own work at once (saves_at_once): all or none holds up to that command, which
		# then runs by itself with its own commit, and the rest go on together after it.
		cut = []

		def by_itself(action, at):
			ends.undo(f"caffyne_try_{at}")
			from caffyne_connect.kept import partly

			partly(done)
			with apart():
				frappe.db.commit()
				out = _one(action)
			frappe.db.savepoint("caffyne_act")
			cut.append(at)
			return {**out, "saved_at_once": True} if isinstance(out, dict) else out

		for at, step, action in steps:
			frappe.local.message_log = []
			# A command naming an earlier one's answer waits when that one was refused.
			waits = hook.waits_on(actions[at - 1]) if step is _one and hook is not None else None
			if waits is not None:
				refusals.append(at)
				hook.waited(at, waits)
				continue
			held = making.get(at) if step is _one else None
			frappe.local.flags.caffyne_making = held if held and not held.get("named") else None
			frappe.local.caffyne_built = None
			if step is _one and len(actions) > 1:
				frappe.db.savepoint(f"caffyne_try_{at}")
			try:
				if hook is not None:
					# The first check reads a record and the fields it sets, never their values: a value naming an
					# earlier command's answer is filled at its own step, once that command has gone.
					action = hook.place(action, at) if step is _one else hook.place(_unvalued(action), at)
					if held and held.get("named") and action.get("name"):
						_agreed_named(held, action)
				out = step(action)
				if step is _one and len(actions) > 1 and not refusals and wants_its_own_commit() and _a_try() is None:
					out = by_itself(action, at)
				if step is _one:
					if hook is not None:
						hook.went(at, out)
					done.append(out)
					went.append(at)
					_job_progress(len(went), len(actions))
			except Exception as err:  # noqa: BLE001 - one refused: none of them is kept
				if step is _one and len(actions) > 1 and not refusals and wants_its_own_commit() and _a_try() is None:
					out = by_itself(action, at)
					if hook is not None:
						hook.went(at, out)
					done.append(out)
					went.append(at)
					_job_progress(len(went), len(actions))
					continue
				if hook is not None:
					hook.refused(at, err)
				refused(err)
				if first is None:
					first = (action, at, err, said_when_ended(frappe.local.caffyne_saved, err))
				if step is _one and len(actions) > 1 and _another_may_go(err):
					ends.undo(f"caffyne_try_{at}")
					refusals.append(at)
					continue
				_refused_whole(first)
		if refusals:
			if cut:
				# What went before the site's own commit is kept whatever comes after: said with the refusal.
				frappe.response["kept_before"] = {"at": cut[0], "done": done[: cut[0] - 1]}
			_refused_whole(first)
		# The saved documents are not returned to a form.
		frappe.response.pop("docs", None)
		frappe.response.pop("docinfo", None)  # the form sidebar's side of the same answer
		frappe.response.pop("beyond", None)  # a refusal the site's own code caught and continued past
		from caffyne_connect import rights

		rights.managing_kept("caffyne_act")
		moved = moves(frappe.local.caffyne_saved)
		saved, frappe.local.caffyne_saved = list(frappe.local.caffyne_saved or []), None
		return done, saved, moved

	from caffyne_connect.kept import once

	return once(key, lambda: _kept_records(actions, go))


def _is_ref(value):
	from caffyne_connect.kernel import _is_ref as is_ref

	return is_ref(value)


def _agreed_named(held, action):
	"""The card's yes for a command named by an earlier one's answer, given to the record it names."""
	name = str(action["name"])
	frappe.local.flags.caffyne_agreed = [*(frappe.local.flags.caffyne_agreed or []), {"doctype": held["doctype"], "name": name, "state": held["state"], "own": held["own"]}]
	frappe.local.flags.caffyne_asked = [*(frappe.local.flags.caffyne_asked or []), (held["doctype"], name)]


def _another_may_go(err):
	"""Whether, after this refusal, the batch's other actions are still tried: a refusal of the record itself (what it
	holds or links to), never of the call (its bound, scope or access) or a concurrent change."""
	if isinstance(err, (frappe.TimestampMismatchError, frappe.PermissionError, BeyondTheBound)) or not isinstance(err, frappe.ValidationError):
		return False
	from caffyne_connect.api import refusal_cause

	return refusal_cause(err) in ("site", "fault", "missing")


def _refused_whole(first):
	"""Undoes the batch and refuses it with its first refusal, its kind kept; each command's own refusal, and which
	wait on one refused, are the kernel's answer."""
	_action, _at, err, moved = first
	frappe.response.update(_said_moves(moved))
	frappe.local.caffyne_saved = None
	ends.undo("caffyne_act")
	frappe.local.message_log = []
	raise err


def _job_progress(went, of):
	"""In a background write, how far it is, for whoever asks the job's state."""
	job = frappe.local.flags.get("caffyne_job")
	if job and of > 1:
		_job_put(job, made=went, of=of)


def only_notes(doctype, name, about):
	"""Whether a document the site created during a write is only a note about the written ones, judged by behaviour: a
	log table, or an unsubmitted record on their timeline that reaches no other user."""
	from caffyne_connect.transaction import _not_undone

	if f"tab{doctype}" in _not_undone(frappe.db):
		return True
	meta = frappe.get_meta(doctype)
	if meta.is_submittable or meta.issingle:
		return False
	row = frappe.db.get_value(doctype, name, "*", as_dict=True)
	if not row:
		return True  # deleted again within the write: nothing to act on
	if int(row.get("docstatus") or 0) == 1:
		return False
	me = frappe.session.user
	if any(f.fieldtype == "Link" and f.options == "User" and row.get(f.fieldname) and row.get(f.fieldname) != me for f in meta.fields):
		return False
	values = {str(v) for v in row.values() if isinstance(v, str)}
	return any(str(d) in values and _names(values, str(n)) for d, n in about)


def _names(values, name):
	"""Whether a document's values name a record."""
	return name in values or any(v.endswith(" " + name) for v in values)


def _moved_by_its_own_save(doc, before):
	"""The fields a record's own save moves when nothing is given; {} where that save is refused."""
	kept = _request_state()
	frappe.db.savepoint("caffyne_idle")
	try:
		return _moved_by_the_save(_form(frappe.get_doc(doc.doctype, doc.name), "Save"), before, {})
	except Exception:  # noqa: BLE001 - a save refused with nothing given: nothing of it is set aside
		return {}
	finally:
		ends.undo("caffyne_idle")
		kept()


def _request_state():
	"""Holds this request's connector state; the function returned puts it back in place."""
	import copy

	local = frappe.local
	names = [k for k in list(local.flags) if str(k).startswith("caffyne_")]
	attrs = [k for k in dir(local) if k.startswith("caffyne_")] if hasattr(local, "__dir__") else []

	def shot(v):
		if isinstance(v, (list, dict, set)):
			try:
				return ("in_place", v, copy.copy(v))
			except Exception:  # noqa: BLE001 - kept as it is
				return ("as_is", v, None)
		return ("as_is", v, None)

	flags = {k: shot(local.flags.get(k)) for k in names}
	others = {k: shot(getattr(local, k, None)) for k in attrs}
	messages = list(getattr(local, "message_log", None) or [])
	response = dict(getattr(local, "response", None) or {})

	def back(kind, v, held):
		if kind == "in_place":
			if isinstance(v, list):
				v[:] = held
			else:
				v.clear()
				v.update(held)
		return v

	def put_back():
		for k in [k for k in list(local.flags) if str(k).startswith("caffyne_") and k not in flags]:
			local.flags.pop(k, None)
		for k, (kind, v, held) in flags.items():
			local.flags[k] = back(kind, v, held)
		for k, (kind, v, held) in others.items():
			setattr(local, k, back(kind, v, held))
		local.message_log = messages
		if getattr(local, "response", None) is not None:
			local.response.clear()
			local.response.update(response)

	return put_back


def _moved_by_the_save(doc, before, given):
	"""The values a change's save set beyond those given, by field, as the record holds them."""
	out = {}
	for field, was in before.items():
		if field in given or field in ("modified", "modified_by"):
			continue
		now = doc.get(field)
		if not now and not was:
			continue
		if isinstance(now, (int, float)) and isinstance(was, (int, float)):
			if abs(float(now) - float(was)) < 1e-9:
				continue
		elif str(now) == str(was):
			continue
		out[field] = now
		if len(out) >= 20:
			break
	return out


def _kept_records(actions, go):
	frappe.db.savepoint("caffyne_act")
	# All or none: nothing inside may commit.
	from caffyne_connect import rights

	rights.begin()
	with together(len(actions) > 1):
		done, saved, moved = go()
	people = rights.people_moved()
	changed = rights.said(rights.kept(rights.moved(), bool(frappe.local.flags.get("caffyne_carded")), "caffyne_act", people), people)
	asked = {(a.get("type"), str(a.get("name"))) for a in actions} | {(d.get("type"), str(d.get("name"))) for d in done}
	asked |= {(w.get("type"), str(w.get("name"))) for d in done for w in d.get("made_with") or []}
	also, seen = [], set()
	for what, doctype, name in saved:
		if (doctype, name) in asked or (doctype, name) in seen or frappe.get_meta(doctype).istable or only_notes(doctype, name, asked):
			continue
		seen.add((doctype, name))
		if what == "made":
			also.append({"type": doctype, "name": name})
	kept = [(d.get("type"), d.get("name")) for d in done if d.get("did") != "deleted"]
	sources = made_from(actions, done)
	counts = {}
	for x in also:
		counts[x["type"]] = counts.get(x["type"], 0) + 1
	made_also = {"the_site_also_made": also[:20], "the_site_also_made_counts": counts} if also else {}
	return {"done": done, **made_also, **({"made_from": sources} if sources else {}), "as_left": left(saved, kept), **_said_moves(moved), **changed}


def made_from(actions, done):
	"""The records the new ones were made from, as they stand after the write, as facts: each one's states and the
	figures and states its site keeps itself (read-only), the rows its maker left out where the form lets the person
	choose, and its form's ways."""
	from caffyne_connect.routine import _made_from

	names = {i: d.get("name") for i, d in enumerate(done, 1) if isinstance(d, dict) and d.get("did") == "made"}
	kinds, left = {}, {}
	for at, a in enumerate(actions, 1):
		source = a.get("from") if a.get("do") == "make" and isinstance(a.get("from"), dict) else None
		if not source or not source.get("sources"):
			continue
		try:
			of = _made_from(str(source.get("method") or ""), source.get("type") or source.get("doctype"))
		except Exception:  # noqa: BLE001 - a source this write could not name: it made nothing from it
			continue
		for n in source.get("sources") or []:
			name = names.get(n["from"] + 1) if _is_ref(n) else n
			if name and str(name) not in kinds.setdefault(of, []):
				kinds[of].append(str(name))
			if name and not source.get("rows") and names.get(at) and isinstance(done[at - 1], dict) and done[at - 1].get("type"):
				left.setdefault((of, str(name)), []).extend(_rows_left(of, str(name), str(source.get("method") or ""), done[at - 1]["type"], names[at]))
	out = []
	for of, ns in list(kinds.items())[:10]:
		meta = frappe.get_meta(of)
		ways = _ways_facts(of)
		kept = [df.fieldname for df in meta.fields if df.read_only and not df.hidden and df.fieldtype in ("Select", "Currency", "Float", "Percent", "Int")]
		fields = list(dict.fromkeys(["name", "docstatus", *(["status"] if meta.has_field("status") else []), *kept]))
		try:
			rows = frappe.get_list(of, filters={"name": ["in", ns[:20]]}, fields=fields, limit_page_length=0)
		except Exception:  # noqa: BLE001 - a kind the user may not read: omitted
			continue
		for r in rows:
			out_ = left.get((of, str(r.name)))
			out.append({"type": of, "name": str(r.name), "values": dict(r), **({"rows_left_out": out_[:10]} if out_ else {}), **({"ways": ways} if ways else {})})
	return out[:20]


def _rows_left(of, name, method, made_type, made_name):
	"""The rows of a source its maker did not carry over, where the form lets the person choose."""
	from caffyne_connect.routine import _chosen_args, _row_names

	try:
		if not _chosen_args(of, method) or not frappe.has_permission(of, "read", name):
			return []
		src, made = frappe.get_doc(of, name), frappe.get_doc(made_type, made_name)
	except Exception:  # noqa: BLE001 - a record not read: nothing said of it
		return []
	carried = {str(v) for df in made.meta.get_table_fields() for r in made.get(df.fieldname) or [] for v in r.as_dict().values() if isinstance(v, str)}
	tables = [src.get(df.fieldname) or [] for df in src.meta.get_table_fields()]
	return [{"name": r.name, "names": _row_names(r)} for rows in tables if any(r.name in carried for r in rows) for r in rows if r.name not in carried]


# ---- calls: a read runs directly, a change needs approval ----


def _runs_a_records_method():
	import frappe.handler

	return frappe.handler.run_doc_method


def _in_its_place(method):
	"""The function an app's override_whitelisted_methods substitutes, resolved as this Frappe version does."""
	theirs = getattr(frappe, "override_whitelisted_method", None)
	if theirs:
		return theirs(method)
	return ((frappe.get_hooks("override_whitelisted_methods") or {}).get(method) or [method])[0]


class NoSuchMethod(frappe.ValidationError):
	"""A dotted path that is no function on this site, or a method a kind's records do not have. facts: {method,
	of_kind?}; Caffyne names the closest ones."""


def _has_records_method(doctype, method):
	"""Whether a kind's records have a whitelisted method of that name; True where the kind cannot be read."""
	try:
		from frappe.model.base_document import get_controller

		fn = getattr(get_controller(doctype), str(method or ""), None)
	except Exception:  # noqa: BLE001 - no such kind here: left to the site's own answer
		return True
	fn = getattr(fn, "__func__", fn)
	return callable(fn) and fn in frappe.whitelisted


def _api_script(method):
	"""The site's own API script of that name, run as Frappe's handler runs it; None when none."""
	from frappe.core.doctype.server_script.server_script_utils import get_server_script_map

	script = get_server_script_map().get("_api", {}).get(str(method or ""))
	if not script:
		return None

	def run(**kwargs):
		from frappe.handler import run_server_script

		frappe.local.form_dict = frappe._dict({**(frappe.local.form_dict or {}), **kwargs, "cmd": method})
		return run_server_script(script)

	run.__name__ = str(method)
	return run


def served(fn, **args):
	"""Runs a site method for the person as the endpoint it is, with a request holding the call's own arguments."""
	cmd = f"{getattr(fn, '__module__', '')}.{getattr(fn, '__qualname__', '')}".strip(".")
	had_form = getattr(frappe.local, "form_dict", None)
	frappe.local.form_dict = frappe._dict({**args, "cmd": cmd})
	request = getattr(frappe.local, "request", None)
	if request is None:
		from werkzeug.test import EnvironBuilder
		from werkzeug.wrappers import Request

		frappe.local.request = Request(EnvironBuilder(method="POST", path=f"/api/method/{cmd}").get_environ())
	try:
		return frappe.call(fn, **args)
	finally:
		if request is None:
			frappe.local.request = None
		frappe.local.form_dict = had_form


def _function(method):
	# A bare name is the site's API script of that name, if any.
	if "." not in str(method or ""):
		script = _api_script(method)
		if script:
			return script
		refuse(Unknown, what="method_path", name=str(method))
	try:
		fn = frappe.get_attr(_in_its_place(method))
	except (ImportError, AttributeError):
		fn = None
	if fn is None:
		refuse(NoSuchMethod, method=str(method))
	if fn is not _runs_a_records_method():
		frappe.is_whitelisted(fn)
	return fn


def _answer(result):
	"""The call's result: its return value, or what it set in the response."""
	return frappe.local.response.get("message") if result is None else result


def _takes(fn):
	"""A method's arguments as its signature has them, with defaults ("known_modified=None")."""
	import inspect

	try:
		params = inspect.signature(inspect.unwrap(fn)).parameters.values()
	except (TypeError, ValueError):
		return []
	out = []
	for p in params:
		if p.name in ("self", "cls"):
			continue
		if p.kind is p.VAR_POSITIONAL:
			out.append(f"*{p.name}")
		elif p.kind is p.VAR_KEYWORD:
			out.append(f"**{p.name}")
		elif p.default is p.empty:
			out.append(p.name)
		else:
			d = p.default
			out.append(f"{p.name}={d!r}" if d is None or isinstance(d, (bool, int, float)) or (isinstance(d, str) and len(d) <= 20) else f"{p.name}=…")
	return out


def fill_ways(doctype):
	"""A kind's own whitelisted methods that take nothing, each with its label (its docstring's first line, else its
	name): those a make may run on its record before the save (`fill`), as its form's own buttons run them."""
	from frappe.model.base_document import get_controller
	from frappe.model.document import Document

	try:
		cls = get_controller(doctype)
	except Exception:  # noqa: BLE001 - a kind with no controller of its own has none
		return []
	own = {n for k in cls.__mro__ if not issubclass(Document, k) for n in vars(k)}
	out = []
	for name in sorted(n for n in own if not n.startswith("_")):
		fn = getattr(cls, name, None)
		bare = getattr(fn, "__func__", fn)
		if not callable(fn) or (fn not in frappe.whitelisted and bare not in frappe.whitelisted):
			continue
		if any("=" not in t and not t.startswith("*") for t in _takes(bare)):
			continue
		said = (inspect.getdoc(bare) or "").strip().splitlines()
		out.append({"name": name, "label": said[0].strip() if said and said[0].strip() else name})
	return out


def _filled(doc, methods):
	"""Each of the record's own methods asked to fill it, run on it before its save as its form's button runs it, only
	building: {method: the tables whose rows it changed}."""
	if methods in (None, "", []):
		return {}
	if not isinstance(methods, list) or not all(isinstance(m, str) and m for m in methods):
		refuse(Misshapen, what="fill", takes="a list of the record's own methods, by name")
	ways = [w["name"] for w in fill_ways(doc.doctype)]
	for m in methods:
		if m not in ways:
			refuse(Unknown, what="fill", name=m, on=doc.doctype, among=ways)
	from caffyne_connect.transaction import only_builds

	tables = [t.fieldname for t in doc.meta.get_table_fields()]
	out = {}
	for m in dict.fromkeys(methods):
		before = {t: _rows_as_held(doc, t) for t in tables}
		try:
			with only_builds():
				doc.run_method(m)
		except MadeFrom as err:
			refuse(MadeFrom, **{**getattr(err, "facts", {}), "fill": m})
		out[m] = [t for t in tables if _rows_as_held(doc, t) != before[t]]
	return out


def _rows_as_held(doc, table):
	return [sorted((k, str(v)) for k, v in r.as_dict(no_default_fields=True).items() if k != "idx") for r in doc.get(table) or []]


def _declared_read(fn):
	"""Whether whitelisted and marked `@frappe.read_only()`."""
	if fn not in frappe.whitelisted:
		return False
	if _marked_read_only(fn):
		return True
	# Or a switched-on tool whose only effect is read (tools.py).
	from caffyne_connect.tools import declared_read

	return declared_read(fn)


def reads(method):
	"""Whether the method at this path is a declared read."""
	if "." not in str(method or ""):
		return False
	try:
		return _declared_read(_function(method))
	except Exception:  # noqa: BLE001 - not a method the person may call: not a read
		return False


_READ_ONLY = []


def _marked_read_only(fn):
	"""Whether decorated with frappe.read_only, on every version."""
	if getattr(fn, "read_only", False):
		return True
	if not _READ_ONLY:
		_READ_ONLY.append(getattr(frappe.read_only()(lambda: None), "__code__", None))
	seen = set()
	while fn is not None and id(fn) not in seen:
		seen.add(id(fn))
		if _READ_ONLY[0] is not None and getattr(fn, "__code__", None) is _READ_ONLY[0]:
			return True
		fn = getattr(fn, "__wrapped__", None)
	return False


def kind(method, doctype=None, of_record=None):
	"""Whether a server method is declared read-only, which arguments are booleans, and what it takes."""
	if doctype and of_record and not _has_records_method(doctype, of_record):
		return {"reads": False, "not_here": {"method": str(of_record), "of_kind": str(doctype)}}
	scripted = frappe.db.get_value("Server Script", {"script_type": "API", "api_method": str(method or ""), "disabled": 0}, "name") if "." not in str(method or "") else None
	if scripted:
		can = _can_in(frappe.db.get_value("Server Script", scripted, "script") or "")
		return {"reads": False, "switches": [], "defaults": {}, "takes": ["**kwargs"], "server_script": scripted, "background_jobs": _background_jobs(), **({"can": can} if can else {})}
	from caffyne_connect.kernel import own_method

	try:
		fn = own_method(method) or _function(method)
	except NoSuchMethod as err:
		return {"reads": False, "not_here": err.facts}
	except Exception:  # noqa: BLE001 - not callable by the user: not a read
		return {"reads": False}
	import inspect

	switches, defaults = [], {}
	try:
		for name, param in inspect.signature(inspect.unwrap(fn)).parameters.items():
			if "bool" in str(param.annotation) or isinstance(param.default, bool):
				switches.append(name)
			if param.default is not inspect.Parameter.empty and isinstance(param.default, (str, int, float, bool)):
				defaults[name] = param.default
	except (TypeError, ValueError):
		pass
	out = {"reads": _declared_read(fn), "switches": switches, "defaults": defaults, "takes": _takes(inspect.unwrap(fn)), "background_jobs": _background_jobs()}
	can = _can(_records_method(doctype, of_record) or fn) if not out["reads"] else []
	if can:
		out["can"] = can
	from caffyne_connect.tools import by_method

	tool = by_method(method)
	if tool:
		out["tool"] = {k: tool[k] for k in ("name", "effects", "doctypes")}
	return out


# The acts every mode asks before: submit, cancel, delete and sending mail.
_FLOOR = {"submit": "submit", "cancel": "cancel", "delete": "delete", "delete_doc": "delete", "sendmail": "mail", "send_email": "mail"}
_DOCSTATUS = {1: "submit", 2: "cancel"}
# How far a method's own calls are followed, and how many functions are read at most.
_CAN_DEPTH, _CAN_MOST = 4, 300


def _records_method(doctype, of_record):
	"""One of a record's own methods, as its controller holds it; None for any other call."""
	if not doctype or not of_record:
		return None
	try:
		from frappe.model.base_document import get_controller

		fn = getattr(get_controller(doctype), str(of_record), None)
	except Exception:  # noqa: BLE001 - no such kind: nothing to read
		return None
	return getattr(fn, "__func__", fn)


def _held(expr, scope):
	"""What a name or a dotted name in code stands for in its module; None where it cannot be told."""
	import ast

	if isinstance(expr, ast.Name):
		return scope.get(expr.id)
	if isinstance(expr, ast.Attribute):
		root = _held(expr.value, scope)
		return getattr(root, expr.attr, None) if root is not None else None
	return None


def _no_record(fn):
	"""Whether a function is declared to return something that is never a record (its return type)."""
	import inspect
	import typing

	from frappe.model.document import Document

	try:
		hint = typing.get_type_hints(fn).get("return", inspect.Signature.empty)
	except Exception:  # noqa: BLE001 - a hint that does not resolve tells nothing
		return False
	if hint is inspect.Signature.empty or hint is typing.Any:
		return False
	kinds = [k for k in (typing.get_args(hint) or (hint,)) if k is not type(None)]
	return bool(kinds) and all(isinstance(k, type) and not issubclass(k, Document) for k in kinds)


def _can_in(text, found=None, scope=None):
	"""What a piece of Python can do of the floor's acts, read from its calls and assignments. scope: its module's
	names, to tell an object that is no record (a queue's job) from one that may be."""
	import ast

	found = set() if found is None else found
	try:
		tree = ast.parse(text)
	except (SyntaxError, ValueError):
		return sorted(found)
	# Each name and the values it is given.
	made = {}
	for n in ast.walk(tree):
		for t in n.targets if isinstance(n, ast.Assign) else ():
			if isinstance(t, ast.Name):
				made.setdefault(t.id, []).append(n.value)
	for node in ast.walk(tree):
		if isinstance(node, ast.Call):
			f = node.func
			name = f.attr if isinstance(f, ast.Attribute) else f.id if isinstance(f, ast.Name) else ""
			# A step called on what a function declared to be no record is not a record's (a queue job's delete).
			given = made.get(f.value.id) if isinstance(f, ast.Attribute) and isinstance(f.value, ast.Name) else None
			if name in _FLOOR and not (given and scope and all(isinstance(v, ast.Call) and callable(maker := _held(v.func, scope)) and _no_record(maker) for v in given)):
				found.add(_FLOOR[name])
			# A docstatus written as a value: db_set("docstatus", 1), set_value(…, "docstatus", 2).
			given = [a.value for a in node.args if isinstance(a, ast.Constant)] + [k.value.value for k in node.keywords if isinstance(k.value, ast.Constant)]
			if "docstatus" in given:
				found.update(_DOCSTATUS[v] for v in given if isinstance(v, int) and not isinstance(v, bool) and v in _DOCSTATUS)
		elif isinstance(node, (ast.Assign, ast.AugAssign, ast.AnnAssign)):
			targets = node.targets if isinstance(node, ast.Assign) else [node.target]
			if any(isinstance(t, ast.Attribute) and t.attr == "docstatus" for t in targets) and isinstance(node.value, ast.Constant) and node.value.value in _DOCSTATUS:
				found.add(_DOCSTATUS[node.value.value])
	return sorted(found)


def _can(fn):
	"""What a method can do of the acts every mode asks before (submit, cancel, delete, mail), read from its own code
	and the site's functions it calls."""
	import inspect
	import textwrap
	import types

	apps = tuple(frappe.get_installed_apps())
	found, seen = set(), set()
	start = inspect.unwrap(fn)
	owner = None
	qual = getattr(start, "__qualname__", "")
	if "." in qual and "<locals>" not in qual:
		owner = getattr(inspect.getmodule(start), qual.split(".")[0], None)
	todo = [(start, 0)]
	while todo and len(seen) < _CAN_MOST:
		f, depth = todo.pop()
		try:
			f = inspect.unwrap(getattr(f, "__func__", f))
		except (RuntimeError, ValueError):  # a request's or site's local, unbound here: not code
			continue
		code = getattr(f, "__code__", None)
		if code is None or code in seen or not str(getattr(f, "__module__", "") or "").startswith(apps):
			continue
		seen.add(code)
		try:
			_can_in(textwrap.dedent(inspect.getsource(f)), found, getattr(f, "__globals__", None))
		except (OSError, TypeError):
			continue
		if depth >= _CAN_DEPTH:
			continue
		names = set(code.co_names)
		for const in code.co_consts:
			if isinstance(const, types.CodeType):
				names |= set(const.co_names)
		scope = getattr(f, "__globals__", {})
		for n in names:
			for held in (scope.get(n), getattr(owner, n, None) if owner is not None else None):
				if isinstance(held, types.ModuleType):
					todo += [(getattr(held, m), depth + 1) for m in names if callable(getattr(held, m, None))]
				elif callable(held):
					todo.append((held, depth + 1))
	return sorted(found)


def _background_jobs():
	"""Whether the site's scheduler is running."""
	try:
		from frappe.utils.scheduler import is_scheduler_inactive

		return "off" if is_scheduler_inactive() else "on"
	except Exception:  # noqa: BLE001 - reported as unknown when the site cannot tell
		return "unknown"


# A background call's state is kept in the cache for JOB_KEPT seconds, flushed as it runs.
JOB_PREFIX, JOB_KEPT, JOB_FLUSH, JOB_SAID = "caffyne-", 3 * 24 * 3600, 1.0, 200
JOB_STATES = {"queued": "queued", "deferred": "queued", "scheduled": "queued", "started": "running", "finished": "finished", "failed": "failed", "stopped": "stopped", "canceled": "stopped"}
JOB_TOLD, JOB_TELL, JOB_TOLD_MOST = {"running": "Running", "finished": "Finished", "failed": "Failed", "stopped": "Stopped"}, 10.0, 50


def _job_cache_key(job):
	"""Where a job's state is kept: under the person it runs as, so only they can read or stop it."""
	return f"caffyne_job|{frappe.session.user}|{job}"


def _job_said(job):
	"""A job's kept state, as the cache stores it now (by its own reader: a bench may keep a large value compressed),
	never this request's earlier copy."""
	cache, key = frappe.cache(), _job_cache_key(job)
	frappe.local.cache.pop(cache.make_key(key), None)
	return cache.get_value(key) or {}


def _job_put(job, **said):
	kept = {**_job_said(job), **said}
	timed.keep(_job_cache_key(job), kept, JOB_KEPT)
	return kept


def _queue(args, key, tell=""):
	"""Queues a write batch once as a site background job, as the user."""
	import inspect
	import uuid

	job = JOB_PREFIX + (str(key or "").strip() or uuid.uuid4().hex)[:64]
	takes = inspect.signature(frappe.enqueue).parameters
	ids = {"job_id": job, "deduplicate": True} if "job_id" in takes and "deduplicate" in takes else {}
	queued = frappe.enqueue("caffyne_connect.act.in_job", queue="long", call_args=args, job_key=job, **ids)
	said = _job_put(job, user=frappe.session.user, method=KERNEL_JOB, state="queued", queued=str(frappe.utils.now_datetime()), **({"rq": queued.id} if getattr(queued, "id", None) else {}), **({"tell": str(tell)[:120]} if tell else {}))
	return {"job": job, "state": "queued", "rq": said.get("rq")}


def in_job(call_args=None, job_key=""):
	"""Runs a write batch in the background job as the user who queued it, within the approval level it was queued under."""
	started = frappe.utils.now_datetime()
	_job_put(job_key, state="running", started=str(started))
	saved = _JobNoted(job_key)
	frappe.local.caffyne_saved = saved
	frappe.local.flags.caffyne_job = job_key
	try:
		result = _answer(served(frappe.get_attr(KERNEL_JOB), **(call_args or {})))
		frappe.db.commit()
	except BaseException as err:
		moved = said_when_ended(saved, err) if isinstance(err, Exception) else moves(saved)
		response = frappe.response if isinstance(getattr(frappe.local, "response", None), dict) else {}
		beyond = response.get("beyond")
		ends.undo()
		from caffyne_connect.kernel import error as error_of

		error = error_of(err) if isinstance(err, Exception) else {"kind": type(err).__name__, "cause": "stopped"}
		where = frappe.response.get("where") if isinstance(getattr(frappe.local, "response", None), dict) else None
		answer = {"answer": err.kernel} if isinstance(getattr(err, "kernel", None), dict) else {}
		ended = _job_put(job_key, state="failed", ended=str(frappe.utils.now_datetime()), error=error, **answer, **({"where": where} if where else {}), **({"refused": beyond} if beyond else {}), **_said_moves(moved), kept=_kept_now(said_saved(saved), started))
		_job_told(job_key, ended)
		frappe.db.commit()
		raise
	finally:
		frappe.local.caffyne_saved = None
		frappe.local.flags.caffyne_job = None
	frappe.response.pop("docs", None)
	frappe.response.pop("docinfo", None)  # the form sidebar's side of the same answer
	said = said_saved(saved)
	_job_told(job_key, _job_put(job_key, state="finished", ended=str(frappe.utils.now_datetime()), result=result, saved=said[:JOB_SAID], saved_count=len(said), **_said_moves(moves(saved))))
	frappe.db.commit()
	return None


def _job_told(job, said):
	"""Reports a job's progress to Caffyne through the outbox (push.tell)."""
	if not said.get("tell"):
		return
	from caffyne_connect import push

	state = said.get("state") or "queued"
	rows = said.get("saved") if state == "finished" else said.get("noted") if state in ("running", "queued") else said.get("kept")
	count = said.get("saved_count") if state == "finished" else said.get("noted_count") if state in ("running", "queued") else len(said.get("kept") or [])
	told = {"job": job, "state": state, "method": said.get("method") or "", "saved": list(rows or [])[:JOB_TOLD_MOST], "saved_count": int(count or 0)}
	told.update({k: said[k] for k in ("error", "where", "refused") if said.get(k)})
	push.tell(said["tell"], "Background Job", job, JOB_TOLD.get(state, "Running"), told)


def _kept_now(noted, since):
	"""Of what a job wrote, what persists on the site now, read as the site holds it: the job commits apart from this
	request, whose MariaDB snapshot may be older (a locking read sees past it)."""
	locking = " lock in share mode" if frappe.db.db_type == "mariadb" else ""
	out = []
	for x in noted[:JOB_SAID]:
		what, doctype, name = x.get("what"), x.get("doctype"), x.get("name")
		try:
			got = frappe.db.sql(f"select modified from `tab{str(doctype).replace('`', '')}` where name = %s{locking}", (name,))
		except Exception:  # noqa: BLE001 - DocType no longer exists: not reported
			continue
		at = got[0][0] if got else None
		if (what == "deleted" and at is None) or (what != "deleted" and at is not None and frappe.utils.get_datetime(at) >= frappe.utils.get_datetime(since)):
			out.append({"what": what, "doctype": doctype, "name": name})
	return out


def _rq_job(said):
	from frappe.utils.background_jobs import get_redis_conn
	from rq.job import Job

	try:
		return Job.fetch(said["rq"], connection=get_redis_conn()) if said.get("rq") else None
	except Exception:  # noqa: BLE001 - job no longer exists
		return None


def _mine(job):
	"""A job this user queued through Caffyne; another user's is reported as not found."""
	job = str(job or "")
	said = _job_said(job) if job.startswith(JOB_PREFIX) else {}
	rq = _rq_job(said) if said else None
	queued = (getattr(rq, "kwargs", None) or {}) if rq is not None else {}
	if rq is not None and (queued.get("method") != "caffyne_connect.act.in_job" or queued.get("site") != frappe.local.site):
		said = {}
	owner = queued.get("user") if rq is not None else said.get("user")
	if not said or owner != frappe.session.user:
		refuse(Gone, what="job", name=job)
	return said, rq


def _state(said, rq):
	"""The job's state: its final one, else the queue's, else the kept one."""
	kept = said.get("state") or "queued"
	if kept in ("finished", "failed", "stopped"):
		return kept
	if rq is not None:
		try:
			now = rq.get_status()
			now = str(getattr(now, "value", now) or "")
			if now in JOB_STATES:
				return JOB_STATES[now]
		except Exception:  # noqa: BLE001 - fall back to the kept state
			pass
	return kept


# How long a call may wait on a background job before it answers: what holds one of the site's web workers, kept short.
JOB_WAIT_MOST = 8.0


def job(job, wait=0, seen=None):
	"""A background job the user queued, as it stands. With `wait` (seconds, at most JOB_WAIT_MOST): answered once it
	ends, its count made moves past `seen`, or the wait is up, so one call follows it without a pause between asks."""
	out = _job_now(job)
	until = time.monotonic() + min(max(float(wait or 0), 0.0), JOB_WAIT_MOST)
	while out["state"] in ("queued", "running") and time.monotonic() < until and (seen is None or int(out.get("made") or 0) == int(seen)):
		time.sleep(0.05)
		out = _job_now(job)
	return {**out, "waited": float(wait or 0) > 0}


def _job_now(job):
	"""A background job the user queued, with its state, times and what it saved."""
	said, rq = _mine(job)
	state = _state(said, rq)
	out = {"job": job, "state": state, "method": said.get("method"), **{k: said[k] for k in ("queued", "started", "ended") if said.get(k)}}
	if state == "finished":
		out.update({k: said[k] for k in ("result", "saved", "saved_count", "moves", "move_counts") if k in said})
	elif state == "running":
		out.update(saved_so_far=said.get("noted") or [], saved_count=said.get("noted_count") or 0, **{k: said[k] for k in ("made", "of") if k in said})
	elif state in ("failed", "stopped"):
		kept = said["kept"] if "kept" in said else _kept_now(said.get("noted") or [], said.get("started") or said.get("queued"))
		out.update(kept=kept, **{k: said[k] for k in ("error", "answer", "where", "refused", "moves", "move_counts") if k in said})
	return out


def job_stop(job):
	"""Stops a background job the user queued; returns its state and what persists."""
	said, rq = _mine(job)
	state = _state(said, rq)
	if state == "queued" and rq is not None:
		rq.cancel()
	elif state == "running" and rq is not None:
		from frappe.utils.background_jobs import get_redis_conn
		from rq.command import send_stop_job_command

		send_stop_job_command(connection=get_redis_conn(), job_id=rq.id)
		for _ in range(25):
			time.sleep(0.2)
			if _state(said, rq) != "running":
				break
	now = _state(said, rq)
	if now == "queued" and rq is not None and not _still_queued(rq):
		now = "stopped"
	if now in ("queued", "running") and state in ("queued", "running"):
		refuse(Unsettled, what="not_stopped", state=now)
	if state in ("queued", "running"):
		_job_put(job, state="stopped", ended=str(frappe.utils.now_datetime()))
	out = {**_job_now(job), "was": state}
	if state in ("queued", "running"):
		_job_told(job, {**_job_said(job), "kept": out.get("kept") or []})
	return out


def _still_queued(rq):
	"""Whether a "queued" job is still in its queue."""
	from rq import Queue

	now = rq.get_status()
	now = str(getattr(now, "value", now) or "")
	if now != "queued":
		return JOB_STATES.get(now) == "queued"
	return rq.id in Queue(rq.origin, connection=rq.connection).job_ids


def said_saved(saved):
	"""What the site saved, in response format: each document once, child rows under their parent."""
	from caffyne_connect.rights import is_a_rule as rule

	notes = getattr(saved, "notes_of_rules", None) or ()
	failures = getattr(saved, "caught_notes", None) or ()
	made = {(doctype, name) for what, doctype, name in saved if what == "made"}
	on = getattr(saved, "on", None) or {}
	names = getattr(saved, "names", None) or {}
	within = getattr(saved, "within", None) or {}
	everything = {(doctype, name) for _what, doctype, name in saved} | (getattr(saved, "rows", None) or set())
	said, seen = [], set()
	for what, doctype, name in saved:
		if (doctype, name) in seen or (doctype, name) in failures:
			continue
		seen.add((doctype, name))
		one = {"what": "made" if (doctype, name) in made else what, "doctype": doctype, "name": name}
		# A permission rule is said by the rights it gives, never as a record.
		if rule(doctype) or (doctype, name) in notes:
			one["rule"] = True
		if (doctype, name) in made and on.get((doctype, name)):
			one["on"] = on[(doctype, name)]
		# A record the site made while saving another, naming it (its Version), is part of that one's change.
		inside = within.get((doctype, name)) or ()
		if (doctype, name) in made and (of := next((x for x in names.get((doctype, name)) or () if x in inside and x in everything and x != (doctype, name)), None)):
			one["of"] = {"doctype": of[0], "name": of[1]}
		said.append(one)
	return said


def _records_named(doc):
	"""The records a document being made names, as (kind, name)."""
	try:
		fields = doc.meta.fields
		kinds = [doc.get(df.fieldname) for df in fields if df.fieldtype == "Link" and df.options == "DocType"]
		names = [doc.get(df.fieldname) for df in fields if df.fieldtype in ("Dynamic Link", "Data")]
	except Exception:  # noqa: BLE001 - a document with no meta to read names nothing
		return ()
	return tuple((k, str(n)) for k in kinds if isinstance(k, str) and k for n in names if isinstance(n, (str, int)) and str(n))


class Noted(list):
	"""The writes recorded while tracking: (made|changed|deleted, doctype, name), and `moved` docstatus changes from
	what the site wrote."""

	def __init__(self, *a):
		super().__init__(*a)
		self.moved = {}
		self.deleted = {}
		self.on = {}
		self.names = {}
		self.saving = []
		self.within = {}
		self.rows = set()
		self.notes_of_rules = set()
		self.caught = []
		self.caught_notes = set()


def caught_said(saved):
	"""What the site's own code caught and logged while the call ran, each as routine.refused gives it: {"caught":
	[...]} or nothing."""
	caught = list(getattr(saved, "caught", None) or ())
	return {"caught": caught[:5]} if caught else {}


def _caught_note(doc):
	"""The failure a site log entry records when written while handling an exception; None otherwise."""
	import sys

	from frappe.model import log_types

	err = sys.exc_info()[1]
	if err is None or doc.doctype not in log_types:
		return None
	said = str(err).strip()
	if not said or not any(isinstance(v, str) and said in v for v in doc.as_dict().values()):
		return None
	return refused(err)


class _JobNoted(Noted):
	"""A job's writes, flushed to its kept state as it runs."""

	def __init__(self, job):
		super().__init__()
		self.job, self.at, self.waiting = job, 0.0, False
		self.told, self.told_at = 0, 0.0

	def flush(self):
		self.waiting, self.at = False, time.monotonic()
		said = said_saved(self)
		kept = _job_put(self.job, noted=said[:JOB_SAID], noted_count=len(said))
		if kept.get("tell") and len(said) != self.told and self.at - self.told_at >= JOB_TELL:
			self.told, self.told_at = len(said), self.at
			_job_told(self.job, kept)

	def unwait(self):
		self.waiting = False

	def append(self, x):
		super().append(x)
		if getattr(frappe.local, "db", None) is not None and not self.waiting:
			self.waiting = True
			at_its_end(self.flush, self.unwait)
		if time.monotonic() - self.at >= JOB_FLUSH:
			self.flush()


def _moved(seen, doctype, name, was, now, unknown=False, made=False):
	"""Records a docstatus change; a created document counts only when not left as a draft."""
	if not isinstance(seen, Noted) or (not unknown and now is None) or (not unknown and not made and was is None):
		return
	if made and (doctype, name) not in seen.moved:
		if int(now) != 0:
			seen.moved[(doctype, name)] = (None, int(now))
		return
	first = seen.moved.get((doctype, name), (None if was is None else int(was), None))[0]
	if unknown:
		seen.moved[(doctype, name)] = (first, None)
	elif (doctype, name) in seen.moved and seen.moved[(doctype, name)][1] is None:
		return
	elif first == int(now) and first != 1 or (first is None and int(now) == 0):
		seen.moved.pop((doctype, name), None)
	else:
		# A submitted document written again (1 -> 1) requires the submit level.
		seen.moved[(doctype, name)] = (first, int(now))


def _deleted(seen, doctype, name, was, asked):
	"""Records a deletion; a document the same call created is no change."""
	if not isinstance(seen, Noted):
		return
	if ("made", doctype, name) in seen:
		seen.moved.pop((doctype, name), None)
		seen.deleted.pop((doctype, name), None)
		return
	seen.moved[(doctype, name)] = (was, None)
	seen.deleted[(doctype, name)] = bool(asked)


class BeyondTheBound(frappe.ValidationError):
	"""A write refused for exceeding the call's approval level (`upto`); `cause` is also returned as `beyond`, and is
	its facts: {did, doctype, name, title?, was, upto, saved, which?: the state it is in, straight?: to the tables}."""

	def __init__(self, cause=None, *a, move=None):
		super().__init__(*a)
		self.cause = cause or {}
		self.facts = self.cause
		self.move = move


def clamped(upto):
	return min(max(int(upto), -1), 1)


def _bound():
	"""The approval level for this call: 1, 0, -1, or None for no limit."""
	upto = frappe.local.flags.caffyne_upto
	return None if upto in (None, "") else int(upto)


def _titled(doctype, name, doc=None):
	"""A record's title where it has one beside its name: {title} or {}."""
	title = ""
	try:
		field = frappe.get_meta(doctype).get_title_field()
		if field and field != "name":
			title = str((doc.get(field) if doc is not None else frappe.db.get_value(doctype, name, field)) or "")
	except Exception:  # noqa: BLE001 - no title available: the name alone
		title = ""
	return {"title": title} if title and title != str(name) else {}


def did_of(move):
	"""The verb for a state change, as the user approves it."""
	if move.get("deleted"):
		return "delete"
	now, was = move.get("docstatus"), move.get("was")
	if now is None:
		return "write"
	if int(now) == 2:
		return "cancel"
	if int(now) == 1:
		return "change" if was is not None and int(was) == 1 else "submit"
	return "change" if was is not None else "make"


GONE = "deleted"


def _leaves(action):
	"""The state an approved action leaves its document in."""
	do = action.get("do")
	if do == "change" and action.get("type") and action.get("name"):
		held = frappe.db.get_value(str(action["type"]), str(action["name"]), "docstatus")
		return 1 if held is not None and int(held) == 1 else 0
	if do == "move":
		from caffyne_connect.routine import _workflow_actions

		return int(_workflow_actions(str(action.get("type") or "")).get(str(action.get("action") or ""), 0))
	return {"submit": 1, "cancel": 2, "delete": GONE}.get(do, 0)


def _shape(m):
	return {"doctype": str(m.get("type") or m.get("doctype") or ""), "was": m.get("was"), "docstatus": m.get("docstatus"), "deleted": bool(m.get("deleted"))}


def _a_state(v):
	return v is None or (isinstance(v, int) and not isinstance(v, bool) and v in (0, 1, 2))


def _agreeing(actions, agreed):
	"""Registers what the user approved on the card, by each action's place: each document may reach the state its
	action leaves; what the card listed is approved as listed. Never extended to a name known only afterwards."""
	given = frappe.parse_json(agreed) if isinstance(agreed, str) and agreed else agreed
	if not given:
		return {}

	def well(a):
		if not isinstance(a, dict) or set(a) - {"at", "shown"} or not isinstance(a.get("at"), int) or isinstance(a.get("at"), bool) or not 1 <= a["at"] <= len(actions):
			return False
		shown = a.get("shown") or []
		return isinstance(shown, list) and all(isinstance(m, dict) and _a_state(m.get("was")) and _a_state(m.get("docstatus")) and (("count" not in m) or (isinstance(m["count"], int) and not isinstance(m["count"], bool) and m["count"] >= 1 and m.get("was") is None)) for m in shown)

	if not isinstance(given, list) or not all(well(a) for a in given):
		refuse(Misshapen, what="agreed", most=len(actions), first=1)
	named, making, shown = [], {}, []
	# Approving the whole card raises the limit; a partial approval raises nothing.
	whole = {a["at"] for a in given} == set(range(1, len(actions) + 1))
	for a in given:
		action = actions[a["at"] - 1]
		state = _leaves(action)
		if action.get("do") == "make":
			# The state a later action of the batch takes the record this make makes to (named by its answer).
			for later in actions[a["at"]:]:
				name = later.get("name")
				if _is_ref(name) and name.get("from") == a["at"] - 1 and later.get("do") not in ("make", "change"):
					state = _leaves({**later, "type": later.get("type") or action.get("type")})
			making[a["at"]] = {"doctype": str(action.get("type") or ""), "state": state, "own": whole}
			named.append({"doctype": str(action.get("type") or ""), "name": None, "state": state, "own": whole})
		elif action.get("type") and _is_ref(action.get("name")):
			# Named by an earlier command's answer: agreed for the record it names, once that is known (_records).
			making[a["at"]] = {"doctype": str(action["type"]), "state": state, "own": whole, "named": True}
		elif action.get("type") and action.get("name"):
			named.append({"doctype": str(action["type"]), "name": str(action["name"]), "state": state, "own": whole})
		more_named, more_shown = _shown_agreed(a.get("shown") or [])
		named += more_named
		shown += more_shown
	frappe.local.flags.caffyne_agreed = [*(frappe.local.flags.caffyne_agreed or []), *named]
	frappe.local.flags.caffyne_shown = [*(frappe.local.flags.caffyne_shown or []), *shown]
	return making


def _shown_agreed(shown):
	"""What a card listed, approved as listed: ([existing documents by name], [created documents by DocType, state and
	count])."""
	if not isinstance(shown, list) or not all(isinstance(m, dict) and _a_state(m.get("was")) and _a_state(m.get("docstatus")) and (("count" not in m) or (isinstance(m["count"], int) and not isinstance(m["count"], bool) and m["count"] >= 1 and m.get("was") is None)) for m in shown):
		refuse(Misshapen, what="shown")
	named, counted = [], []
	for m in shown:
		if m.get("asked"):
			continue
		sh = _shape(m)
		if "count" in m:
			counted.append({**sh, "count": int(m["count"])})  # documents the call creates, or rows written directly
		elif sh["was"] is not None and m.get("name") is not None and (sh["deleted"] or sh["docstatus"] is not None):
			# An existing document, by name.
			named.append({"doctype": sh["doctype"], "name": str(m["name"]), "state": GONE if sh["deleted"] else sh["docstatus"]})
	return named, counted


def _agreed_made(doc):
	"""Binds an approved create to the document it produces, by savedocs' `localname`."""
	making = frappe.local.flags.caffyne_making
	if not making or not making.get("sent_as") or getattr(doc, "parentfield", None) or doc.doctype != making.get("doctype"):
		return
	if making["sent_as"] != str(getattr(doc, "localname", None) or ""):
		return
	frappe.local.flags.caffyne_making = None
	frappe.local.flags.caffyne_agreed = [*(frappe.local.flags.caffyne_agreed or []), {"doctype": doc.doctype, "name": str(doc.name), "state": making["state"], "own": making["own"]}]


def _within_agreed(move, state):
	"""Whether a change to a document approved up to `state` is covered."""
	if move.get("deleted"):
		return state == GONE
	now = move.get("docstatus")
	if now is None:
		return False
	if state == GONE:
		return move.get("was") is not None and int(now) == int(move["was"])
	return int(now) <= int(state)


def _raised(upto, agreed):
	"""The call's limit raised by approval of the whole card, to the highest state its actions leave."""
	own = [0 if a["state"] in (2, GONE) else a["state"] for a in agreed or () if isinstance(a, dict) and a.get("own") and a.get("state") in (0, 1, 2, GONE)]
	return max([int(upto), *own])


def _agreed_by(move, upto, agreed=()):
	"""Why a state change is allowed: "rule", "record", the card's matching shape, or None."""
	if upto is None:
		return "rule"
	agreed = [a for a in agreed or () if isinstance(a, dict)]
	if move.get("name") is not None:
		for a in agreed:
			if "state" in a and a.get("name") is not None and (str(a.get("doctype")), str(a.get("name"))) == (str(move.get("type")), str(move.get("name"))) and _within_agreed(move, a["state"]):
				return "record"
	if _ruled(move, _raised(upto, agreed)):
		return "rule"
	if move.get("name") is None:
		if move.get("docstatus") is None and not move.get("deleted") and any(a.get("count", 0) >= 1 and a.get("docstatus") is None and not a.get("deleted") and a.get("doctype") == str(move.get("type")) for a in agreed):
			return "straight"
		return None
	if not move.get("asked") and move.get("was") is None:
		s = _shape(move)
		for a in agreed:
			if a.get("count", 0) >= 1 and a.get("doctype") == s["doctype"] and bool(a.get("deleted")) == s["deleted"] and a.get("was") == s["was"]:
				if s["deleted"] or (s["docstatus"] is not None and a.get("docstatus") is not None and int(s["docstatus"]) <= int(a["docstatus"])):
					return a
	return None


def allows(move, upto, agreed=()):
	"""The single rule for a state change under `upto` and `agreed`, as Caffyne's own check applies it."""
	return _agreed_by(move, upto, agreed) is not None


def _ruled(move, upto):
	"""The limit alone: deletion only of a draft not the target; unknown states never; otherwise by the state left (-1
	nothing, 0 drafts, 1 submitted, never cancelled)."""
	upto = int(upto)
	if move.get("deleted"):
		return not move.get("asked") and move.get("was") is not None and int(move["was"]) == 0 and upto >= 0
	if move.get("docstatus") is None or upto < 0:
		return False
	if int(move["docstatus"]) == 1 and move.get("was") is not None and int(move["was"]) == 1 and not move.get("asked"):
		return True  # a field of another submitted document written by the site's own logic during the save: part of that save
	return int(move["docstatus"]) <= upto


def _goes(move, upto):
	"""Whether this call may make the state change now; a card match uses up one of its count."""
	by = _agreed_by(move, upto, _agreed())
	if isinstance(by, dict):
		by["count"] -= 1
		frappe.local.flags.caffyne_agreed = [*(frappe.local.flags.caffyne_agreed or []), {"doctype": str(move["type"]), "name": str(move["name"]), "state": GONE if by.get("deleted") else int(by["docstatus"])}]
	return by is not None


def _kept_written(move):
	return move.get("was") == 1 and move.get("docstatus") == 1 and (str(move["type"]), str(move["name"])) in _asked()


def _agreed():
	"""What the user approved for this call."""
	return [*(frappe.local.flags.caffyne_agreed or ()), *(frappe.local.flags.caffyne_shown or ())]


def _within_the_level(doctype, name, was, now, doc=None):
	"""Refuses a write beyond the call's approval level before it is written, whatever path makes it."""
	upto = _bound()
	if upto is None:
		return
	if upto < 0 and _a_note(doctype, name, doc):
		return
	move ={"type": doctype, "name": str(name), "was": None if was is None else int(was), "docstatus": None if now is None else int(now)}
	if _kept_written(move):
		move["asked"] = True
	if _goes(move, upto):
		return
	did = did_of(move)
	which = {"which": "submitted"} if did == "change" and was is not None and int(was) == 1 else {}
	_refuse({"did": did, "doctype": doctype, "name": str(name), **_titled(doctype, name, doc), "upto": upto, "saved": False, "was": move["was"], **which}, move)


def _a_note(doctype, name, doc=None):
	"""Whether a document the site writes is only its own log entry that reaches nobody, which no-writes still allows."""
	from frappe.model import log_types

	if doctype not in log_types:
		return False
	try:
		meta = frappe.get_meta(doctype)
		row = doc if doc is not None else (frappe.db.get_value(doctype, name, "*", as_dict=True) or {})
		me = frappe.session.user
		for f in meta.fields:
			v = row.get(f.fieldname)
			if f.fieldtype == "Link" and f.options == "User" and v and v != me:
				return False
			if f.fieldtype == "Check" and frappe.utils.cint(v):
				return False
			if f.fieldtype in frappe.model.table_fields:
				held = v if doc is not None else frappe.db.count(f.options, {"parent": name, "parenttype": doctype, "parentfield": f.fieldname})
				if held:
					return False
	except Exception:  # noqa: BLE001 - unreadable: treated as a regular document
		return False
	return True


def _refuse(cause, move):
	"""Refuses a write over the approval level, carrying the state change as `beyond`."""
	frappe.response["beyond"] = cause
	raise BeyondTheBound(cause, move=move)


def _asked():
	"""The call's target documents, as (doctype, name)."""
	return {(str(d), str(n)) for d, n in (frappe.local.flags.caffyne_asked or ())}


_GONE_FROM = {1: "submitted", 2: "cancelled"}


def _judge_delete(doctype, name):
	"""Checks a document about to be deleted by the single rule (allows); raises BeyondTheBound when refused."""
	was = frappe.db.get_value(doctype, name, "docstatus")
	if was is None:
		return
	asked = (doctype, str(name)) in _asked()
	move = {"type": doctype, "name": str(name), "was": int(was), "docstatus": None, "deleted": True, **({"asked": True} if asked else {})}
	upto = _bound()
	if not _goes(move, upto):
		cause ={"did": "delete", "doctype": doctype, "name": str(name), "upto": upto, "saved": False, "was": int(was), "asked": asked}
		_refuse({**cause, **_titled(doctype, name), **({"which": _GONE_FROM[int(was)]} if int(was) in _GONE_FROM else {})}, move)
	_deleted(getattr(frappe.local, "caffyne_saved", None), doctype, str(name), int(was), asked)


MOST_MOVES = 50


def _rank(m):
	"""Severity rank of a state change, most severe first."""
	if m.get("docstatus") == 2:
		return 0
	if m.get("docstatus") is None and not _a_drafts_delete(m):
		return 1
	if m.get("docstatus") == 1:
		return 2
	return 3


def _a_drafts_delete(m):
	return bool(m.get("deleted")) and m.get("was") == 0 and not m.get("asked")


def _ordered(said):
	once = {}
	for m in said:
		once[(m["type"], m["name"])] = m
	return sorted(once.values(), key=_rank)


def _counted(moved):
	"""Counts of created documents and directly written rows, by shape, most severe first; never truncated."""
	shapes, asked = {}, _asked()
	for m in moved:
		if m.get("was") is not None:
			continue
		mine = bool(m.get("asked")) or (str(m["type"]), str(m.get("name"))) in asked
		key = (m["type"], m.get("was"), m.get("docstatus"), bool(m.get("deleted")), mine)
		if key not in shapes:
			shapes[key] = {"type": m["type"], "was": m.get("was"), "docstatus": m.get("docstatus"), **({"deleted": True} if m.get("deleted") else {}), **({"asked": True} if mine else {}), "count": 0, "_rank": _rank(m)}
		shapes[key]["count"] += 1
	return [{k: v for k, v in s.items() if k != "_rank"} for s in sorted(shapes.values(), key=lambda s: s["_rank"])]


def _said_moves(moved, counts=None):
	"""State changes in response format: `moves` and `move_counts`."""
	if not moved:
		return {}
	made = [m for m in moved if m.get("was") is None]
	kept = {id(m) for m in made[:MOST_MOVES]}
	return {"moves": [m for m in moved if m.get("was") is not None or id(m) in kept], "move_counts": counts if counts is not None else _counted(moved)}


def moves(noted, ended=None):
	"""The docstatus changes a write made: [{type, name, was, docstatus}], most severe first. ended: include what a
	limit refusal that ended the call would have done."""
	deleted = getattr(noted, "deleted", {})
	out = []
	for (d, n), (a, b) in getattr(noted, "moved", {}).items():
		m = {"type": d, "name": n, "was": a, "docstatus": b}
		if (d, n) in deleted:
			m["deleted"] = True
			if deleted[(d, n)]:
				m["asked"] = True
		elif _kept_written(m):
			m["asked"] = True
		out.append(m)
	refusal = ending_refusal(ended)
	if refusal is not None and refusal.move:
		out.append(refusal.move)
	return _ordered(out)


def ending_refusal(err):
	"""The limit refusal that ended a call, from the error or its cause chain."""
	seen = set()
	while err is not None and id(err) not in seen:
		if isinstance(err, BeyondTheBound):
			return err
		seen.add(id(err))
		err = err.__cause__ or err.__context__
	return None


def said_when_ended(noted, err):
	"""For a call ended by err: keeps `beyond` only when a limit refusal ended it."""
	refusal = ending_refusal(err)
	if refusal is None:
		frappe.response.pop("beyond", None)
	else:
		frappe.response["beyond"] = refusal.cause
	return moves(noted, err)


def with_moves(out, moved):
	"""Adds state changes to a response's existing ones, deduplicated."""
	if not moved or not isinstance(out, dict):
		return out
	had = out.get("moves") or []
	named = {(m["type"], m["name"]) for m in had}
	counts = out.get("move_counts")
	if counts is not None:
		counts = _merged(counts, _counted([m for m in moved if (m["type"], m["name"]) not in named]))
	return {**out, **_said_moves(_ordered([*moved, *had]), counts)}


def _merged(a, b):
	key = lambda s: (s["type"], s.get("was"), s.get("docstatus"), bool(s.get("deleted")), bool(s.get("asked")))  # noqa: E731
	out = {key(s): dict(s) for s in a}
	for s in b:
		if key(s) in out:
			out[key(s)]["count"] += s["count"]
		else:
			out[key(s)] = dict(s)
	return sorted(out.values(), key=_rank)


def job_moves(method, kwargs):
	"""The docstatus changes a queued job would make, where it declares them (queue_action)."""
	action = str(kwargs.get("__action") or "").lstrip("_")
	if method != "frappe.model.document.execute_action" or action not in ("submit", "cancel"):
		return []
	doctype, name = kwargs.get("__doctype"), kwargs.get("__name")
	try:
		was = frappe.db.get_value(doctype, name, "docstatus")
	except Exception:  # noqa: BLE001 - unreadable: assume a draft
		was = None
	return [{"type": doctype, "name": str(name), "was": 0 if was is None else int(was), "docstatus": 1 if action == "submit" else 2}]


JOB_BOUND = "caffyne_upto"
JOB_ASKED = "caffyne_asked"
JOB_AGREED = "caffyne_agreed"
JOB_SCOPE = "caffyne_scope"
# A job queued by Caffyne's work is Caffyne's work too (through.py).
JOB_THROUGH = "caffyne_through"


def _carry_the_bound():
	"""Every job queued under an approval level carries it in its meta and runs within it (bound_in_job)."""
	from rq import Queue

	if getattr(Queue.enqueue_call, "_caffyne", False):
		return
	real = Queue.enqueue_call

	def enqueue_call(self, func, *a, **k):
		upto = _bound()
		if upto is not None and _the_sites_job(func):
			k["meta"] = {**(k.get("meta") or {}), JOB_BOUND: upto, JOB_ASKED: sorted(_asked()), JOB_AGREED: _agreed()}
		scope = frappe.local.flags.get("caffyne_scope")
		if scope is not None and _the_sites_job(func):
			k["meta"] = {**(k.get("meta") or {}), JOB_SCOPE: {"scope": scope, "routine": frappe.local.flags.get("caffyne_routine") or ""}}
		if _the_sites_job(func) and _through():
			k["meta"] = {**(k.get("meta") or {}), JOB_THROUGH: 1}
		return real(self, func, *a, **k)

	enqueue_call._caffyne = True
	Queue.enqueue_call = enqueue_call


def _through():
	from caffyne_connect.through import through

	return through()


def _the_sites_job(func):
	"""Whether a queued job is a Frappe site job (execute_job)."""
	from frappe.utils.background_jobs import execute_job

	return func is execute_job or func == f"{execute_job.__module__}.{execute_job.__name__}"


def bound_in_job(method=None, kwargs=None, transaction_type=None):
	"""When a job starts: restores the approval level, targets, approvals and routine scope it was queued under."""
	import rq

	from caffyne_connect import grants, rights

	grants.install()
	job = rq.get_current_job()
	meta = getattr(job, "meta", None) or {}
	# Watched when it is Caffyne's work.
	if str(method or "").startswith("caffyne_connect.") or JOB_BOUND in meta or isinstance(meta.get(JOB_SCOPE), dict):
		rights.watch()
	if isinstance(meta.get(JOB_SCOPE), dict):
		frappe.local.flags.caffyne_scope = meta[JOB_SCOPE].get("scope") or {}
		frappe.local.flags.caffyne_routine = meta[JOB_SCOPE].get("routine") or ""
	if meta.get(JOB_THROUGH):
		frappe.local.flags.caffyne_through = True
	if JOB_BOUND in meta:
		frappe.local.flags.caffyne_upto = clamped(meta[JOB_BOUND])
		frappe.local.flags.caffyne_asked = [tuple(a) for a in meta.get(JOB_ASKED) or []]
		agreed = [a for a in meta.get(JOB_AGREED) or [] if isinstance(a, dict)]
		frappe.local.flags.caffyne_agreed = [a for a in agreed if "count" not in a]
		frappe.local.flags.caffyne_shown = [a for a in agreed if "count" in a]


def _watching():
	return isinstance(getattr(frappe.local, "caffyne_saved", None), Noted) or _bound() is not None


def _marks():
	"""Frappe's own bookkeeping columns."""
	from frappe.database.database import Database
	from frappe.model import optional_fields

	return frozenset(getattr(Database, "OPTIONAL_COLUMNS", ())) | frozenset(optional_fields)


def _set_value_reader(set_value):
	"""A reader for Database.set_value's arguments on this Frappe version."""
	import inspect

	sig = inspect.signature(set_value)
	names = list(sig.parameters)
	field, value = names[3], names[4]

	def read(self, dt, dn, a, k):
		try:
			got = sig.bind(self, dt, dn, *a, **k)
		except TypeError:
			return None, None, True
		args = got.arguments
		return args.get(field), args.get(value), args.get("update_modified", True)

	return read


class _Classified:
	"""Marks writes already tracked."""

	def __enter__(self):
		frappe.local.flags.caffyne_classified = (frappe.local.flags.caffyne_classified or 0) + 1

	def __exit__(self, *exc):
		frappe.local.flags.caffyne_classified -= 1
		if not frappe.local.flags.caffyne_classified:
			frappe.local.flags.pop("caffyne_classified", None)


_STATE_SET = re.compile(r"\bset\b(?P<set>.*?)(?:\bwhere\b|$)", re.I | re.S)


def _straight(db, query):
	"""Rows of a submittable DocType written directly by SQL: unknown state, refused under any limit."""
	from caffyne_connect.transaction import _kind, _target

	if frappe.local.flags.caffyne_classified or _kind(query) != "rows":
		return
	table = _target(query)
	if not table.startswith("tab"):
		return
	first = query.lstrip().split(None, 1)[0].lower()
	if first in ("insert", "replace") and "docstatus" not in query.lower():
		return
	if first == "update":
		m = _STATE_SET.search(query)
		if not m or "docstatus" not in m.group("set").lower():
			return
	doctype = table[3:]
	# Existence first.
	if not frappe.db.exists("DocType", doctype):
		return
	meta = frappe.get_meta(doctype)
	if meta.istable or not meta.is_submittable:
		return
	upto = _bound()
	move = {"type": doctype, "name": None, "was": None, "docstatus": None}
	if not _goes(move, upto):
		did = "delete" if first == "delete" else "write"
		_refuse({"did": did, "doctype": doctype, "name": None, "upto": upto, "saved": False, "straight": True}, move)
	_moved(getattr(frappe.local, "caffyne_saved", None), doctype, None, None, None, unknown=True)


def _ways_from(doctype):
	from caffyne_connect.routine import _mappers

	try:
		return list(_mappers(doctype))
	except Exception:  # noqa: BLE001 - a kind with no form code to read
		return []


def _way_makes(path):
	"""The kind of record a mapper makes, read from its code; "" where none can be read."""
	import inspect

	key = f"{timed.READ}way_makes|{path}"
	held = frappe.cache().get_value(key)
	if held is not None:
		return held
	kind = ""
	try:
		code = inspect.getsource(inspect.unwrap(frappe.get_attr(path)))
		for m in re.finditer(r"[\"']doctype[\"']\s*:\s*[\"']([^\"']+)[\"']", code):
			if frappe.db.exists("DocType", m.group(1)) and not frappe.get_meta(m.group(1)).istable:
				kind = m.group(1)
				break
	except Exception:  # noqa: BLE001 - a method whose code cannot be read: its kind is not said
		kind = ""
	timed.keep(key, kind, 86400)
	return kind


def _ways_make(ways):
	return {w: k for w in ways or [] if (k := _way_makes(w))}


def _ways_facts(doctype):
	"""What a kind's form makes from its record, as facts of the site's code: its ways (mappers), the kind each makes,
	the kinds those make in turn (`then`), and the fields of this kind each made kind's own saves move (its
	status_updater, `moves`)."""
	ways = _ways_from(doctype)
	if not ways:
		return {}
	makes = _ways_make(ways)
	then = {kind: list(dict.fromkeys(_ways_make(_ways_from(kind)).values())) for kind in dict.fromkeys(makes.values())}
	moves = {}
	for way, kind in makes.items():
		try:
			updaters = getattr(frappe.new_doc(kind), "status_updater", None) or []
		except Exception:  # noqa: BLE001 - a kind whose new record cannot be made here: nothing of it
			continue
		fields = [u.get("target_parent_field") for u in updaters if isinstance(u, dict) and u.get("target_parent_dt") == doctype and u.get("target_parent_field")]
		if fields:
			moves[way] = list(dict.fromkeys(fields))
	return {"ways": ways, **({"makes": makes} if makes else {}), **({"then": {k: v for k, v in then.items() if v}} if any(then.values()) else {}), **({"moves": moves} if moves else {})}


def _is_row(doc):
	return bool(getattr(doc, "parentfield", None)) and bool(frappe.get_meta(doc.doctype).istable)


def _switched_on(doc, most=8):
	"""The on/off values a document holds beyond its kind's defaults, by label."""
	try:
		fields = frappe.get_meta(doc.doctype).fields
	except Exception:  # noqa: BLE001 - a kind with no meta to read
		return []
	return [df.label or df.fieldname for df in fields if df.fieldtype == "Check" and doc.get(df.fieldname) and not frappe.utils.cint(df.default)][:most]


def notes_a_rule(doc):
	from caffyne_connect.rights import notes_a_rule as notes

	return notes(doc)


# What a request wrote, as the site kept it, said on its answer (wrote_said).
WROTE_HEADER = "X-Caffyne-Wrote"
WROTE_MOST = 20


def _wrote(what, doctype, name, doc=None):
	"""Notes a record written in the open transaction, kept on commit."""
	db = getattr(frappe.local, "db", None)
	if db is None or not doctype or not name or _a_note(doctype, name, doc):
		return
	w = getattr(frappe.local, "caffyne_wrote", None)
	if w is None:
		w = frappe.local.caffyne_wrote = {"pending": [], "kept": [], "on": None}
	if w["on"] is not db or not w["pending"]:
		w["on"] = db
		db.after_commit.add(_wrote_kept)
		db.after_rollback.add(_wrote_undone)
	one = (what, str(doctype), str(name))
	if one not in w["pending"] and len(w["pending"]) < WROTE_MOST:
		w["pending"].append(one)


def _wrote_kept():
	w = getattr(frappe.local, "caffyne_wrote", None)
	if w:
		w["kept"] = (w["kept"] + [x for x in w["pending"] if x not in w["kept"]])[-WROTE_MOST:]
		w["pending"], w["on"] = [], None


def _wrote_undone():
	w = getattr(frappe.local, "caffyne_wrote", None)
	if w:
		w["pending"], w["on"] = [], None


def wrote_said(response=None, request=None):
	"""after_request: the records this request wrote, on its answer as WROTE_HEADER."""
	if response is None or request is None or not str(getattr(request, "path", "")).startswith("/api/"):
		return
	w = getattr(frappe.local, "caffyne_wrote", None) or {}
	response.headers[WROTE_HEADER] = json.dumps([{"what": a, "doctype": d, "name": n} for a, d, n in w.get("kept") or []])


def _watch_saving():
	"""Installs write tracking once per process: while a Caffyne call tracks writes, each document write is recorded,
	and checked against `upto` when set."""
	from frappe.model.base_document import BaseDocument

	if getattr(BaseDocument, "_caffyne_watched", False):
		return
	insert, update = BaseDocument.db_insert, BaseDocument.db_update

	def noted(what, original):
		def run(self, *a, **k):
			seen = getattr(frappe.local, "caffyne_saved", None)
			row = _is_row(self)
			mine = seen is not None and not row
			was = None
			if not row and _watching():
				if what == "made":
					_agreed_made(self)
				else:
					before = getattr(self, "_doc_before_save", None)
					was = before.get("docstatus") if before is not None else frappe.db.get_value(self.doctype, self.name, "docstatus")
				_within_the_level(self.doctype, self.name, was, self.get("docstatus") or 0, self)
			with _Classified():
				out = original(self, *a, **k)
			if not row:
				_wrote(what, self.doctype, self.name, self)
			if mine:
				seen.append((what, self.doctype, str(self.name)))
				if what == "made" and hasattr(seen, "on"):
					seen.on[(self.doctype, str(self.name))] = _switched_on(self)
					seen.names[(self.doctype, str(self.name))] = _records_named(self)
					seen.within[(self.doctype, str(self.name))] = {(d.doctype, str(d.name)) for d in getattr(seen, "saving", ()) if d is not self}
					seen.rows.update((d.doctype, str(d.name)) for d in getattr(seen, "saving", ()) if d is not self and _is_row(d))
					if notes_a_rule(self):
						seen.notes_of_rules.add((self.doctype, str(self.name)))
					if (failure := _caught_note(self)) is not None:
						seen.caught_notes.add((self.doctype, str(self.name)))
						if failure not in seen.caught:
							seen.caught.append(failure)
				_moved(seen, self.doctype, str(self.name), was, self.get("docstatus") or 0, made=what == "made")
			return out

		return run

	BaseDocument.db_insert = noted("made", insert)
	BaseDocument.db_update = noted("changed", update)
	BaseDocument._caffyne_watched = True
	from frappe.model.document import Document

	def saving(original):
		def run(*a, **k):
			seen = getattr(frappe.local, "caffyne_saved", None)
			stack = getattr(seen, "saving", None)
			if stack is None:
				return original(*a, **k)
			one = a[0]
			stack.append(one)
			try:
				return original(*a, **k)
			finally:
				if stack and stack[-1] is one:
					stack.pop()

		return run

	Document.insert = saving(Document.insert)
	Document._save = saving(Document._save)
	# A value set directly on one named document (set_value, db_set) counts as changed when it updates `modified`.
	from frappe.database.database import Database

	set_value = Database.set_value
	read = _set_value_reader(set_value)

	def set_noted(self, dt, dn, *a, **k):
		seen = getattr(frappe.local, "caffyne_saved", None)
		one = dn.get("name") if isinstance(dn, dict) and list(dn) == ["name"] else dn
		# Checked like any write by the state it leaves; only Frappe's bookkeeping columns are no change.
		field, value, moved = read(self, dt, dn, a, k)
		marks_only = all(f in _marks() for f in (list(field) if isinstance(field, dict) else [field]))
		state = field.get("docstatus") if isinstance(field, dict) else value if field == "docstatus" else None
		was = now = None
		single = isinstance(one, (str, int)) and one != dt
		if _watching() and single:
			try:
				table = frappe.get_meta(dt).istable
			except Exception:  # noqa: BLE001 - unknown DocType: not checked
				table = True
			if not table and (state is not None or not marks_only):
				was = self.get_value(dt, one, "docstatus")
				if was is not None:
					now = int(state) if state is not None else int(was)
					_within_the_level(dt, one, was, now)
		marking = single and state is None and marks_only
		if marking:
			frappe.local.flags.caffyne_marking = (frappe.local.flags.caffyne_marking or 0) + 1
		try:
			with _Classified():
				out = set_value(self, dt, dn, *a, **k)
		finally:
			if marking:
				frappe.local.flags.caffyne_marking -= 1
		if single and not marks_only:
			try:
				if not frappe.get_meta(dt).istable:
					_wrote("changed", dt, one)
			except Exception:  # noqa: BLE001 - unknown DocType: not a record
				pass
		if seen is not None and single:
			try:
				if not frappe.get_meta(dt).istable:
					if moved:
						seen.append(("changed", dt, str(one)))
					if state is not None or not marks_only:
						_moved(seen, dt, str(one), was, now)
			except Exception:  # noqa: BLE001 - unknown DocType: not recorded
				pass
		return out

	Database.set_value = set_noted

	# A document deleted: checked and recorded by what it deletes.
	from frappe.model import delete_doc as deleting

	from_table = deleting.delete_from_table

	def delete_from_table(doctype, name, *a, **k):
		try:
			meta = frappe.get_meta(doctype)
			if not meta.istable and not meta.issingle:
				_wrote("deleted", doctype, name)
		except Exception:  # noqa: BLE001 - unknown DocType: not a record
			pass
		if _watching():
			try:
				meta = frappe.get_meta(doctype)
				judged = not meta.istable and not meta.issingle
			except Exception:  # noqa: BLE001 - unknown DocType: not checked
				judged = False
			if judged and not _a_note(doctype, name):
				_judge_delete(doctype, name)
				seen = getattr(frappe.local, "caffyne_saved", None)
				if seen is not None:
					seen.append(("deleted", doctype, str(name)))
		with _Classified():
			return from_table(doctype, name, *a, **k)

	deleting.delete_from_table = delete_from_table

	real_sql = Database.sql

	def sql(self, query, *args, **kwargs):
		if kwargs.get("run", True) is not False and not kwargs.get("explain") and _watching():
			_straight(self, query if isinstance(query, str) else str(query))
		return real_sql(self, query, *args, **kwargs)

	sql._real = getattr(real_sql, "_real", real_sql)
	Database.sql = sql
	_carry_the_bound()


_watch_saving()


@contextmanager
def noting():
	"""Tracks what the site writes while the block runs; yields a list."""
	outer = getattr(frappe.local, "caffyne_saved", None)
	if outer is not None:
		yield outer
		return
	frappe.local.caffyne_saved = Noted()
	try:
		yield frappe.local.caffyne_saved
	finally:
		frappe.local.caffyne_saved = None


def left(saved, records=()):
	"""The documents as this write left them, {doctype: {name: modified}}, read as the user."""
	asked = [(d, str(n)) for d, n in records if d and n]
	made = {(d, n) for w, d, n in saved if w == "made"}
	kinds = {}
	for d, n in asked + [(d, n) for w, d, n in saved if w == "changed" and (d, n) not in made]:
		kinds.setdefault(d, [])
		if n not in kinds[d]:
			kinds[d].append(n)
	out, many = {}, 0
	for d, names in list(kinds.items())[:20]:
		try:
			meta = frappe.get_meta(d)
			if meta.istable or meta.issingle:
				continue
			rows = frappe.get_list(d, filters={"name": ["in", names[:100]]}, fields=["name", "modified"], limit_page_length=0, order_by="name asc")
		except Exception:  # noqa: BLE001 - a DocType the user may not read: omitted
			continue
		for r in rows:
			if many >= 100:
				break
			out.setdefault(d, {})[str(r.name)] = str(r.modified)
			many += 1
	return out


def read(method, args=None):
	"""Runs a call marked read-only, as the user, in a read-only transaction. Any other method is answered {asks}."""
	fn = _function(method)
	if not _declared_read(fn):
		return {"asks": True}
	args = frappe.parse_json(args) if isinstance(args, str) else (args or {})
	from caffyne_connect.ask import primary
	from caffyne_connect.transaction import read_only as read_only_transaction

	with primary(), read_only_transaction() as wrote:
		from caffyne_connect.kernel import NotARead

		try:
			result = _answer(served(fn, **args))
		except frappe.InReadOnlyMode:
			frappe.local.message_log = []
			refuse(NotARead, method=method, wrote=True)
		if wrote():
			refuse(NotARead, method=method, wrote=True)
	return {"result": result}


def _as_the_page_calls_it(method, http):
	"""The function a page's server call reaches, resolved and permitted as Frappe's handler does; None when it would
	not run."""
	import frappe.handler

	cmd = _in_its_place(str(method or ""))
	try:
		from frappe.core.doctype.server_script.server_script_utils import get_server_script_map

		script = get_server_script_map().get("_api", {}).get(cmd)
	except Exception:  # noqa: BLE001 - a site without server scripts
		script = None
	if script:
		return (lambda **_: frappe.handler.run_server_script(script)), False
	logs = getattr(frappe.local, "debug_log", None)
	had = list(logs) if logs is not None else None
	try:
		fn = frappe.handler.get_attr(cmd)
	except Exception:  # noqa: BLE001 - no such function: the handler would not run it
		return None
	finally:
		# This request's log is put back.
		if had is not None:
			logs[:] = had
	if fn is not _runs_a_records_method():
		try:
			frappe.is_whitelisted(fn)
		except Exception:  # noqa: BLE001 - not permitted for this user
			return None
		allowed = frappe.allowed_http_methods_for_whitelisted_func.get(fn) or []
		if allowed and str(http or "POST").upper() not in {m.upper() for m in allowed}:
			return None
	return (lambda **given: served(fn, **given)), _declared_read(fn)


def _page_request(method, http, body, content_type, query, path=""):
	"""Rebuilds the page's request as the site would receive it."""
	from werkzeug.test import EnvironBuilder
	from werkzeug.wrappers import Request

	asking = getattr(frappe.local, "request", None)
	own = {"content-type", "content-length", "x-caffyne-pass"}
	headers = [(k, v) for k, v in (asking.headers.items() if getattr(asking, "headers", None) is not None else []) if k.lower() not in own]
	return Request(EnvironBuilder(path=path or f"/api/method/{method}", method=str(http or "POST").upper(), data=(body or "").encode(), content_type=content_type or None, query_string=query or None, headers=headers).get_environ())


def _parsed(method, http, body, content_type, query, request=None):
	"""The call's arguments as the site's request parser produces them."""
	from frappe.app import make_form_dict

	request = request or _page_request(method, http, body, content_type, query)
	had = getattr(frappe.local, "form_dict", None)
	try:
		# An empty form_dict, as a new request starts with.
		frappe.local.form_dict = frappe._dict()
		make_form_dict(request)
		return frappe._dict(frappe.local.form_dict)
	finally:
		frappe.local.form_dict = had


@frappe.whitelist(methods=["POST"])
def page_call(method, http="POST", body=None, content_type="", query="", **unknown):
	"""Judges a call the page sends while Caffyne presses something on it: a declared read goes as sent; anything else
	waits for the person's yes, then goes once, sealed to that exact request."""
	unknown = sorted(k for k in unknown if k != "cmd")
	if unknown or body is None:
		return {"failed": True, "error": {"kind": "Misshapen", "facts": {"what": "page_call", "unknown": unknown, "body": body is not None}}}
	found = _as_the_page_calls_it(method, http)
	if found is None:
		return {"failed": True, "error": {"kind": "Unknown", "facts": {"what": "page_method", "name": str(method)}}}
	if found[1]:
		return {"reads": True}
	try:
		given = _parsed(method, http, body, content_type, query)
	except Exception as err:  # noqa: BLE001 - a body the site would refuse to parse
		from caffyne_connect.routine import refused

		return {"failed": True, "error": {"kind": type(err).__name__, "facts": refused(err)}}
	from caffyne_connect.kept import pass_for

	return {"changes": True, "pass": pass_for(method, http, given)}

