"""A list read as the person: the list view's own query, with the checks it lacks. Child table rows are read through
the parent records the person may read; fields, groupings and orders are written with fields and plain functions
only; no field above the person's level is named anywhere; and each figure, given in its one structured form ({"SUM":
"qty", "as": "n"}), is written as this Frappe version takes it."""

import json
import re

import frappe

from caffyne_connect.refusing import Misshapen, NotAllowed, Unknown, Unsaid, refuse
from frappe.model import table_fields

MOST_HOLDERS = 20_000
NOTHING = "\x00nothing"
TABLES = table_fields

# What a field, group-by or order-by expression may contain besides fields.
SQL_FUNCTIONS = frozenset((
	"count", "sum", "avg", "min", "max",
	"date", "year", "month", "quarter", "week", "weekday", "day", "dayofmonth", "dayofweek", "dayofyear", "hour", "minute", "monthname", "dayname",
	"date_format", "datediff", "timestampdiff", "timediff", "last_day", "yearweek",
	"round", "abs", "ceil", "ceiling", "floor", "truncate", "greatest", "least", "mod",
	"ifnull", "coalesce", "nullif", "if", "concat", "concat_ws", "lower", "upper", "trim", "length", "char_length", "left", "right", "substring", "substr", "replace",
))
SQL_WORDS = frozenset((
	"as", "distinct", "asc", "desc", "and", "or", "not", "in", "is", "null", "like", "between", "case", "when", "then", "else", "end", "div",
	"second", "minute", "hour", "day", "week", "month", "quarter", "year",
))
_PIECE = re.compile(r"\s*(?:(`[^`]*`)|('[^'\\]*'|\"[^\"\\]*\")|(\d+(?:\.\d+)?)|([A-Za-z_]\w*)|([(),.*+\-/%=<>!]))")
_OPERATORS = {"+": "ADD", "-": "SUB", "*": "MUL", "/": "DIV"}


def listed(c, most):
	"""The kernel's `list`: {keys, values, cut?}, and `across` (the parent kinds read) for rows read through several."""
	doctype = c.get("doctype")
	if not isinstance(doctype, str) or not doctype:
		refuse(Unsaid, needs="doctype", do="list")
	meta = frappe.get_meta(doctype)
	fields = _as_this_version(c.get("fields") or ["name"], doctype)
	asked = {
		"fields": [fields] if isinstance(fields, (str, dict)) else list(fields),
		"filters": _conditions(c.get("filters"), "filters"),
		"or_filters": _conditions(c.get("or_filters"), "or_filters"),
		"group_by": c.get("group_by") or None,
		"order_by": c.get("order_by") or None,
		"distinct": 1 if c.get("distinct") else None,
	}
	start = max(0, int(c.get("start") or 0))
	limit = max(1, min(int(c.get("limit") or 500), most))
	parent_doctype, parent = c.get("parent_doctype") or None, c.get("parent") or None
	holder = None
	if meta.istable:
		holders = _holders_to_read(doctype, asked, parent_doctype, parent)
		if len(holders) > 1:
			return _across(doctype, asked, holders, parent, start, limit)
		holder = _within(doctype, asked, holders[0], parent)
	elif parent is not None or parent_doctype is not None:
		refuse(Misshapen, what="parent_of_plain", doctype=doctype)
	_written_plainly(doctype, asked)
	_taken_as_written(asked)
	_none_above(doctype, holder, asked)
	return _query(doctype, asked, start, limit)


def named(c, most):
	"""The kernel's `named`: a kind's records whose name or title holds the person's words, read as `list` reads them.
	Those holding any word (`any`) are read up to `limit`; where they run to it, those holding every word as said
	(`every`) are read too and come first, so a record named by all the words is never left past the rest. {keys,
	values}, each record once."""
	given = {k: c.get(k) for k in ("doctype", "fields", "order_by")}
	limit = max(1, min(int(c.get("limit") or 12), most))
	got = listed({**given, "or_filters": c.get("any"), "limit": limit}, most)
	if len(got.get("values") or []) < limit or not c.get("every"):
		return got
	first = listed({**given, "or_filters": c.get("every"), "limit": limit}, most)
	values = list(first.get("values") or [])
	values += [v for v in got.get("values") or [] if v not in values]
	return {**got, "values": values}


