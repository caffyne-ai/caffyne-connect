"""Site methods Caffyne calls for routines and for the person's own requests. Every call runs as the person, an enabled
System User; records are made and changed as their forms do it."""

import inspect
import json

import frappe
from frappe.model.document import Document

from caffyne_connect import ends, grants, source, timed
from caffyne_connect.api import CannotSignIn, from_platform, opened, reached_by_call
from caffyne_connect.refusing import MadeFrom, Misshapen, NotAllowed, PartEdit, RoutineBound, Unknown, Unsaid, refuse

def _as(user, run="", reading=False, own=False):
	"""Acts as this user only as the call carries: the person's own token or a routine's grant. own: only the person's
	token. reading: a reader's grant is enough. run: the routine run its saves belong to."""
	from caffyne_connect import calls, grants, tokens

	asked = (user or "").strip().lower()
	# Already decided in this call for this person, at the same or a higher need.
	held = frappe.local.flags.get("caffyne_door")
	if held and asked in (held["asked"], held["user"].lower()) and (reading or not held["reading"]) and (held["own"] or not own):
		if run:
			frappe.flags.caffyne_run = str(run)[:200]
		return
	generation = from_platform(noted=False)
	frappe.flags.caffyne_run = str(run or "")[:200]
	user = asked
	named = grants.header(grants.ROUTINE_HEADER)
	behalf, routine = ("routine", "") if named else ("person", "")
	if not user:
		calls.refused("cannot sign in", "", behalf, named, generation)
		refuse(CannotSignIn)
	try:
		if named:
			if own:
				raise grants.NoGrant("own_token_needed")
			user, scope, routine = grants.routine(named, user)
			if scope.get("reading") and not reading:
				raise grants.NoGrant("reader_only_reads")
			frappe.local.flags.caffyne_scope, frappe.local.flags.caffyne_routine = scope, routine
			frappe.local.flags.caffyne_actor = f"routine:{routine}"
		else:
			user, frappe.local.flags.caffyne_actor = tokens.person(user)
	except (grants.NoGrant, tokens.NoToken) as err:
		calls.refused(f"{'grant' if isinstance(err, grants.NoGrant) else 'token'}: {err}", user, behalf, routine or named, generation)
		raise
	found = frappe.db.get_value("User", {"name": user, "user_type": "System User"}, ["name", "enabled"], as_dict=True) if user and user.lower() not in {u.lower() for u in frappe.STANDARD_USERS} else None
	if not found or not found.enabled:
		calls.refused("cannot sign in", user, behalf, routine or run, generation)
		refuse(CannotSignIn)
	frappe.set_user(found.name)
	_perms_kept(found.name)
	from caffyne_connect import access

	frappe.local.flags.caffyne_access = True
	try:
		access.refuse_unless("read")
	except access.NotGiven:
		calls.refused("access", found.name, behalf, routine or run, generation)
		raise
	calls.allowed(found.name, behalf, routine or run, generation)
	frappe.local.flags.caffyne_door = {"asked": asked, "user": found.name, "reading": bool(reading), "own": not named}


# The person's built permissions, kept up to PERMS_FOR_S seconds per their permission state.
PERMS_FOR_S = 60
_PERMS = {}


def _perms_state(user):
	"""The site's permission state for this person: roles, and when shares, user permissions and role rules last
	changed."""
	roles = tuple(sorted(frappe.get_roles(user)))
	rows = frappe.db.sql(
		"""select count(*), max(modified) from `tabDocShare` where user=%(user)s
		union all select count(*), max(modified) from `tabUser Permission` where user=%(user)s
		union all select count(*), max(modified) from `tabCustom DocPerm`
		union all select count(*), max(modified) from `tabDocPerm`""",
		{"user": user},
	)
	return roles, tuple((int(n or 0), str(m or "")) for n, m in rows)


def _perms_kept(user):
	"""The person's built permissions for this request, kept while fresh under the same permission state."""
	import time

	from frappe.utils.user import UserPermissions

	try:
		key = (frappe.local.site, user, _perms_state(user))
	except Exception:
		return
	now = time.monotonic()
	held = _PERMS.get(key)
	if held and now - held[0] < PERMS_FOR_S:
		frappe.local.user_perms = held[1]
		return
	perms = UserPermissions(user)
	perms.build_permissions()
	for k in [k for k, v in _PERMS.items() if now - v[0] >= PERMS_FOR_S or k[:2] == key[:2]]:
		_PERMS.pop(k, None)
	_PERMS[key] = (now, perms)
	frappe.local.user_perms = perms


def _may_make():
	from caffyne_connect import settings

	if not settings.routines_make_records():
		refuse(RoutineBound, what="make")


def a_routine(trying=False):
	"""Whether this is a routine's own change: its grant, or its Try."""
	return bool(trying or grants.header(grants.ROUTINE_HEADER))


def held_if_routine(trying=False):
	"""A routine's own change needs the site's "Routines can create Drafts"; a person's needs only their own rights."""
	if a_routine(trying):
		_may_make()


def _kind(doctype, routine=True):
	"""A row of another record is never acted on alone; a single record only by a person, never by a routine."""
	meta = frappe.get_meta(doctype)
	if meta.istable or (routine and meta.issingle):
		refuse(RoutineBound, what="settings", doctype=doctype)
	return meta


def in_its_workflow(doc):
	"""For a record under a workflow, what its state lets this person do: whether they may edit it, their steps, and
	others' steps with the role each needs. None without a workflow."""
	from frappe.model.workflow import get_transitions, get_workflow_name

	flow = get_workflow_name(doc.doctype)
	if not flow or doc.is_new():
		return None
	wf = frappe.get_cached_doc("Workflow", flow)
	state = doc.get(wf.workflow_state_field or "workflow_state") or next(
		(s.state for s in wf.states if int(s.doc_status or 0) == int(doc.docstatus or 0)), ""
	)
	roles = set(frappe.get_roles())
	editors = sorted({str(s.allow_edit) for s in wf.states if s.state == state and s.allow_edit})
	try:
		theirs = [str(t.get("action")) for t in get_transitions(doc)]
	except Exception:  # noqa: BLE001 - the site finds no step open to them
		theirs = []
	others = {}
	for t in wf.transitions:
		if t.state == state and t.action not in theirs and t.allowed not in roles:
			others.setdefault(str(t.action), str(t.allowed))
	out = {"state": state, "they_may_change_it": bool(roles & set(editors)), "steps_they_may_take": list(dict.fromkeys(theirs))}
	if not out["they_may_change_it"] and editors:
		out["changed_only_by_role"] = editors
	if others:
		out["steps_only_others_take"] = [{"step": a, "by_someone_with_role": r} for a, r in others.items()]
	return out


def _record(doc):
	"""A record a write left, by its kind and name, and the state this step left it in: kernel._written reads it whole,
	with its facts (facts), once the batch is done."""
	return {"type": doc.doctype, "name": doc.name, "docstatus": int(doc.docstatus or 0)}


def record(doctype, name):
	"""A record as the person now reads it, whole ({doctype, name, doc}), with its facts."""
	from frappe.client import get

	return {"doctype": doctype, "name": name, "doc": get(doctype, name), **facts(frappe.get_doc(doctype, name))}


def facts(doc):
	"""What only the site can tell of a record beside its fields: the currency of each money field (and of each table's
	money columns, by its first line), the lines it holds no price for, how its workflow stands for the person, whether
	its form runs checks only its screen runs, and its own website page."""
	out = {}
	money = _currencies(doc)
	if money:
		out["currencies"] = money
	unpriced = _unpriced(doc)
	if unpriced:
		out["unpriced"] = unpriced
	flow = in_its_workflow(doc)
	if flow:
		out["in_its_workflow"] = flow
	if _screen_only(doc.doctype):
		out["screen_only"] = True
	page = page_of(doc)
	if page:
		out["page"] = page
	return out


def _currencies(doc):
	"""{field: currency} for the record's money fields, and {"table.field": currency} for its tables' by their first
	line, as the site reads a field's currency (get_field_currency)."""
	from frappe.model.meta import get_field_currency

	out = {}
	for df in doc.meta.fields:
		if df.fieldtype == "Currency" and doc.get(df.fieldname) is not None:
			code = get_field_currency(df, doc)
			if code:
				out[df.fieldname] = str(code)
		elif df.fieldtype in frappe.model.table_fields and doc.get(df.fieldname):
			row = doc.get(df.fieldname)[0]
			for cdf in frappe.get_meta(df.options).fields:
				if cdf.fieldtype == "Currency":
					code = get_field_currency(cdf, row)
					if code:
						out[f"{df.fieldname}.{cdf.fieldname}"] = str(code)
	return out


_PAIRING = {}


def _pairings(row_meta, meta):
	"""Each kind the site keeps a money figure in for one line of a record (a price on a price list): [(kind, [(its
	field, "row" or "doc", the field there)])]."""
	key = (getattr(frappe.local, "site", ""), row_meta.name, meta.name)
	if key in _PAIRING:
		return _PAIRING[key]
	row_links, doc_links = {}, {}
	for df in row_meta.fields:
		if df.fieldtype == "Link":
			row_links.setdefault(df.options, df.fieldname)
	for df in meta.fields:
		if df.fieldtype == "Link":
			doc_links.setdefault(df.options, df.fieldname)
	found = []
	rows = frappe.get_all("DocField", filters={"fieldtype": "Link", "reqd": 1, "options": ["in", list(set(row_links) | set(doc_links))], "parenttype": "DocType"}, fields=["parent", "fieldname", "options"], limit_page_length=0)
	for kind in sorted({r.parent for r in rows} - {row_meta.name, meta.name}):
		try:
			k = frappe.get_meta(kind)
		except Exception:  # noqa: BLE001 - a kind whose definition cannot be read holds nothing for it
			continue
		if k.istable or k.issingle or not any(df.fieldtype == "Currency" and df.reqd for df in k.fields):
			continue
		need = [df for df in k.fields if df.fieldtype == "Link" and df.reqd]
		def there(df, links, m):
			same = m.get_field(df.fieldname)
			return same.fieldname if same and same.fieldtype == "Link" and same.options == df.options else links[df.options]
		by = [(df.fieldname, "row", there(df, row_links, row_meta)) if df.options in row_links else (df.fieldname, "doc", there(df, doc_links, meta)) if df.options in doc_links else None for df in need]
		if None in by or not any(b[1] == "row" for b in by) or not any(b[1] == "doc" for b in by):
			continue
		found.append((kind, by))
	_PAIRING[key] = found
	return found


