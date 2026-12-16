"""What was done through Caffyne, kept so that everyone who opens a record sees it on its Activity and sidebar.

Each write made while Caffyne acts keeps a row: the document written, the time it left on it, and each record it is
about (its Dynamic Links: a Version's record, a Comment's, a Communication's). A form is given its rows as it loads."""

import frappe

TABLE = "__caffyne_through"
ONLOAD = "caffyne_through"


def ensure():
	"""Creates the table: on install and on migrate."""
	frappe.db.commit()
	pg = frappe.db.db_type == "postgres"
	frappe.db.sql(
		f"""create table if not exists `{TABLE}` (
			ref_doctype varchar(140) not null,
			ref_name varchar(140) not null,
			doctype varchar(140) not null,
			name varchar(140) not null,
			`at` {"timestamp(6)" if pg else "datetime(6)"} not null,
			primary key (ref_doctype, ref_name, doctype, name, `at`)
		)"""
	)
	frappe.db.get_tables(cached=False)


_HAVE = []


def _ready():
	"""Whether the table is made; never makes it inside a write, where it would commit what the write began."""
	if not _HAVE and (TABLE in frappe.db.get_tables() or TABLE in frappe.db.get_tables(cached=False)):
		_HAVE.append(True)
	return bool(_HAVE)


def through():
	"""Whether this request or job is Caffyne's work."""
	from caffyne_connect.flow import acting

	return acting() or bool(frappe.local.flags.get("caffyne_through"))


# Frappe's record history names its record in a plain field rather than a Dynamic Link.
NAMED_PLAINLY = {"Version": ("ref_doctype", "docname")}


def _about(doc):
	"""The records this document is about, by its Dynamic Links, and itself."""
	found = [(doc.doctype, str(doc.name))]
	pairs = [(df.options, df.fieldname) for df in doc.meta.get_dynamic_link_fields() or []]
	if doc.doctype in NAMED_PLAINLY:
		pairs.append(NAMED_PLAINLY[doc.doctype])
	for kind_field, name_field in pairs:
		kind, name = doc.get(kind_field), doc.get(name_field)
		if kind and name and isinstance(kind, str):
			found.append((kind, str(name)))
	return list(dict.fromkeys(found))


def kept(doc, method=None):
	"""Document event: keeps a write made while Caffyne acts."""
	if not through() or doc.meta.istable or not doc.name or not _ready():
		return
	rows = []
	for kind, name in _about(doc):
		mine = (kind, name) == (doc.doctype, str(doc.name))
		at = doc.modified if mine else doc.creation
		if at:
			rows.append((kind, name, doc.doctype, str(doc.name), str(at)))
	if not rows:
		return
	maria = frappe.db.db_type == "mariadb"
	values = ", ".join(["(%s, %s, %s, %s, %s)"] * len(rows))
	frappe.db.sql(
		f"insert {'ignore ' if maria else ''}into `{TABLE}` (ref_doctype, ref_name, doctype, name, `at`) values {values}"
		+ ("" if maria else " on conflict do nothing"),
		tuple(v for r in rows for v in r),
	)


def renamed(doc, method=None, old=None, new=None, merge=False):
	"""Document event: a renamed record keeps what was done through Caffyne."""
	if not old or not new or not _ready():
		return
	skip = {"mariadb": "ignore ", "sqlite": "or ignore "}.get(frappe.db.db_type, "")
	frappe.db.sql(f"update {skip}`{TABLE}` set ref_name = %s where ref_doctype = %s and ref_name = %s", (str(new), doc.doctype, str(old)))


def marks(doctype, name):
	"""For one record: the times of its lines done through Caffyne, and the Comments and Communications among them."""
	if not _ready():
		return None
	rows = frappe.db.sql(f"select doctype, name, `at` from `{TABLE}` where ref_doctype = %s and ref_name = %s", (doctype, str(name)))
	return {
		"at": sorted({str(r[2]) for r in rows}),
		"rows": sorted({f"{r[0]}\n{r[1]}" for r in rows if r[0] != doctype or r[1] != str(name)}),
		"now": str(frappe.utils.now_datetime()),
	}


def onload(doc, method=None):
	"""Document event: a form is given what was done on its record through Caffyne."""
	if doc.meta.istable or doc.is_new():
		return
	try:
		got = marks(doc.doctype, doc.name)
	except Exception:  # noqa: BLE001 - the form loads without it
		return
	if got:
		doc.set_onload(ONLOAD, got)


@frappe.whitelist()
def of(doctype, name):
	"""What was done on a record through Caffyne, for someone who may read it: asked again as new lines reach its form."""
	if not frappe.has_permission(doctype, "read", doc=name):
		raise frappe.PermissionError
	return marks(doctype, name) or {}