# A name or title field a record is called by.
TITLE_TYPES = ("Data", "Link", "Dynamic Link", "Read Only", "Small Text", "Select", "Autocomplete")
# The most of their words read, and of each kind's records holding them.
WHOLE_WORDS = 12
WHOLE_ROWS = 40


def _words(text):
	return re.findall(r"[^\W_]+", str(text or "").lower())


def named_whole(c, most):
	"""The kernel's `named_whole`: records their words name whole by a name or title of two or more words, among the kinds
	the site's global search lists that the person may read. A title counts for a kind the site does not submit; a name
	inside a longer one found is part of it. [{doctype, name, title?}]"""
	from frappe.desk.doctype.global_search_settings.global_search_settings import get_doctypes_for_global_search

	words = _words(c.get("text"))
	asked = [w for w in dict.fromkeys(words) if len(w) > 2][:WHOLE_WORDS]
	if len(asked) < 2:
		return []
	theirs, every = f" {' '.join(words)} ", "%".join(words) + "%"
	readable = set(frappe.get_user().get_can_read())
	hits = {}
	for kind in get_doctypes_for_global_search():
		meta = frappe.get_meta(kind) if kind in readable else None
		if meta is None or meta.istable or meta.issingle or meta.is_virtual:
			continue
		field = meta.get_field(meta.title_field) if meta.title_field else None
		title = meta.title_field if field and field.fieldtype in TITLE_TYPES else None
		cols = ["name", *([title] if title else [])]
		got = named({"doctype": kind, "fields": cols, "order_by": f"`tab{kind}`.`name` asc", "limit": min(WHOLE_ROWS, most),
					 "any": [[kind, col, "like", f"%{w}%"] for col in cols for w in asked], "every": [[kind, col, "like", f"%{every}"] for col in cols]}, most)
		for row in got.get("values") or []:
			name, held = row[0], row[1] if len(row) > 1 else None
			for said in (" ".join(_words(name)), "" if meta.is_submittable else " ".join(_words(held))):
				if len(said.split()) >= 2 and f" {said} " in theirs:
					hits[(kind, name)] = (said, held)
					break
	return [{"doctype": k, "name": n, **({"title": t} if t and t != n else {})} for (k, n), (said, t) in hits.items()
			if not any(said != o and f" {said} " in f" {o} " for o, _ in hits.values())]


def _query(doctype, asked, start, limit):
	from caffyne_connect import ask

	step = {k: v for k, v in _own_columns(doctype, asked).items() if v is not None}
	return ask.listed({**step, "doctype": doctype, "start": start, "limit": limit})


def _own_columns(doctype, asked):
	"""Expands "*" to the DocType's own fields and name (plus parent and parenttype for child rows)."""
	fields = asked["fields"]
	listed = [fields] if isinstance(fields, str) else list(fields) if isinstance(fields, (list, tuple)) else []
	star = [f for f in listed if isinstance(f, str) and f.strip().replace(f"`tab{doctype}`.", "") in ("*", "`*`")]
	if not star:
		return asked
	from frappe import model

	meta = frappe.get_meta(doctype)
	kept = set(model.default_fields) | set(model.child_table_fields) | set(getattr(model, "optional_fields", ()))
	sits_in = ("parent", "parenttype") if meta.istable else ()
	own = ["name", *sits_in, *(col for col in meta.get_valid_columns() if col not in kept)]
	return {**asked, "fields": [g for f in listed for g in (own if f in star else [f])]}


def _conditions(filters, called):
	"""Filters in Frappe's structured forms only; raw SQL text is never accepted."""
	if isinstance(filters, str):
		try:
			filters = json.loads(filters)
		except ValueError:
			filters = [filters]
	if filters is None:
		return None
	if not isinstance(filters, (list, tuple, dict)) or (not isinstance(filters, dict) and any(not isinstance(f, (list, tuple, dict)) for f in filters)):
		refuse(Misshapen, what="condition_text", called=called)
	for condition in each(filters):
		# A filter's subject must be a field name, never further SQL.
		on = list(condition) if isinstance(condition, dict) else [condition[0] if len(condition) < 4 else condition[1]] if condition else []
		for field in on:
			if not isinstance(field, str) or not re.fullmatch(r"(`[^`]+`|\w+)(\.(`[^`]+`|\w+))*", field.strip()):
				refuse(Unknown, what="condition_field", called=called, name=field)
	return filters if isinstance(filters, dict) else list(filters)