def _unpriced(doc):
	"""Each line whose figures stand at 0 because the site holds no price for it: the line (by what its list shows),
	its table, its figures, the kind that holds none, and the record's fields that kind is held by."""
	out = []
	try:
		for tdf in doc.meta.get_table_fields():
			rmeta = frappe.get_meta(tdf.options)
			figures = [d for d in rmeta.fields if d.fieldtype == "Currency" and d.in_list_view]
			if not figures:
				continue
			pairs = _pairings(rmeta, doc.meta)
			if not pairs:
				continue
			shown = [d for d in rmeta.fields if d.fieldtype == "Link" and d.in_list_view]
			for row in doc.get(tdf.fieldname) or []:
				if any(frappe.utils.flt(row.get(d.fieldname)) for d in figures):
					continue
				for kind, by in pairs:
					filters = {f: (row if at == "row" else doc).get(there) for f, at, there in by}
					if any(not v for v in filters.values()) or frappe.db.exists(kind, filters):
						continue
					on = [[there, doc.get(there)] for _f, at, there in by if at == "doc"]
					label = next((str(row.get(d.fieldname)) for d in shown if row.get(d.fieldname)), str(row.get("idx")))
					out.append({"row": label, "table": tdf.fieldname, "figures": [d.fieldname for d in figures], "lacks": kind, "on": on})
				if len(out) >= 6:
					return out
	except Exception:  # noqa: BLE001 - said as it stands where its lines cannot be read
		return out
	return out


def page_of(doc):
	"""The address of the record's own website page, where it has one; None otherwise."""
	try:
		from frappe.website.website_generator import WebsiteGenerator
	except ImportError:
		return None
	if not isinstance(doc, WebsiteGenerator) or not doc.get("route"):
		return None
	try:
		live = doc.is_website_published()
	except Exception:
		live = False
	return "/" + str(doc.route).strip("/") if live else None


def _came_to(doc, wanted, did):
	"""The outcome of a submit or cancel, read back from the record: done, queued, or refused."""
	before = {df.fieldname: doc.get(df.fieldname) for df in doc.meta.fields if df.fieldtype in WRITTEN}
	doc = frappe.get_doc(doc.doctype, doc.name)
	if int(doc.docstatus or 0) == wanted:
		return {**_record(doc), "did": did}
	try:
		queued = frappe.db.exists("Submission Queue", {"ref_doctype": doc.doctype, "ref_docname": doc.name, "status": "Queued"})
	except Exception:  # noqa: BLE001 - a Frappe version without a Submission Queue
		queued = None
	if queued:
		return {**_record(doc), "did": "queued", "for": did}
	wrote = _written(doc, before)
	refuse(NotDone, doctype=doc.doctype, name=doc.name, did=did, docstatus=int(doc.docstatus or 0), submittable=int(doc.meta.is_submittable or 0), **({"wrote": wrote} if wrote else {}))


class NotDone(frappe.ValidationError):
	"""A submit or cancel the site went through without doing: the record stays as it was. facts: {doctype, name, did,
	docstatus, submittable, wrote?: the text it wrote on the record as it undid it}."""


class StandardFields(frappe.ValidationError):
	"""Values given for standard fields only the site sets. facts: {doctype, fields}."""


WRITTEN = ("Small Text", "Text", "Long Text", "Text Editor", "Data")
# The most text fields a refusal carries of what the site wrote, and of each one.
WROTE_FIELDS, WROTE_MOST = 5, 2000


def _written(doc, before):
	"""The text the site wrote on the record while undoing a submit or cancel itself, field by field as it wrote it."""
	return [str(doc.get(df.fieldname))[:WROTE_MOST] for df in doc.meta.fields if df.fieldtype in WRITTEN and doc.get(df.fieldname) and doc.get(df.fieldname) != before.get(df.fieldname)][:WROTE_FIELDS]


def _screen_only(doctype):
	"""Whether a DocType's form runs Client Scripts a direct save would skip."""
	try:
		mine = frappe.get_all("Client Script", filters={"dt": doctype, "enabled": 1}, fields=["view"], ignore_permissions=True)
	except Exception:  # noqa: BLE001 - a site without Client Scripts
		return False
	return any((c.get("view") or "Form") == "Form" for c in mine)


def _warning(entry):
	"""A message the site logged while saving, as plain text; transient alerts are not warnings."""
	if isinstance(entry, str) and entry.startswith("{"):
		try:
			entry = json.loads(entry)
		except ValueError:
			pass
	if isinstance(entry, dict):
		if entry.get("alert"):
			return ""
		entry = entry.get("message", "")
	return frappe.utils.strip_html(str(entry or "")).strip()


def refused(err):
	"""A refusal as data: the words the site's form shows (`shown`), the scope a routine's grant does not reach
	(`outside`), the reason the site's access rule gave (`access`), and for an error with no words of its own the line
	it stopped on (`stopped`). Read once, as the refusal is met, and kept on it. Where a custom app's fault was raised
	goes on the answer apart (api.noted_where)."""
	from caffyne_connect.api import noted_where

	if isinstance(getattr(err, "caffyne_refused", None), dict):
		return err.caffyne_refused
	out = {"shown": _shown_for(err)}
	if isinstance(err, frappe.PermissionError):
		outside, ungiven = frappe.local.flags.get("caffyne_out_of_scope"), frappe.local.flags.get("caffyne_access_refused")
		if outside:
			out["outside"] = str(outside)
		elif ungiven:
			out["access"] = ungiven
	if not isinstance(getattr(err, "facts", None), dict) and (_says_nothing(err) or _raised_by_python(err)) and out["shown"] == (str(err) or type(err).__name__):
		out["stopped"] = _stopped_on(err)
	noted_where(err)
	try:
		err.caffyne_refused = out
	except AttributeError:  # an error that holds no attributes: read again when asked
		pass
	return out


def _shown_for(err):
	"""A refusal in the words the site's form shows, which may differ from the exception's."""
	own = frappe.utils.strip_html(str(err) or "").strip()
	shown = list(dict.fromkeys(w for w in (_warning(m) for m in (frappe.local.message_log or [])) if w))
	if shown and own not in shown:
		return " ".join(shown)
	return own or type(err).__name__


def _says_nothing(err):
	"""An error whose message says nothing anyone can act on."""
	own = str(err)
	return not own.strip() or (len(err.args) == 1 and own == repr(err.args[0]))


def _raised_by_python(err):
	"""An error Python itself raised, not one the site's code raised with words of its own."""
	import linecache
	import traceback

	frames = list(traceback.walk_tb(err.__traceback__))
	if not frames or isinstance(err, frappe.ValidationError):
		return False
	frame, line = frames[-1]
	return not linecache.getline(frame.f_code.co_filename, line).lstrip().startswith("raise")


def _stopped_on(err):
	"""Where an error with no words of its own stopped: its kind, its message, and the line of code with its file and
	function; for an import inside the script sandbox, the date and time helpers it offers instead (`imports`)."""
	import linecache
	import os
	import traceback

	out = {"kind": type(err).__name__, "message": str(err)}
	if isinstance(err, KeyError) and err.args == ("__import__",):
		try:
			from frappe.utils.safe_exec import get_safe_globals

			offered = get_safe_globals()["frappe"]["utils"]
		except Exception:  # noqa: BLE001 - said without the helpers
			offered = {}
		return {**out, "imports": [w for w in ("format_date", "formatdate", "format_datetime", "format_time", "getdate") if w in offered]}
	frames = list(traceback.walk_tb(err.__traceback__))
	if frames:
		frame, line = frames[-1]
		out.update(code=linecache.getline(frame.f_code.co_filename, line).strip(), file=os.path.basename(frame.f_code.co_filename), function=frame.f_code.co_name)
	return out


# What a routine may be granted: kinds and what may be done with each, reports, and its readers.
PTYPES = frozenset(("read", "select", "report", "print", "export", "email", "create", "write", "submit", "cancel", "amend", "delete", "share"))


def _scope(given):
	"""A scope as sent, kept to its shape, with each report's kind added."""
	given = json.loads(given) if isinstance(given, str) else (given or {})
	kinds = {}
	for doctype, ptypes in (given.get("kinds") or {}).items():
		if isinstance(doctype, str) and frappe.db.exists("DocType", doctype):
			kinds.setdefault(doctype, set()).update(p for p in (ptypes or []) if p in PTYPES)
	reports = [str(r) for r in given.get("reports") or [] if isinstance(r, str) and frappe.db.exists("Report", r)]
	for r in reports:
		ref = frappe.db.get_value("Report", r, "ref_doctype")
		if ref:
			kinds.setdefault(ref, set()).update(("read", "report"))
	if reports:
		kinds.setdefault("Report", set()).add("read")
	readers = given.get("readers") or {}
	out = {
		"kinds": {k: sorted(v) for k, v in sorted(kinds.items()) if v},
		"reports": reports,
		"readers": {
			"users": sorted({str(u).strip().lower() for u in readers.get("users") or [] if str(u).strip()}),
			"roles": sorted({str(r) for r in readers.get("roles") or [] if frappe.db.exists("Role", str(r))}),
		},
	}
	return out


def _scope_said(scope):
	"""What a scope lets a routine do, as a System Manager reads it."""
	lines = [f"{kind}: {', '.join(ptypes)}" for kind, ptypes in scope["kinds"].items()]
	if scope["reports"]:
		lines.append("Reports: " + ", ".join(scope["reports"]))
	return "\n".join(lines)


def grant(user, routine, title, scope):
	"""Makes a routine's grant when its person publishes it, revoking the one before. Returns its name."""
	from caffyne_connect import grants

	_as(user, own=True)
	acting = frappe.session.user
	routine = str(routine or "").strip()[:140]
	if not routine:
		refuse(Unsaid, needs="routine")
	scope = _scope(scope)
	readers = scope["readers"]
	for old in frappe.get_all(grants.DOCTYPE, filters={"routine": routine, "revoked": 0}, pluck="name"):
		frappe.db.set_value(grants.DOCTYPE, old, {"revoked": 1, "revoked_on": frappe.utils.now(), "revoked_by": acting})
	doc = frappe.get_doc({
		"doctype": grants.DOCTYPE, "routine": routine, "title": str(title or "")[:140] or routine, "user": acting,
		"scope": json.dumps(scope, indent=1), "does": _scope_said(scope),
		"reads_as": ", ".join([*readers["users"], *(f"{r} (role)" for r in readers["roles"])]),
	})
	doc.flags.name_set = True
	doc.name = frappe.generate_hash(length=20)
	doc.insert(ignore_permissions=True)
	return {"grant": doc.name}


def ungrant(routine):
	"""Revokes every grant of a routine unpublished or deleted in Caffyne."""
	from caffyne_connect import grants

	from_platform()
	gone = frappe.get_all(grants.DOCTYPE, filters={"routine": str(routine or "")[:140], "revoked": 0}, pluck="name")
	for name in gone:
		frappe.db.set_value(grants.DOCTYPE, name, {"revoked": 1, "revoked_on": frappe.utils.now()})
	return {"revoked": len(gone)}


def readable_records(doctype, names):
	"""The records, of those given, the person may read by both the list query and has_permission, in order."""
	names = list(dict.fromkeys(str(n) for n in names or []))
	if not names:
		return []
	if not frappe.get_meta(doctype).issingle:
		listed = {str(n) for n in frappe.get_list(doctype, filters={"name": ["in", names]}, pluck="name", limit_page_length=0)}
		names = [n for n in names if n in listed]
	may = []
	for name in names:
		try:
			doc = frappe.get_doc(doctype, name)
		except frappe.DoesNotExistError:
			continue
		if frappe.has_permission(doctype, "read", doc=doc):
			may.append(name)
	return may


@reached_by_call
def moved(user, doctype, names):
	"""For workflow documents the user may read: who last moved each into its state, from which, and the states they may
	move it to. Read-only."""
	from frappe.desk.form.load import get_versions
	from frappe.model.workflow import get_transitions, get_workflow_name

	_as(user, reading=True)
	names = frappe.parse_json(names) if isinstance(names, str) else (names or [])
	if not isinstance(names, list) or len(names) > 500 or not all(isinstance(n, str) and n for n in names):
		refuse(Misshapen, what="names", most=500)
	flow = get_workflow_name(doctype)
	if not flow or not names:
		return {}
	field = frappe.get_cached_doc("Workflow", flow).workflow_state_field or "workflow_state"
	out = {}
	for name in frappe.get_list(doctype, filters={"name": ["in", names]}, pluck="name", limit_page_length=len(names)):
		doc = frappe.get_doc(doctype, name)
		if not doc.has_permission("read"):
			continue
		last = _last_move(doc, field, get_versions)
		if last is not None:
			last["to"] = sorted({t.get("next_state") for t in get_transitions(doc) if t.get("next_state")})
			out[name] = last
	return out


def _last_move(doc, field, get_versions):
	"""Who moved a document into its present state, and from which."""
	for v in get_versions(doc):
		change = next((c for c in (frappe.parse_json(v.data) or {}).get("changed") or [] if len(c) == 3 and c[0] == field), None)
		if change and change[2] == doc.get(field):
			return {"by": v.owner, "from": str(change[1] or "")}
	from frappe.desk.form.load import get_comments

	logs = sorted(get_comments(doc.doctype, doc.name, "Workflow") or [], key=lambda c: str(c.get("creation")))
	if logs and logs[-1].get("content") == doc.get(field):
		return {"by": logs[-1].get("owner"), "from": str(logs[-2].get("content") or "") if len(logs) > 1 else ""}
	return None


# ---- structured values stored in text fields ----
_OPENS = {"{": "}", "[": "]"}


def _misclosed(text):
	"""(the ending it has, the ending it needs) for JSON text whose closing brackets do not match; None otherwise."""
	whole = str(text).strip()
	if whole[:1] not in _OPENS:
		return None
	try:
		json.loads(whole)
		return None
	except ValueError:
		pass
	body = whole.rstrip("}] \t\r\n")
	open_now, in_text, escaped = [], False, False
	for ch in body:
		if in_text:
			if escaped:
				escaped = False
			elif ch == "\\":
				escaped = True
			elif ch == '"':
				in_text = False
		elif ch == '"':
			in_text = True
		elif ch in _OPENS:
			open_now.append(_OPENS[ch])
		elif ch in "}]":
			if not open_now or open_now.pop() != ch:
				return None
	if in_text or not open_now:
		return None
	needs = "".join(reversed(open_now))
	try:
		json.loads(body + needs)
	except ValueError:
		return None
	return whole[len(body):], needs


def _standard_refused(doctype, values, made=False):
	"""Refuses standard fields only the site sets. A new record may be given its name, and any record a field its kind
	declares as its own."""
	from frappe.model import child_table_fields, default_fields

	kept = {"name"} if made else set()
	meta = frappe.get_meta(doctype)
	bad = [k for k in values if k in (*default_fields, *child_table_fields) and k not in kept and not (k == "doctype" and values[k] == doctype) and not meta.get_field(k)]
	if bad:
		refuse(StandardFields, doctype=doctype, fields=bad)
	# A field the kind does not have is refused.
	missing = [k for k in values if not meta.get_field(k) and k not in (*default_fields, *child_table_fields) and not str(k).startswith("__")]
	if missing:
		refuse(Unknown, what="field", doctype=doctype, names=missing)


def _as_held(doctype, values, made=False, row=False):
	"""Values converted to how their fields store them; nested values in a text field become compact JSON."""
	if not isinstance(values, dict):
		return values
	if not row:
		_standard_refused(doctype, values, made)
	from frappe.model import table_fields

	meta = frappe.get_meta(doctype)
	out = {}
	for key, value in values.items():
		df = meta.get_field(key)
		if df is None:
			out[key] = value
		elif df.fieldtype in table_fields:
			def rows(given, of=df.options):
				return [_as_held(of, r, row=True) if isinstance(r, dict) else r for r in given] if isinstance(given, list) else given

			if isinstance(value, dict) and value and set(value) <= {"rows", "remove", "all"}:
				out[key] = rows(value.get("all") or value.get("rows") or []) if made else {k: rows(v) if k != "remove" else v for k, v in value.items()}
			else:
				out[key] = rows(value)
		elif isinstance(value, (dict, list)):
			out[key] = json.dumps(value, separators=(",", ":"), ensure_ascii=False)
		else:
			wrong = _misclosed(value) if isinstance(value, str) else None
			if wrong:
				refuse(Misshapen, what="misclosed", field=df.label or key, ends=wrong[0], needs=wrong[1])
			out[key] = value
	return out


# ---- partial edits of a structure ----


def _steps(at):
	at = str(at or "")
	if at in ("", "/"):
		return []
	if not at.startswith("/"):
		at = "/" + at
	return [step.replace("~1", "/").replace("~0", "~") for step in at.split("/")[1:]]


def _holding(root, where):
	found = []

	def look(node, path):
		if isinstance(node, dict):
			if all(k in node and node[k] == v for k, v in where.items()):
				found.append(path)
			for k, v in node.items():
				look(v, path + [k])
		elif isinstance(node, list):
			for i, v in enumerate(node):
				look(v, path + [str(i)])

	look(root, [])
	return found


def _shape_of(node):
	"""What a place in a structure holds, as facts: its keys, its count of items, or a single value."""
	if isinstance(node, dict):
		return {"keys": list(node)[:20]}
	if isinstance(node, list):
		return {"items": len(node)}
	return {"single": True}


def _part_changed(root, edit, label):
	"""Applies one edit (set, insert or remove) to a structure."""
	where = edit.get("where")
	path = []
	if where:
		if not isinstance(where, dict) or not where:
			refuse(PartEdit, what="where", label=label)
		found = _holding(root, where)
		if len(found) != 1:
			refuse(PartEdit, what="holding", label=label, where=where, found=len(found))
		path = found[0]
	path = path + _steps(edit.get("at"))
	taking_out = bool(edit.get("remove"))
	if not path:
		if taking_out:
			refuse(PartEdit, what="which", label=label)
		return edit.get("value")
	node, walked = root, ""
	for step in path[:-1]:
		inside = node.get(step) if isinstance(node, dict) else node[int(step)] if isinstance(node, list) and step.isdigit() and int(step) < len(node) else None
		if not isinstance(inside, (dict, list)):
			refuse(PartEdit, what="into", label=label, at=f"{walked}/{step}", there=walked or "/", holds=_shape_of(node))
		node, walked = inside, f"{walked}/{step}"
	last = path[-1]
	if isinstance(node, list):
		at_end = last == "-" or (last.isdigit() and int(last) == len(node))
		if not at_end and not (last.isdigit() and int(last) < len(node)):
			refuse(PartEdit, what="place", label=label, at=f"{walked}/{last}", holds=_shape_of(node))
		if taking_out:
			if at_end:
				refuse(PartEdit, what="nothing_at", label=label, at=f"{walked}/{last}", holds=_shape_of(node))
			node.pop(int(last))
		elif at_end:
			node.append(edit.get("value"))
		elif edit.get("insert"):
			node.insert(int(last), edit.get("value"))
		else:
			node[int(last)] = edit.get("value")
	elif isinstance(node, dict):
		if taking_out:
			if last not in node:
				refuse(PartEdit, what="no_key", label=label, key=last, there=walked or "/", holds=_shape_of(node))
			node.pop(last)
		else:
			node[last] = edit.get("value")
	else:
		refuse(PartEdit, what="into", label=label, at=walked or "/", there=walked or "/", holds=_shape_of(node))
	return root