def each(filters):
	if isinstance(filters, dict):
		return [[key, value[0], value[1]] if isinstance(value, (list, tuple)) and len(value) > 1 else [key, "=", value] for key, value in filters.items()]
	return list(filters or [])


# ---- child table rows ----


def _holders_to_read(doctype, asked, parent_doctype, parent):
	"""The parent DocTypes through which a child table's rows are read: the one named, else each the person may read."""
	holders = holders_of([doctype]).get(doctype, [])
	named = parent_doctype
	if not named:
		said = _sits_in(asked["filters"]) or (parent if isinstance(parent, str) else None)
		named = said if said in holders else None
	if named:
		if named not in holders:
			refuse(Misshapen, what="holder", doctype=doctype, holders=list(holders), named=named)
		if not frappe.has_permission(named, "read"):
			refuse(NotAllowed, right="read", doctype=named)
		return [named]
	if not holders:
		refuse(Unknown, what="no_holder", doctype=doctype)
	theirs = [h for h in holders if frappe.has_permission(h, "read")]
	if not theirs:
		refuse(NotAllowed, right="read_holders", doctype=doctype)
	return theirs


def _within(doctype, asked, holder, parent):
	"""Child table rows read as the person: only in the named parent DocType and parent records they may read."""
	if not frappe.has_permission(holder, "read"):
		refuse(NotAllowed, right="read", doctype=holder)
	within = [["parenttype", "=", holder]]
	if isinstance(parent, str) and parent != holder:
		within.append(["parent", "=", parent])
	theirs = _may_read_only(holder)
	if theirs is not None:
		within.append(["parent", "in", theirs or [NOTHING]])
	asked["filters"] = [*each(asked["filters"]), *within]
	asked["parent_doctype"] = holder
	return holder


def holders_of(tables):
	"""{child table: its parent DocTypes}."""
	tables = [t for t in tables if isinstance(t, str)]
	if not tables:
		return {}
	held = {}
	for source, holder in (("DocField", "parent"), ("Custom Field", "dt")):
		for row in frappe.get_all(source, filters={"fieldtype": ["in", list(TABLES)], "options": ["in", tables]}, fields=[holder, "options"], distinct=True):
			held.setdefault(row.options, set()).add(row[holder])
	return {table: sorted(kinds) for table, kinds in held.items()}


def _may_read_only(kind):
	"""None when the person may read every record of a DocType, else the names they may read."""
	from frappe.model.db_query import DatabaseQuery

	if frappe.get_meta(kind).issingle or not DatabaseQuery(kind).build_match_conditions(as_condition=True):
		return None
	names = frappe.get_list(kind, pluck="name", limit_page_length=MOST_HOLDERS + 1)
	if len(names) > MOST_HOLDERS:
		refuse(Misshapen, what="too_many_holders", doctype=kind, most=MOST_HOLDERS)
	return names


def _sits_in(filters):
	found = None
	if isinstance(filters, dict):
		found = filters.get("parenttype")
	elif isinstance(filters, (list, tuple)):
		for f in filters:
			if isinstance(f, (list, tuple)) and "parenttype" in f[:2]:
				at = list(f).index("parenttype")
				found = f[at + 1 :] if len(f) > at + 2 else f[at + 1] if len(f) > at + 1 else None
	if isinstance(found, (list, tuple)):
		found = found[-1] if len(found) == 2 and found[0] in ("=", "==") else found[0] if len(found) == 1 else None
	return found if isinstance(found, str) else None