def _with_parts_changed(doc, values, edits):
	"""The change's values with its partial edits applied in order."""
	if not edits:
		return values
	if not isinstance(edits, list) or not all(isinstance(e, dict) and e.get("field") for e in edits):
		refuse(Misshapen, what="edits")
	meta = frappe.get_meta(doc.doctype)
	out, held = dict(values or {}), {}
	for edit in edits:
		df = meta.get_field(str(edit["field"]))
		if df is None:
			refuse(Unknown, what="field", doctype=doc.doctype, names=[str(edit["field"])])
		label = df.label or df.fieldname
		if df.fieldname not in held:
			text = out.get(df.fieldname, doc.get(df.fieldname))
			try:
				held[df.fieldname] = json.loads(text) if isinstance(text, str) and text.strip() else None
			except ValueError:
				refuse(PartEdit, what="not_structure", label=label)
			if held[df.fieldname] is None:
				refuse(PartEdit, what="empty", label=label)
		held[df.fieldname] = _part_changed(held[df.fieldname], edit, label)
	for fieldname, structure in held.items():
		out[fieldname] = json.dumps(structure, separators=(",", ":"), ensure_ascii=False)
	return out


def _build(plan):
	"""Builds the record a plan describes with the site's own methods, unsaved."""
	if plan.get("from"):
		# As the Create menu calls it: the mapper with the first source, then each further one added.
		source = plan["from"]
		from caffyne_connect.act import _in_its_place
		from caffyne_connect.transaction import only_builds

		method = str(source.get("method") or "")
		of = _made_from(method, source.get("type") or source.get("doctype"))
		build = frappe.get_attr(_in_its_place(method))
		frappe.is_whitelisted(build)
		names = list(source.get("sources") or [])
		if not names:
			refuse(Unsaid, needs="sources", do="make")
		for name in names:
			frappe.get_doc(of, name).check_permission("read")
		doc = None
		takes = None if method in _mappers(of) else _record_takes(method, of)
		if takes and len(names) > 1:
			refuse(MadeFrom, what="one_each", of=of)
		chosen = _rows_chosen(of, names, source.get("rows"), method) if source.get("rows") and not takes else None
		was = {k: frappe.flags[k] for k in ("args", "selected_children") if k in frappe.flags}
		try:
			if chosen:
				frappe.flags.args, frappe.flags.selected_children = chosen
			with only_builds(explained=lambda made: all(_names(doc, dt, dn) for dt, dn in made)) as on_the_way:
				if takes:
					doc = build(**{arg: of if part == "doctype" else names[0] for arg, part in takes.items()})
				else:
					for name in names:
						doc = build(name, doc) if doc is not None else build(name)
		finally:
			if chosen:
				# Puts back what the request held.
				for k in ("args", "selected_children"):
					frappe.flags.pop(k, None)
				frappe.flags.update(was)
		doc = frappe.get_doc(doc) if isinstance(doc, dict) and doc.get("doctype") else doc
		if isinstance(doc, Document) and on_the_way:
			doc.flags.caffyne_made_on_the_way = list(on_the_way)
		if not isinstance(doc, Document) or not doc.is_new() or (plan.get("type") and doc.doctype != plan["type"]):
			refuse(MadeFrom, what="gave_none", of=of, doctype=plan.get("type") or "")
	else:
		_kind(plan["type"])
		doc = frappe.new_doc(plan["type"])
	_kind(doc.doctype)
	if plan.get("values"):
		held = _as_held(doc.doctype, plan["values"], made=True)
		doc.update(_rows_onto_built(doc, held) if plan.get("from") else held)
	_rows_take_its_values(doc, plan.get("values"))
	_as_its_form_loads(doc)
	_rows_its_links_bring(doc)
	_buttons_its_values_press(doc, plan.get("values"))
	if not plan.get("from"):
		_defaults_follow_what_was_given(doc, plan.get("values"))
	if hasattr(doc, "set_missing_values"):
		try:
			_missing_filled(doc)
		except AttributeError:
			pass
	_tables_its_buttons_fill(doc, plan.get("values"), (plan.get("from") or {}).get("sources") if plan.get("from") else None)
	return doc


def _missing_filled(doc):
	"""The record's own set_missing_values, as the form runs it."""
	aside = []
	for row in doc.get_all_children():
		for df in row.meta.fields:
			if df.fieldtype == "Currency" and not df.read_only and row.get(df.fieldname):
				aside.append((row, df.fieldname, row.get(df.fieldname)))
				row.set(df.fieldname, 0)
	try:
		doc.run_method("set_missing_values")
	finally:
		for row, field, value in aside:
			row.set(field, value)


def _defaults_follow_what_was_given(doc, given):
	"""A new record's link holding only the site's bare default takes the value the record's own rules give from what
	was given, as the form does."""
	if not hasattr(doc, "set_missing_values"):
		return
	given = set(_as_held(doc.doctype, given, made=True)) if isinstance(given, dict) else set()
	bare = frappe.new_doc(doc.doctype)
	links = [df.fieldname for df in doc.meta.fields if df.fieldtype == "Link" and df.fieldname not in given and bare.get(df.fieldname) and doc.get(df.fieldname) == bare.get(df.fieldname)]
	for field in links:
		trial = frappe.get_doc(doc.as_dict())
		trial.set(field, None)
		try:
			_missing_filled(trial)
		except Exception:  # noqa: BLE001 - it cannot be worked out without its default: the default stands
			continue
		if trial.get(field) and trial.get(field) != doc.get(field):
			doc.set(field, trial.get(field))


def _names(doc, doctype, name):
	doc = frappe.get_doc(doc) if isinstance(doc, dict) and doc.get("doctype") else doc
	if not isinstance(doc, Document):
		return False
	for d in [doc, *doc.get_all_children()]:
		for df in d.meta.get_link_fields():
			if df.options == doctype and d.get(df.fieldname) == name:
				return True
		for df in d.meta.get_dynamic_link_fields():
			if d.get(df.options) == doctype and d.get(df.fieldname) == name:
				return True
	return False


def _rows_chosen(of, names, rows, method):
	"""The rows of the source records the person chose, handed to the mapper as the form hands them: (args,
	selected_children)."""
	rows = [str(r) for r in (rows if isinstance(rows, list) else [rows]) if r not in (None, "")]
	held = []
	for name in names:
		doc = frappe.get_doc(of, name)
		for df in doc.meta.get_table_fields():
			held += [(df.fieldname, r) for r in doc.get(df.fieldname) or []]
	picked = []
	for given in rows:
		by_name = [h for h in held if h[1].name == given]
		by_value = [h for h in held if given in {str(v) for v in h[1].as_dict().values() if isinstance(v, str)}]
		found = by_name or by_value
		if len(found) != 1:
			refuse(MadeFrom, what="row", sources=list(names), given=given, among=[f"{r.name} ({_row_names(r)})" for _, r in held[:30]])
		if found[0] not in picked:
			picked.append(found[0])
	keys = _chosen_args(of, method)
	if keys:
		return frappe._dict({k: [r.as_dict() for _, r in picked] for k in keys}), None
	ticked = {}
	for table, r in picked:
		ticked.setdefault(table, []).append(r.name)
	return frappe._dict(), ticked


def _row_names(row):
	meta = frappe.get_meta(row.doctype)
	return ", ".join(str(row.get(f.fieldname)) for f in meta.fields if f.fieldtype in ("Link", "Dynamic Link") and f.in_list_view and row.get(f.fieldname))


def _chosen_args(doctype, method):
	"""The keys a form's open_mapped_doc args pass a dialog's chosen rows under."""
	import re

	js = _form_code(doctype)
	keys = []
	for m in re.finditer(r"\bopen_mapped_doc\(", js):
		call = js[m.end() : _closing(js, m.end())]
		if method not in call:
			continue
		at = re.search(r"\bargs\s*:\s*\{", call)
		if not at:
			continue
		body = call[at.end() : _closing(call, at.end())]
		for k in re.findall(r"(\w+)\s*:\s*[^,{}]*?\.get_selected_children\(\)", body):
			if k not in keys:
				keys.append(k)
	return keys


def _tables_its_buttons_fill(doc, given, sources=None):
	"""A table its own section's button fills takes the rows that button brings."""
	given = given if isinstance(given, dict) else {}
	sources = {str(s) for s in sources or () if isinstance(s, str) and s}
	if not given and not sources:
		return
	section, sections, buttons = 0, {}, []
	for df in doc.meta.fields:
		if df.fieldtype in ("Section Break", "Tab Break"):
			section += 1
		sections[df.fieldname] = section
		if df.fieldtype == "Button" and df.options and not df.hidden and not df.read_only:
			buttons.append(df)
	from caffyne_connect.transaction import only_builds

	for table in doc.meta.get_table_fields():
		said = isinstance(given.get(table.fieldname), (list, dict)) and bool(given.get(table.fieldname))
		if not said and (not sources or doc.get(table.fieldname)):
			continue
		for df in [b for b in buttons if sections.get(b.fieldname) == sections.get(table.fieldname)]:
			method = getattr(doc, str(df.options), None)
			fn = getattr(method, "__func__", method)
			if not callable(method) or [p for p in inspect.signature(method).parameters if p != "self"]:
				continue
			try:
				frappe.is_whitelisted(fn)
			except Exception:  # noqa: BLE001 - not a method its button may run
				continue
			if df.depends_on and not _shows(doc, df.depends_on):
				continue
			was = [dict(r.as_dict()) for r in doc.get(table.fieldname) or []]
			frappe.db.savepoint("caffyne_fill")
			try:
				if hasattr(doc, "calculate_taxes_and_totals"):
					doc.run_method("calculate_taxes_and_totals")
				with only_builds():
					doc.run_method(str(df.options))
				if not said:
					kept = [r for r in doc.get(table.fieldname) or [] if _stands_against(r, sources)]
					doc.set(table.fieldname, [])
					for r in kept:
						doc.append(table.fieldname, r)
				brought = bool(doc.get(table.fieldname))
			except Exception:  # noqa: BLE001 - its press stopped or did more than build: undone below
				brought = False
				ends.undo(save_point="caffyne_fill")
			if brought:
				doc.flags.caffyne_pressed = list(dict.fromkeys([*(doc.flags.get("caffyne_pressed") or []), table.fieldname]))
				break
			doc.set(table.fieldname, [])
			for row in was:
				doc.append(table.fieldname, {k: v for k, v in row.items() if k not in ("name", "idx", "parent", "parentfield", "parenttype")})


def _stands_against(row, sources):
	"""Whether a row brought names a record held against one of these records."""
	meta = frappe.get_meta(row.doctype)
	for f in meta.fields:
		if f.fieldtype not in ("Link", "Dynamic Link") or not row.get(f.fieldname):
			continue
		kind = f.options if f.fieldtype == "Link" else row.get(f.options)
		if not kind or not isinstance(kind, str) or kind == "DocType" or not frappe.db.exists("DocType", kind):
			continue
		name = str(row.get(f.fieldname))
		if name in sources:
			return True
		if frappe.get_meta(kind).istable or not frappe.db.exists(kind, name):
			continue
		linked = frappe.get_doc(kind, name)
		if not linked.has_permission("read"):
			continue
		held = linked.as_dict()
		values = [v for v in held.values() if isinstance(v, str)]
		values += [v for rows in held.values() if isinstance(rows, list) for r in rows if isinstance(r, dict) for v in r.values() if isinstance(v, str)]
		if sources & set(values):
			return True
	return False


def _rows_onto_built(doc, held):
	"""A table given for a record made from others, laid onto the rows its maker built, each given row onto the built
	row it names; unnamed built rows are left out."""
	rest = dict(held)
	for field, rows in held.items():
		df = doc.meta.get_field(field)
		if not df or df.fieldtype not in frappe.model.table_fields or not isinstance(rows, list) or not doc.get(field):
			continue
		row_meta = frappe.get_meta(df.options)
		links = {f.fieldname for f in row_meta.fields if f.fieldtype in ("Link", "Dynamic Link")}
		shown = {f.fieldname for f in row_meta.fields if f.fieldtype in ("Link", "Dynamic Link") and f.in_list_view}
		needed = {f.fieldname for f in row_meta.fields if f.fieldtype in ("Link", "Dynamic Link") and f.reqd}
		built = list(doc.get(field))
		free = list(built)
		laid = []
		for given in rows:
			if not isinstance(given, dict):
				laid.append(given)
				continue
			named = {k: v for k, v in given.items() if k in links and v not in (None, "")}

			def names(row, of):
				return bool(of) and all(str(row.get(k) or "") == str(v) for k, v in of.items())

			match = (
				next((r for r in free if names(r, named)), None)
				or next((r for r in free if names(r, {k: v for k, v in named.items() if k in shown})), None)
				or next((r for r in free if names(r, {k: v for k, v in named.items() if k in needed})), None)
			)
			place = frappe.utils.cint(given.get("idx"))
			if match is None and not named and 0 < place <= len(built) and built[place - 1] in free:
				match = built[place - 1]
			# A row naming no record and no place changes the next built row in order.
			if match is None and not named and not place and free:
				match = free[0]
			if match is None:
				laid.append(given)
				continue
			free.remove(match)
			match.update({k: v for k, v in given.items() if k not in ("name", "idx", "doctype", "parent", "parentfield", "parenttype")})
			laid.append(match)
		doc.set(field, [])
		for row in laid:
			doc.append(field, row)
		rest.pop(field)
	return rest


def _rows_take_its_values(doc, given):
	"""Copies a value given on the record into rows still without it, as the site's forms do."""
	if not isinstance(given, dict):
		return
	for table, field in _rows_copy_pairs():
		value = given.get(field)
		if value in (None, "") or isinstance(value, (list, dict)) or not doc.meta.get_field(field):
			continue
		tf = doc.meta.get_field(table)
		if not tf or tf.fieldtype not in frappe.model.table_fields or not frappe.get_meta(tf.options).get_field(field):
			continue
		for row in doc.get(table) or []:
			if row.get(field) in (None, ""):
				row.set(field, value)


def _rows_copy_pairs():
	"""[(table, field)] the site's form code copies from a record into its rows. Cached for a day."""
	import os
	import re

	key = f"{timed.READ}rows_copy_pairs"
	held = frappe.cache().get_value(key)
	if held is not None:
		return [tuple(p) for p in held]
	pairs = set()
	call = re.compile(r"copy_value_in_all_rows\(\s*[^,]+,[^,]+,[^,]+,\s*[\"'`](\w+)[\"'`]\s*,\s*[\"'`](\w+)[\"'`]")
	for app in frappe.get_installed_apps():
		root = frappe.get_app_path(app)
		for top, dirs, files in os.walk(root):
			dirs[:] = [d for d in dirs if d not in ("node_modules", "dist", "tests", "__pycache__")]
			for name in files:
				if not name.endswith(".js"):
					continue
				text = source.app_text(os.path.join(top, name), root) or ""
				if "copy_value_in_all_rows" in text:
					pairs |= set(call.findall(text))
	out = sorted(pairs)
	timed.keep(key, out, 86400)
	return out


def _as_its_form_loads(doc):
	"""What a new record's form adds as it loads (default taxes, terms, letter head), added here too where empty."""
	company = doc.get("company") if doc.meta.has_field("company") else None
	if not company:
		return
	field = doc.meta.get_field("taxes_and_charges")
	if field and field.options and doc.meta.has_field("taxes") and not doc.get("taxes") and not doc.get("is_pos"):
		try:
			from erpnext.controllers.accounts_controller import get_default_taxes_and_charges
		except ImportError:
			get_default_taxes_and_charges = None
		if get_default_taxes_and_charges is not None:
			got = get_default_taxes_and_charges(field.options, doc.get("taxes_and_charges") or "", company) or {}
			if got.get("taxes_and_charges"):
				doc.taxes_and_charges = got["taxes_and_charges"]
			for row in got.get("taxes") or []:
				doc.append("taxes", row)
	if doc.meta.has_field("tc_name") and not doc.get("tc_name"):
		selling = doc.meta.has_field("selling_price_list") or doc.meta.has_field("customer")
		terms = frappe.get_cached_value("Company", company, "default_selling_terms" if selling else "default_buying_terms")
		if terms:
			doc.tc_name = terms
	if doc.get("tc_name") and doc.meta.has_field("terms") and not doc.get("terms"):
		try:
			from erpnext.setup.doctype.terms_and_conditions.terms_and_conditions import get_terms_and_conditions
		except ImportError:
			get_terms_and_conditions = None
		if get_terms_and_conditions is not None:
			doc.terms = get_terms_and_conditions(doc.tc_name, doc.as_dict())
	if doc.meta.has_field("letter_head") and not doc.get("letter_head"):
		head = frappe.get_cached_value("Company", company, "default_letter_head")
		if head:
			doc.letter_head = head


def _rows_its_links_bring(doc):
	"""The rows a new record's form adds when a link is set, copied from the linked record into each empty table."""
	from frappe import model

	filled = _tables_its_links_fill(doc.doctype)
	quiet = set(model.default_fields) | set(model.child_table_fields)
	for link, tables in filled.items():
		df = doc.meta.get_field(link)
		value = doc.get(link)
		if not df or df.fieldtype != "Link" or not value or not isinstance(value, str):
			continue
		empty = [t for t in tables if doc.meta.get_field(t) and not doc.get(t)]
		if not empty or not frappe.db.exists(df.options, value):
			continue
		source = frappe.get_doc(df.options, value)
		if not source.has_permission("read"):
			continue
		for table in empty:
			kind = doc.meta.get_field(table).options
			# The linked record's table of the same kind of row: the one of the same name, else the only one.
			theirs = [t for t in source.meta.get_table_fields() if t.options == kind]
			theirs = [t for t in theirs if t.fieldname == table] or theirs
			if len(theirs) != 1:
				continue
			columns = [c for c in frappe.get_meta(kind).get_valid_columns() if c not in quiet]
			for row in source.get(theirs[0].fieldname) or []:
				doc.append(table, {c: row.get(c) for c in columns if row.get(c) is not None})


def _buttons_its_values_press(doc, given):
	"""The rows a new record's form adds when a button beside a given value is pressed, by running the record's own
	method as the person; undone if it does more than build."""
	import re

	if not isinstance(given, dict):
		return
	section, sections, buttons = 0, {}, []
	for df in doc.meta.fields:
		if df.fieldtype in ("Section Break", "Tab Break"):
			section += 1
		sections[df.fieldname] = section
		if df.fieldtype == "Button" and df.options and not df.hidden and not df.read_only:
			buttons.append(df)
	plain = [k for k, v in given.items() if k in sections and v not in (None, "", 0) and not isinstance(v, (list, dict))]
	beside = [b for b in buttons if any(sections[k] == sections[b.fieldname] for k in plain)]
	if not beside:
		return
	js = _form_handlers_code(doc.doctype)
	if js is None:
		return
	from caffyne_connect.act import _same
	from caffyne_connect.transaction import only_builds

	tables = [t.fieldname for t in doc.meta.get_table_fields()]
	for df in beside:
		if re.search(r"(?:^|[\s,{;])%s\s*[:(]" % re.escape(df.fieldname), js):
			continue
		method = getattr(doc, str(df.options), None)
		fn = getattr(method, "__func__", method)
		if not callable(method):
			continue
		try:
			frappe.is_whitelisted(fn)
		except Exception:  # noqa: BLE001 - not a method its button may run
			continue
		if [p for p in inspect.signature(method).parameters if p != "self"]:
			continue
		if df.depends_on and not _shows(doc, df.depends_on):
			continue
		was = doc.as_dict(no_default_fields=False)
		said = len(getattr(frappe.local, "message_log", None) or [])
		kept = False
		frappe.db.savepoint("caffyne_press")
		try:
			with only_builds():
				doc.run_method(str(df.options))
			kept = all(_same(str(was.get(k)), str(doc.get(k))) for k in plain) and all(len(doc.get(t) or []) >= len(was.get(t) or []) for t in tables)
		except Exception:  # noqa: BLE001 - its press stopped or did more than build: undone below
			kept = False
			ends.undo(save_point="caffyne_press")
		if kept:
			grew = [t for t in tables if len(doc.get(t) or []) > len(was.get(t) or [])]
			doc.flags.caffyne_pressed = list(dict.fromkeys([*(doc.flags.get("caffyne_pressed") or []), *grew]))
		if not kept:
			for key, value in was.items():
				if key in tables:
					doc.set(key, [dict(r) for r in value or []])
				elif doc.meta.get_field(key):
					doc.set(key, value)
			log = getattr(frappe.local, "message_log", None)
			if log is not None:
				del log[said:]