def _across(doctype, asked, holders, parent, start, limit):
	"""Rows of a child table used by several parent DocTypes, read through each the person may read: each kind's answer
	apart (`each`, [{parenttype, keys, values, cut?}]), for Caffyne to put together."""
	_written_plainly(doctype, asked)
	_taken_as_written(asked)
	each = []
	for holder in holders:
		one = dict(asked)
		_within(doctype, one, holder, parent)
		_none_above(doctype, holder, one)
		each.append({"parenttype": holder, **_query(doctype, one, 0, start + limit)})
	return {"across": holders, "each": each}


# ---- what may be written in fields, groupings and orders ----


def _frappes_own():
	from caffyne_connect.act import _marks

	return _marks()


def _written_plainly(doctype, asked):
	"""Field, group-by and order-by expressions may hold only fields, allowed functions and keywords, numbers, strings
	and arithmetic."""
	fields = asked["fields"] if isinstance(asked["fields"], (list, tuple)) else [asked["fields"]]
	written = [f for f in fields if isinstance(f, str)]
	named = {a.lower() for f in written for a in re.findall(r"\bas\s+`?(\w+)`?", f, re.I)} | {str(f["as"]).lower() for f in fields if isinstance(f, dict) and f.get("as")}
	own = {col.lower() for col in frappe.get_meta(doctype).get_valid_columns()} | _frappes_own() | named
	for f in fields:
		for function in _called_in(f) if isinstance(f, dict) else []:
			if function.lower() not in SQL_FUNCTIONS and function.upper() not in _OPERATORS.values():
				value = f.get(function)
				refuse(Misshapen, what="field_function", function=function, value=value if isinstance(value, str) else None, name=f.get("as"))
	for called, text in [*(("fields", f) for f in written), *((name, asked.get(name)) for name in ("group_by", "order_by") if isinstance(asked.get(name), str))]:
		pieces, at = [], 0
		while at < len(text.rstrip()):
			found = _PIECE.match(text, at)
			if not found:
				refuse(Misshapen, what="fields_text", called=called, at=text[at:at + 20].strip())
			pieces.append(found)
			at = found.end()
		for i, found in enumerate(pieces):
			word = (found.group(1) or "").strip("`") or found.group(4)
			if not word:
				continue
			before = pieces[i - 1].group(5) if i else None
			after = pieces[i + 1].group(5) if i + 1 < len(pieces) else None
			given_as = i and (pieces[i - 1].group(4) or "").lower() == "as"
			if before == "." or after == "." or given_as:
				continue
			if after == "(" and found.group(4):
				if word.lower() not in SQL_FUNCTIONS:
					refuse(Misshapen, what="sql_function", function=word, called=called)
				continue
			if word.lower() not in own and not (found.group(4) and word.lower() in SQL_WORDS):
				refuse(Unknown, what="list_field", name=word, doctype=doctype, called=called)


def levels(kind):
	roles = set(frappe.get_roles())
	return {int(p.permlevel or 0) for p in frappe.get_meta(kind).permissions if p.role in roles and p.read}


def above(kind, holder=None):
	"""The DocType's fields at permission levels the person lacks."""
	fields = frappe.get_meta(kind).fields
	if not any(df.permlevel for df in fields):
		return set()
	held = levels(holder or kind)
	return {df.fieldname for df in fields if not at_level(df, held)}


def at_level(df, levels):
	"""Whether a field is at a level the person may read."""
	level = df.get("permlevel")
	return not level or int(level) in levels


def _none_above(doctype, holder, asked):
	"""Refuses a list read that names a field above the person's permission level anywhere."""
	held = above(doctype, holder)
	if not held:
		return
	fields = asked["fields"] if isinstance(asked["fields"], (list, tuple)) else [asked["fields"]]
	named = [f if isinstance(f, str) else json.dumps(f, default=str) for f in fields if f is not None]
	if any(f.strip().strip("`") == "*" or f.strip().endswith(".*") for f in named if isinstance(f, str)):
		refuse(NotAllowed, right="all_fields", doctype=doctype)
	for conditions in (asked["filters"], asked["or_filters"]):
		for condition in each(conditions):
			named += [str(k) for k in condition] if isinstance(condition, dict) else [str(part) for part in condition[:-1]]
	named += [str(x) for x in (asked.get("group_by"), asked.get("order_by")) if x]
	found = sorted(set(re.findall(r"(?<![A-Za-z0-9_])(" + "|".join(re.escape(a) for a in sorted(held)) + r")(?![A-Za-z0-9_])", "\n".join(named))))
	if found:
		refuse(NotAllowed, right="fields", doctype=doctype, fields=list(found))