def _shows(doc, depends_on):
	"""Whether a field shown by `depends_on` shows on this record."""
	import re

	how = str(depends_on).strip()
	if how.startswith("eval:"):
		said = how[5:].replace("===", "==").replace("!==", "!=").replace("&&", " and ").replace("||", " or ")
		said = re.sub(r"!(?!=)", " not ", said)
		said = re.sub(r"\btrue\b", "True", re.sub(r"\bfalse\b", "False", re.sub(r"\b(?:null|undefined)\b", "None", said)))
		try:
			return bool(frappe.safe_eval(said.strip(), None, {"doc": frappe._dict(doc.as_dict())}))
		except Exception:  # noqa: BLE001 - a condition not read here: taken as not shown
			return False
	return bool(doc.get(how))


def _form_handlers_code(doctype):
	try:
		from frappe.desk.form.meta import get_meta as form_meta

		got = form_meta(doctype)
		return "\n".join(str(got.get(k) or "") for k in ("__js", "__custom_js"))
	except Exception:  # noqa: BLE001 - form script unavailable: no button is pressed
		return None


def _tables_its_links_fill(doctype):
	"""{link field: [table fields]} for each link whose change in the form's code adds rows. Cached for a day."""
	import re

	key = f"{timed.READ}link_rows|{doctype}"
	held = frappe.cache().get_value(key)
	if held is not None:
		return held
	try:
		from frappe.desk.form.meta import get_meta as form_meta

		got = form_meta(doctype)
		js = "\n".join(str(got.get(k) or "") for k in ("__js", "__custom_js"))
	except Exception:  # noqa: BLE001 - form script unavailable: nothing is added
		js = ""
	meta = frappe.get_meta(doctype)
	tables = {t.fieldname for t in meta.get_table_fields()}
	out = {}
	if "add_child" in js and tables:

		def body_of(name):
			at = re.search(r"(?:^|[\s,{;])%s\s*(?::\s*(?:async\s+)?function\s*)?\([^)]*\)\s*(?:=>\s*)?\{|(?:^|[\s,{;])%s\s*:\s*(?:async\s+)?\(?\s*\w*\s*\)?\s*=>\s*\{" % (re.escape(name), re.escape(name)), js)
			return js[at.end() : _closing(js, at.end())] if at else ""

		def adds_to(region):
			found = set()
			for m in re.finditer(r"\badd_child\(", region):
				args = region[m.end() : _closing(region, m.end())]
				found |= {q for q in re.findall(r"[\"'`](\w+)[\"'`]", args) if q in tables}
			return found

		for df in meta.fields:
			if df.fieldtype != "Link" or df.options in (doctype, "DocType"):
				continue
			region = body_of(df.fieldname)
			if not region:
				continue
			found = adds_to(region)
			for event in dict.fromkeys(re.findall(r"(?:trigger\(\s*[\"'`](\w+)[\"'`]|(?:events|this|me)\.(\w+)\b)", region)):
				name = event[0] or event[1]
				if name and name != df.fieldname:
					found |= adds_to(body_of(name))
			if found:
				out[df.fieldname] = sorted(found)
	timed.keep(key, out, 86400)
	return out


MADE_FROM_WAYS_SAID = 8


def _made_from(method, kind=None):
	"""The source DocType of a method its form uses to make new records (a mapper or a maker), else nothing."""
	given = kind
	if not kind:
		parts = method.split(".")
		if len(parts) >= 4 and parts[-4] == "doctype" and parts[-3] == parts[-2]:
			kind = _kind_of_module(parts[-2])
	if not kind or not frappe.db.exists("DocType", kind):
		refuse(MadeFrom, what="kind", method=method)
	if method not in _mappers(kind) and _record_takes(method, kind, shared=bool(given)) is None:
		refuse(MadeFrom, what="way", method=method, of=kind, ways=[m for m in _mappers(kind) if m != method][:MADE_FROM_WAYS_SAID], kind_given=bool(given))
	return kind


def _record_takes(method, kind, shared=True):
	"""How a maker the form calls with its record takes it: {argument: "doctype" or "name"}, else None. shared: include
	the desk's app-wide scripts."""
	import re

	key = f"{timed.READ}record_takes|{kind}|{method}|{int(bool(shared))}"
	held = frappe.cache().get_value(key)
	if held is not None:
		return held or None
	code = _form_code(kind) + ("\n" + _desk_code() if shared else "")
	took = {}
	if re.search(r"[\"'`]%s[\"'`]" % re.escape(method), code):
		from caffyne_connect.act import _in_its_place

		try:
			fn = frappe.get_attr(_in_its_place(method))
			frappe.is_whitelisted(fn)
		except Exception:  # noqa: BLE001 - not a method the person may call: no maker
			fn = None
		if fn is not None:
			handed = {}
			for arg, part in re.findall(r"(?<![\w$.])(\w+)\s*:\s*(?:[\w$]+\.)*doc\.(doctype|name)(?![\w$])", code):
				handed.setdefault(arg, set()).add(part)
			needed = [n for n, required in _takes(fn) if required]
			if needed and all(len(handed.get(n) or ()) == 1 for n in needed):
				took = {n: next(iter(handed[n])) for n in needed}
				if set(took.values()) != {"doctype", "name"}:
					took = {}
	timed.keep(key, took, 86400)
	return took or None


def _desk_code():
	"""The desk's app-wide scripts as this site serves them."""
	import os

	try:
		from frappe.utils.jinja_globals import bundled_asset
	except ImportError:
		return ""
	out = []
	for name in frappe.get_hooks("app_include_js") or []:
		try:
			path = bundled_asset(name)
		except Exception:  # noqa: BLE001 - a bundle this site has not built: nothing of it is read
			continue
		if not str(path or "").startswith("/assets/"):
			continue
		root = os.path.normpath(os.path.join(frappe.local.sites_path, "assets"))
		at = os.path.normpath(os.path.join(frappe.local.sites_path, str(path).lstrip("/").split("?")[0]))
		if at.startswith(root + os.sep) and at.endswith(".js") and os.path.isfile(at):
			with open(at, encoding="utf-8", errors="replace") as f:
				out.append(f.read())
	return "\n".join(out)


def _kind_of_module(snake):
	for name in frappe.get_all("DocType", filters={"name": ["like", snake.replace("_", " ")]}, pluck="name"):
		if frappe.scrub(name) == snake:
			return name
	return ""


def rows_as_the_form_adds_them(doc):
	"""Fills each new row's defaults where not given, as the form does when it adds a row."""
	for df in doc.meta.get_table_fields():
		rows = [r for r in doc.get(df.fieldname) or [] if getattr(r, "is_new", lambda: False)()]
		if not rows:
			continue
		child = frappe.get_meta(df.options)
		given = frappe.new_doc(df.options, parent_doc=doc, parentfield=df.fieldname, as_dict=True)
		own = {k: v for k, v in given.items() if v is not None and child.has_field(k)}
		for row in rows:
			row.update_if_missing(own)


def _save(doc, sending=None):
	"""Saves a new record as the form does and reads it back. sending: called with the name it is submitted under."""
	from frappe.desk.form.save import savedocs

	frappe.response.setdefault("docs", [])
	rows_as_the_form_adds_them(doc)
	sent = doc.as_dict()
	sent["__islocal"] = 1
	given = sent.get("name")
	sent["name"] = given or f"new-{doc.doctype.lower().replace(' ', '-')}-{frappe.generate_hash(length=10)}"
	# A DocType named by prompt takes the given name as __newname.
	if given and not sent.get("__newname") and str(frappe.get_meta(doc.doctype).autoname or "").lower() == "prompt":
		sent["__newname"] = given
	if sending is not None:
		sending(sent["name"])
	savedocs(json.dumps(sent, default=str), "Save")
	return frappe.get_doc(doc.doctype, frappe.response["docs"][-1]["name"])


ATTACHMENT_MOST = 15 * 1024 * 1024


def levels_of(doctype, name):
	"""The levels the person may read each kind of one record at, its tables' kinds too, once they may read and print it:
	{kind: levels} (what a routine's reader may be given of its print, held_by)."""
	doc = frappe.get_doc(doctype, name)
	doc.check_permission("read")
	if not readable_records(doctype, [name]):
		refuse(NotAllowed, right="read", doctype=doctype, name=name)
	kinds = {doctype, *(df.options for df in frappe.get_meta(doctype).get_table_fields())}
	return {k: set(frappe.get_meta(k).get_permlevel_access("read", user=frappe.session.user) or []) | {0} for k in kinds}


def _held_to(doc, levels):
	"""A record with every field above the levels given taken off, its tables' rows too."""
	for d in [doc, *doc.get_all_children()]:
		allowed = levels.get(d.doctype, {0})
		for df in frappe.get_meta(d.doctype).fields:
			if df.fieldname and int(df.permlevel or 0) not in allowed and df.fieldtype not in frappe.model.table_fields:
				d.set(df.fieldname, None)