# ---- figures as this version takes them ----


def _dicts_taken():
	"""The functions this version's list accepts in dict form; None where it accepts none."""
	from caffyne_connect.release import frappe_major

	if frappe_major() < 16:
		return None
	from frappe.database import query

	functions = getattr(query, "FUNCTION_MAPPING", None) or dict.fromkeys(("COUNT", "SUM", "AVG", "MIN", "MAX"))
	return {k for k in functions if k.lower() in SQL_FUNCTIONS} | set(getattr(query, "OPERATOR_MAPPING", {}))


def _called_in(figure):
	if isinstance(figure, dict):
		for k, v in figure.items():
			if str(k).lower() != "as":
				yield str(k)
				yield from _called_in(v)
	elif isinstance(figure, (list, tuple)):
		for v in figure:
			yield from _called_in(v)


def _as_text(figure):
	"""Converts the dict form to the text form, or None."""
	if isinstance(figure, bool):
		return None
	if isinstance(figure, (int, float, str)):
		return str(figure)
	if not isinstance(figure, dict):
		return None
	keys = [k for k in figure if str(k).lower() != "as"]
	if len(keys) != 1:
		return None
	key, args = str(keys[0]), figure[keys[0]]
	args = [] if args is None else list(args) if isinstance(args, (list, tuple)) else [args]
	said = [_as_text(a) for a in args]
	if any(a is None for a in said):
		return None
	sign = next((s for s, name in _OPERATORS.items() if name == key.upper()), None)
	if sign and len(said) == 2:
		text = f"({said[0]} {sign} {said[1]})"
	elif key.lower() in SQL_FUNCTIONS:
		text = f"{key.lower()}({', '.join(said)})"
	else:
		return None
	alias = next((figure[k] for k in figure if str(k).lower() == "as"), None)
	return text + (f" as {alias}" if alias else "")


# A count of every row, as a version whose list takes figures as text counts it: the list view refuses "*" as a field
# to anyone but Administrator, and counts each row by its name instead.
_EVERY_ROW = re.compile(r"\bcount\(\s*\*\s*\)", re.I)


def _as_this_version(fields, doctype=""):
	"""Each figure in the structured form written as this Frappe version takes it: as it is where its list takes that
	form, as text where it does not (with a count of every row counted by name)."""
	if not isinstance(fields, (list, tuple)):
		return fields
	taken = _dicts_taken()
	out = []
	for f in fields:
		if taken is None and isinstance(f, dict):
			f = _as_text(f) or f
		if taken is None and isinstance(f, str) and doctype:
			f = _EVERY_ROW.sub(f"count(`tab{doctype}`.`name`)", f)
		out.append(f)
	return out


def _taken_as_written(asked):
	"""Refuses what _as_this_version could not convert, with the working form."""
	taken = _dicts_taken()
	fields = asked["fields"] if isinstance(asked["fields"], (list, tuple)) else [asked["fields"]]
	for f in fields:
		if isinstance(f, dict) and (taken is None or len([k for k in f if str(k).lower() != "as"]) != 1):
			refuse(Misshapen, what="version_figures", version=frappe.__version__, given=f)
	if taken is None:
		return
	works = {"functions": sorted(k for k in taken if k not in _OPERATORS.values()), "arithmetic": "MUL" in taken}
	for called, text in [*(("fields", f) for f in fields), *((name, asked.get(name)) for name in ("group_by", "order_by"))]:
		if isinstance(text, str) and re.search(r"\b[A-Za-z_]\w*\s*\(", text):
			refuse(Misshapen, what="version_expression", version=frappe.__version__, given=text.strip(), called=called, **works)
		if isinstance(text, dict) and (left := [k for k in _called_in(text) if k not in taken]):
			refuse(Misshapen, what="version_expression", version=frappe.__version__, given=left[0], called=called, **works)