def attachment(doctype, name, kind="pdf", print_format="", levels=None, letterhead=""):
	"""The attachments a routine's email takes from one record: its PDF or its files, as the person (the kernel's
	`attachment`). levels: a reader's ({kind: levels}, held_by): their PDF holds only what both may read. letterhead:
	the letter head its PDF is printed with, as the Print view's choice."""
	import base64

	doc = frappe.get_doc(doctype, name)
	doc.check_permission("read")
	if not readable_records(doctype, [name]):
		refuse(NotAllowed, right="read", doctype=doctype, name=name)
	if kind == "pdf":
		why = _unprintable(doc)
		if why:
			return {"files": [], "refused": why}
		fmt = print_format or frappe.get_meta(doctype).default_print_format or "Standard"
		if levels is not None:
			doc.apply_fieldlevel_read_permissions()
			_held_to(doc, levels)
		data = printed(doc, fmt, letterhead)
		return {"files": [{"file_name": f"{name}.pdf", "type": "application/pdf", "content": base64.b64encode(data).decode()}], "printed": print_seen(doc, fmt, letterhead or None)}
	if kind == "files":
		out = []
		for f in frappe.get_all("File", filters={"attached_to_doctype": doctype, "attached_to_name": name, "is_folder": 0}, fields=["name"], order_by="creation asc", limit=20):
			file = frappe.get_doc("File", f.name)
			data = file.get_content()
			if isinstance(data, str):
				data = data.encode()
			if len(data or b"") > ATTACHMENT_MOST:
				refuse(Misshapen, what="too_large", file=file.file_name, doctype=doctype, name=name, most_mb=ATTACHMENT_MOST // 1024 // 1024)
			import mimetypes

			out.append({"file_name": file.file_name, "type": mimetypes.guess_type(file.file_name or "")[0] or "application/octet-stream", "content": base64.b64encode(data or b"").decode()})
		return {"files": out}
	refuse(Unknown, what="attachment_kind", name=kind, among=["pdf", "files"])


def file(file, most=0):
	"""A file on the site, if the person may open it, by the site's own rule: {file_name, type, content} (the kernel's
	`file`). Read-only."""
	import base64
	import mimetypes
	import os
	from urllib.parse import urlparse

	given = str(file or "").strip()
	path = urlparse(given).path if given.lower().startswith(("http://", "https://")) else given
	if "/" in path.strip("/") and not path.startswith(("/files/", "/private/files/")):
		return _page_files(path)
	found = _file_found(given)
	size = found.file_size or 0
	try:
		size = os.path.getsize(found.get_full_path()) or size
	except Exception:  # noqa: BLE001 - fall back to the recorded size
		pass
	if most and int(size) > int(most):
		return {"file_name": found.file_name, "too_large": int(size)}
	data = found.get_content()
	if isinstance(data, str):
		data = data.encode()
	return {"file_name": found.file_name, "type": mimetypes.guess_type(found.file_name or "")[0] or "application/octet-stream", "content": base64.b64encode(data or b"").decode()}


def _file_found(given):
	"""The site's File the person may open by this name or address, by the site's own rule; refused as the site refuses
	it."""
	from urllib.parse import unquote, urlparse

	from frappe.core.doctype.file.file import has_permission as may_open

	path = urlparse(given).path if given.lower().startswith(("http://", "https://")) else given
	if path.startswith(("/files/", "/private/files/")):
		names = frappe.get_all("File", filters={"file_url": ["in", list({path, unquote(path)})], "is_folder": 0}, pluck="name", order_by="creation asc")
	else:
		names = frappe.get_all("File", filters={"name": given, "is_folder": 0}, pluck="name")
	shut = None
	for name in names:
		doc = frappe.get_doc("File", name)
		if may_open(doc, "read"):
			if grants.opens(doc):
				return doc
			shut = doc
	if shut is not None:
		grants.outside(f"read File {shut.name}")
	frappe.throw(frappe._("You don't have permission to access this file"), frappe.PermissionError)


def file_opened(file):
	"""Notes in the site's Access Log that the person read this file through Caffyne, as the site notes a download (the
	kernel's `file_opened`, after a read of it)."""
	import os

	from frappe.core.doctype.access_log.access_log import make_access_log

	found = _file_found(str(file or "").strip())
	make_access_log(doctype="File", document=found.name, file_type=os.path.splitext(found.file_name or "")[-1][1:])
	return {"logged": found.name}


def _page_files(path):
	"""A site page's address given for a file: the page, and the files on its record the person may read."""
	from urllib.parse import unquote

	parts = [unquote(p) for p in path.strip("/").split("/")]
	out = {"page": True, "record": None, "files": []}
	if len(parts) < 3:
		return out
	slug, name = parts[1].lower(), "/".join(parts[2:])
	kinds = [k for k in frappe.get_all("DocType", filters={"name": ["like", slug.replace("-", "_")]}, pluck="name") if k.lower().replace(" ", "-") == slug]
	if len(kinds) != 1 or not frappe.db.exists(kinds[0], name):
		return out
	doc = frappe.get_doc(kinds[0], name)
	if not doc.has_permission("read"):
		return out
	out["record"] = {"doctype": doc.doctype, "name": doc.name}
	out["files"] = frappe.get_all("File", filters={"attached_to_doctype": doc.doctype, "attached_to_name": doc.name, "is_folder": 0}, fields=["file_name", "file_url"], order_by="creation asc", limit=50)
	return out


def printed(doc, fmt, letterhead=None):
	"""A record's PDF as its Print view makes it, as the person, with fields above their levels removed. letterhead: one
	the person chose, as the Print view's own choice of it; else the record's, else the site's default. Modifies the
	given document."""
	doc.apply_fieldlevel_read_permissions()
	data = frappe.get_print(doc.doctype, doc.name, print_format=fmt, doc=doc, as_pdf=True, letterhead=_letter_head(letterhead))
	if len(data) > ATTACHMENT_MOST:
		refuse(Misshapen, what="too_large", file=f"{doc.name}.pdf", doctype=doc.doctype, name=doc.name, most_mb=ATTACHMENT_MOST // 1024 // 1024)
	return data


def _letter_head(chosen):
	"""A letter head chosen by name, as the site has it enabled; None when none is chosen."""
	if not chosen:
		return None
	if not frappe.db.exists("Letter Head", {"name": chosen, "disabled": 0}):
		refuse(Unknown, what="letter_head", name=str(chosen), among=frappe.get_all("Letter Head", filters={"disabled": 0}, pluck="name", limit=20))
	return chosen


def print_seen(doc, fmt, letter_head=None):
	"""What a record's print carries: its letter head and pictures, with any that would not load."""
	import re
	from urllib.parse import unquote, urlparse

	letter_head = letter_head or doc.get("letter_head") or frappe.db.get_value("Letter Head", {"is_default": 1, "disabled": 0}, "name")
	html = frappe.get_print(doc.doctype, doc.name, print_format=fmt, doc=doc, letterhead=letter_head or None)
	own = urlparse(frappe.utils.get_url()).netloc
	pictures = re.findall(r"""<img\b[^>]*?\bsrc\s*=\s*["']([^"']+)""", html or "", re.I)
	missing, elsewhere = [], []
	for src in pictures:
		if src.startswith("data:"):
			continue
		at = urlparse(src)
		if at.netloc and at.netloc != own:
			elsewhere.append(src)
			continue
		there = _kept_here(unquote(at.path if at.path.startswith("/") else f"/{at.path}"))
		if there is False:
			missing.append(src)
		elif there is None:
			elsewhere.append(src)
	return {"letter_head": letter_head or None, "pictures": len(pictures), **({"not_loaded": missing[:5]} if missing else {}), **({"not_checked": elsewhere[:5]} if elsewhere else {})}


def _kept_here(path):
	"""Whether a picture's path is a file the site holds: True, False, or None for a page."""
	import os

	if path.startswith("/private/files/"):
		return os.path.isfile(frappe.get_site_path(path.lstrip("/")))
	if path.startswith("/assets/"):
		return os.path.isfile(os.path.join(frappe.local.sites_path, path.lstrip("/")))
	if path.startswith("/files/") or os.path.splitext(path)[1]:
		return os.path.isfile(frappe.get_site_path("public", path.lstrip("/")))
	return None


def _unprintable(doc):
	"""Why the site would not print this record for the person; "" when it would."""
	frappe.local.message_log = []
	try:
		try:
			from frappe.www.printview import validate_print
		except ImportError:
			validate_print = None
		if validate_print is not None:
			validate_print(doc)
		else:
			frappe.has_permission(doc.doctype, "print", doc=doc, throw=True)
			settings = frappe.get_single("Print Settings")
			if doc.meta.is_submittable and doc.docstatus == 0 and not frappe.utils.cint(settings.allow_print_for_draft):
				frappe.throw(frappe._("Not allowed to print draft documents"), frappe.PermissionError)
			if doc.meta.is_submittable and doc.docstatus == 2 and not frappe.utils.cint(settings.allow_print_for_cancelled):
				frappe.throw(frappe._("Not allowed to print cancelled documents"), frappe.PermissionError)
	except (frappe.PermissionError, frappe.ValidationError) as err:
		frappe.local.message_log = []
		return frappe.utils.strip_html(str(err)) or frappe._("Not permitted")
	return ""


# ---- actions a record's form offers, and running one ----

_RECORD_ARGS = ("name", "docname", "dn", "source_name")


def _snake(doctype):
	return frappe.scrub(doctype)


def _takes(fn):
	import inspect

	try:
		return [(p.name, p.default is inspect.Parameter.empty) for p in inspect.signature(inspect.unwrap(fn)).parameters.values() if p.name not in ("self", "cls", "args", "kwargs")]
	except (TypeError, ValueError):
		return []


def _record_arg(doctype, params, own_module):
	names = [n for n, _ in params]
	snake = _snake(doctype)
	for n in (f"{snake}_name", snake):
		if n in names:
			return n
	if "dt" in names and "dn" in names:
		return "dn"
	if "doctype" in names and ("docname" in names or "name" in names):
		return "docname" if "docname" in names else "name"
	for n in names:
		if _kind_arg(f"{n}_name", names):
			return f"{n}_name"
	if own_module:
		for n in _RECORD_ARGS:
			if n in names:
				return n
	return ""


def _kind_arg(record, names):
	"""The argument a function takes the record's kind by, beside the record; "" where none."""
	if record in ("docname", "name") and "doctype" in names:
		return "doctype"
	if record == "dn" and "dt" in names:
		return "dt"
	kind = record[: -len("_name")] if record.endswith("_name") else ""
	return kind if kind in names and (kind.endswith("doctype") or kind.endswith("dt")) else ""


def _code_files():
	import os

	for app in frappe.get_installed_apps():
		root = frappe.get_app_path(app)
		for here, dirs, files in os.walk(root):
			dirs[:] = [d for d in dirs if d not in ("tests", "patches", "node_modules", "public", "__pycache__", "www", "templates")]
			for f in files:
				if f.endswith(".py") and not f.startswith("test_"):
					yield app, os.path.join(here, f)


def _module_of(app, path):
	import os

	rel = os.path.relpath(path, os.path.dirname(frappe.get_app_path(app)))
	return rel[:-3].replace(os.sep, ".")


def _offered_functions(doctype):
	"""The whitelisted functions that take this DocType's record. Cached for a day."""
	import re

	from caffyne_connect.source import app_text

	key = f"{timed.READ}offers|{doctype}"
	held = frappe.cache().get_value(key)
	if held is not None:
		return held
	snake = _snake(doctype)
	paths = set()
	try:
		from frappe.desk.form.meta import get_meta as form_meta

		js = str(form_meta(doctype).get("__js") or "")
		paths |= set(re.findall(r"['\"]((?:%s)\.[A-Za-z0-9_.]+)['\"]" % "|".join(frappe.get_installed_apps()), js))
	except Exception:  # noqa: BLE001 - form script unavailable: rely on the server code scan
		pass
	paths |= {p for p in _buttons(doctype) if "." in p}
	own = f".doctype.{snake}.{snake}"
	whitelisted = re.compile(r"@frappe\.whitelist\([^)]*\)\s*\n(?:\s*@[^\n]*\n)*\s*def\s+(\w+)\s*\(([^)]*)\)")
	takes_it = re.compile(r"\b%s(?:_name)?\b" % re.escape(snake))
	for app, path in _code_files():
		text = app_text(path, strict=True)
		if not text or "frappe.whitelist" not in text:
			continue
		module = _module_of(app, path)
		mine = module.endswith(own)
		if not mine and snake not in text:
			continue
		named = f'"{doctype}"' in text or f"'{doctype}'" in text
		for m in whitelisted.finditer(text):
			params = m.group(2)
			if mine or takes_it.search(params) or (named and re.search(r"\bdt\b", params) and re.search(r"\bdn\b", params)):
				paths.add(f"{module}.{m.group(1)}")
	out = sorted(p for p in paths if p.count(".") >= 2)
	timed.keep(key, out, 86400)
	return out


def _form_code(doctype):
	try:
		from frappe.desk.form.meta import get_meta as form_meta

		return str(form_meta(doctype).get("__js") or "")
	except Exception:  # noqa: BLE001 - form script unavailable: no custom buttons
		return ""


def _closing(js, at):
	depth, i, q = 1, at, None
	while i < len(js) and depth:
		c = js[i]
		if q:
			if c == "\\":
				i += 2
				continue
			if c == q:
				q = None
		elif js.startswith("//", i):
			i = js.find("\n", i)
			i = len(js) if i < 0 else i
			continue
		elif js.startswith("/*", i):
			i = js.find("*/", i)
			i = len(js) if i < 0 else i + 2
			continue
		elif c in "\"'`":
			q = c
		elif c in "([{":
			depth += 1
		elif c in ")]}":
			depth -= 1
		i += 1
	return i - 1


FORM_CALLS_FOLLOWED = 3


def _shared_function(dotted):
	"""The body of a function an app's shared browser code defines under this dotted name; "" where none."""
	import os
	import re

	key = f"{timed.READ}shared_js|{dotted}"
	held = frappe.cache().get_value(key)
	if held is not None:
		return held
	head = re.compile(r"(?:^|[\s;])%s\s*=\s*(?:async\s+)?(?:function\s*\w*\s*\([^)]*\)|\(?[^()=]*\)?\s*=>)\s*\{" % re.escape(dotted))
	body = ""
	for app in frappe.get_installed_apps():
		try:
			root = frappe.get_app_path(app, "public", "js")
		except Exception:  # noqa: BLE001 - an app with no shared browser code
			continue
		for here, dirs, files in os.walk(root):
			dirs[:] = [d for d in dirs if d not in ("node_modules", "dist", "lib")]
			for f in files:
				if not f.endswith(".js"):
					continue
				text = source.app_text(os.path.join(here, f), root)
				if not text or dotted not in text:
					continue
				m = head.search(text)
				if m:
					body = text[m.end() : _closing(text, m.end())]
					break
			if body:
				break
		if body:
			break
	timed.keep(key, body, 86400)
	return body


def _buttons(doctype):
	"""The custom buttons the record's form shows, by label, and the method each calls: {method: "Group › Label"}."""
	import re

	key = f"{timed.READ}buttons|{doctype}"
	held = frappe.cache().get_value(key)
	if held is not None:
		return held
	js = _form_code(doctype)
	apps = "|".join(re.escape(a) for a in frappe.get_installed_apps())
	label_re = re.compile(r"^\s*__\(\s*([\"'`])(.+?)\1\s*\)")
	group_re = re.compile(r",\s*__\(\s*([\"'`])(.+?)\1\s*\)\s*$", re.S)
	paths = re.compile(r"[\"'`]((?:%s)(?:\.\w+){2,})[\"'`]" % apps) if apps else None
	own = re.compile(r"(?:frm\.call|\.call)\(\s*\{?\s*(?:method:\s*)?[\"'`](\w+)[\"'`]|\bmethod:\s*[\"'`](\w+)[\"'`]")
	calls = re.compile(r"(?:this|me|cscript|events)\.(\w+)\b")
	shared = re.compile(r"(?<![\w.])((?:[A-Za-z_]\w*\.)+[A-Za-z_]\w*)\s*\(")

	def body_of(fn):
		d = re.search(r"(?:^|[\s,{;])%s\s*(?::\s*function\s*)?\([^)]*\)\s*(?:=>\s*)?\{" % re.escape(fn), js)
		return js[d.end() : _closing(js, d.end())] if d else ""

	def found(region, depth=0, seen=None):
		seen = set() if seen is None else seen
		out = []
		if paths is not None:
			out += paths.findall(region)
		out += [a or b for a, b in own.findall(region)]
		if not out and depth < FORM_CALLS_FOLLOWED:
			for fn in dict.fromkeys(calls.findall(region)):
				if fn not in seen:
					seen.add(fn)
					out += found(body_of(fn), depth + 1, seen)
			for fn in dict.fromkeys(shared.findall(region)):
				if fn not in seen and fn.split(".", 1)[0] not in ("this", "me", "cscript", "events", "frm", "frappe", "window", "console"):
					seen.add(fn)
					out += found(_shared_function(fn), depth + 1, seen)
		return out

	got = {}
	# Every way a form puts a button on its page: label first, then what it runs.
	for m in re.finditer(r"\b(?:add_custom_button|add_inner_button|set_primary_action|set_secondary_action|add_menu_item|add_action_item)\(", js):
		args = js[m.end() : _closing(js, m.end())]
		lab = label_re.match(args)
		if not lab or len(args) > 6000:
			continue
		rest = args[lab.end() :]
		g = group_re.search(rest)
		handler = rest[: g.start()] if g else rest
		label = f"{g.group(2)} › {lab.group(2)}" if g else lab.group(2)
		for meth in found(handler):
			got.setdefault(meth, label)
	timed.keep(key, got, 86400)
	return got


def _mappers(doctype):
	"""The mapper methods this DocType's form passes to open_mapped_doc."""
	import re

	key = f"{timed.READ}mappers|{doctype}"
	held = frappe.cache().get_value(key)
	if held is not None:
		return held
	js = _form_code(doctype)
	apps = "|".join(re.escape(a) for a in frappe.get_installed_apps())
	paths = re.compile(r"[\"'`]((?:%s)(?:\.\w+){2,})[\"'`]" % apps)
	got = []
	for m in re.finditer(r"\bopen_mapped_doc\(", js):
		for path in paths.findall(js[m.end() : _closing(js, m.end())]):
			if path not in got:
				got.append(path)
	timed.keep(key, got, 86400)
	return got


def _workflow_actions(doctype):
	"""The workflow actions the person's roles may take on this DocType: {action: highest docstatus}."""
	from frappe.model.workflow import get_workflow_name

	flow = get_workflow_name(doctype)
	if not flow:
		return {}
	roles = set(frappe.get_roles())
	wf = frappe.get_doc("Workflow", flow)
	states = {str(s.state): int(s.doc_status or 0) for s in wf.states}
	worst = {}
	for t in wf.transitions:
		if t.allowed in roles:
			worst[t.action] = max(worst.get(t.action, 0), states.get(str(t.next_state), 0))
	return worst


def _offered(doctype):
	"""Only the actions the record's form shows this person: its buttons and workflow actions."""
	buttons = _buttons(doctype)
	out = []
	for o in _callable(doctype):
		label = buttons.get(o["method"]) or buttons.get(o["method"].rsplit(".", 1)[-1] if o.get("own") else o["method"])
		if label:
			out.append({**o, "label": label})
	for a, docstatus in _workflow_actions(doctype).items():
		out.append({"method": f"workflow:{a}", "label": a, "takes": [], "needs": [], "record": "", "workflow": True, "docstatus": docstatus})
	return out


def _callable(doctype):
	"""Every candidate the person could call with a record of this DocType."""
	from frappe.model.base_document import get_controller
	from frappe.model.document import Document

	from caffyne_connect.act import _function

	snake = _snake(doctype)
	out = []
	cls = get_controller(doctype)
	for klass in cls.__mro__:
		if issubclass(Document, klass):
			continue
		for n, fn in vars(klass).items():
			fn = getattr(fn, "__func__", fn)
			if n.startswith("_") or not callable(fn) or fn not in frappe.whitelisted or any(o["method"] == n for o in out):
				continue
			out.append({"method": n, "label": n.replace("_", " ").capitalize(), "takes": [p for p, _ in _takes(fn)], "needs": [p for p, req in _takes(fn) if req], "record": "", "own": True})
	from caffyne_connect.act import _declared_read

	for path in _offered_functions(doctype):
		try:
			fn = _function(path)
		except Exception:  # noqa: BLE001 - not callable by the person
			continue
		if _declared_read(fn):
			continue
		params = _takes(fn)
		arg = _record_arg(doctype, params, f".doctype.{snake}.{snake}." in f".{path}")
		if not arg:
			continue
		name = path.rsplit(".", 1)[-1]
		out.append({"method": path, "label": name.replace("_", " ").capitalize(), "takes": [p for p, _ in params if p != arg], "needs": [p for p, req in params if req and p not in (arg, "dt", "doctype", _kind_arg(arg, [n for n, _ in params]))], "record": arg})
	return out


@opened
def run(do="", user="", routine="", title="", scope=None, watched=None, deliver=None, dropped_seen=0, beat=""):
	"""A published routine's standing on the site: its grant, its grants revoked, and what the site tells Caffyne as it
	changes."""
	from caffyne_connect import push

	if do == "grant":
		return grant(user, routine, title, scope)
	if do == "ungrant":
		return ungrant(routine)
	if do == "watch":
		return push.watch(watched, deliver, dropped_seen, beat)
	refuse(Unsaid, needs="do", one_of=["grant", "ungrant", "watch"])
