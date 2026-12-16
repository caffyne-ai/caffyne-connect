"""Adding to a business's lists with Frappe's Data Import, as the person: a sheet kept and read, a template to fill,
the rows imported, and how an import stands (the kernel's keep_sheet, sheet, template, import and imported); and the
site-wide facts choosing its lists needs (most_kept, modules)."""

import base64
import csv
import io
import json
import re

import frappe

from caffyne_connect.refusing import Gone, Misshapen, NotAllowed, Unknown, refuse

# An import of up to this many rows runs within the call; a longer one is queued.
WITHIN = 200
SHEET_BYTES = 8 * 1024 * 1024
FIRST_ROWS = 5
MOST_ROWS = 20000
# The most refused rows an import's answer gives, and of each one's text.
REFUSED_MOST, TEXT_MOST = 100, 1000


def _list_of(doctype, *rights):
	"""A kind of records the person may hold these rights on; refused otherwise."""
	if not doctype or not frappe.db.exists("DocType", doctype):
		refuse(Gone, what="list", name=doctype)
	meta = frappe.get_meta(doctype)
	if meta.issingle or meta.istable:
		refuse(Unknown, what="records_of_its_own", doctype=doctype)
	if not all(frappe.has_permission(doctype, r) for r in rights):
		refuse(NotAllowed, right="add", doctype=doctype)
	return meta


def template(doctype, fields=None, type="Excel"):
	"""A sheet to fill for this list with these fields, by Frappe's own exporter: {name, type, content: base64}."""
	from frappe.core.doctype.data_import.exporter import Exporter

	meta = _list_of(doctype, "create")
	fields = [f for f in fields or [] if meta.has_field(f)]
	rows = Exporter(meta.name, export_fields={meta.name: fields}, export_data=False, file_type="CSV").get_csv_array_for_export()
	# A new record has no id to give.
	rows = [[head for head in rows[0] if head != "ID"]] if rows else [[]]
	name = frappe.scrub(meta.name).replace("_", "-")
	if type == "CSV":
		out = io.StringIO()
		csv.writer(out).writerows(rows)
		return {"name": f"{name}.csv", "type": "text/csv", "content": base64.b64encode(out.getvalue().encode()).decode()}
	from frappe.utils.xlsxutils import make_xlsx

	return {"name": f"{name}.xlsx", "type": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
		"content": base64.b64encode(make_xlsx(rows, meta.name[:30]).getvalue()).decode()}  # fmt: skip


def _keep_file(name, content):
	name = re.sub(r"[^\w.\- ]", "", str(name or "sheet.csv"))[-120:] or "sheet.csv"
	if name.rsplit(".", 1)[-1].lower() not in ("csv", "xlsx", "xls"):
		refuse(Misshapen, what="sheet_type")
	data = base64.b64decode(content) if isinstance(content, str) else bytes(content or b"")
	if not data or len(data) > SHEET_BYTES:
		refuse(Misshapen, what="sheet_size", most=SHEET_BYTES)
	doc = frappe.get_doc({"doctype": "File", "file_name": name, "is_private": 1, "content": data})
	doc.insert()
	return doc.file_url


def _typed_file(meta, cols, rows):
	labels = {df.fieldname: df.label for df in meta.fields}
	out = io.StringIO()
	writer = csv.writer(out)
	writer.writerow([labels.get(c, c) for c in cols])
	for row in rows:
		writer.writerow(["" if v is None else str(v) for v in (list(row) + [""] * len(cols))[: len(cols)]])
	return _keep_file(frappe.scrub(meta.name) + ".csv", out.getvalue().encode())


def _options(columns_map):
	return {"column_to_field_map": {str(i): (f or "Don't Import") for i, f in (columns_map or {}).items()}}


def _read(meta, file):
	from frappe.core.doctype.data_import.importer import ImportFile

	return ImportFile(meta.name, file, None, "Insert New Records")


def _mine(file):
	file = str(file or "")
	if not frappe.db.exists("File", {"file_url": file, "owner": frappe.session.user, "is_private": 1}):
		refuse(Gone, what="sheet", name=file)
	return file


def _heads(meta, read):
	"""Each column of a sheet: its place, its heading, and the field the site's importer reads it as, where it does."""
	heads = []
	for col in read.header.columns:
		head = {"at": col.index, "head": str(col.header_title or "")}
		if col.df and not col.skip_import and col.df.parent == meta.name and col.df.fieldname != "name":
			head["field"] = col.df.fieldname
		heads.append(head)
	return heads


def keep_sheet(doctype, name=None, content=None):
	"""Keeps an uploaded sheet as the person's own private file and reads its top: {file, heads, rows, count}."""
	meta = _list_of(doctype, "create")
	file = _keep_file(name, content)
	read = _read(meta, file)
	rows = [[("" if v is None else str(v))[:80] for v in row.as_list()] for row in read.data[:FIRST_ROWS]]
	return {"file": file, "heads": _heads(meta, read), "rows": rows, "count": len(read.data)}


def sheet(doctype, file):
	"""A sheet the person kept, whole: {heads, rows, count}, at most MOST_ROWS rows."""
	meta = _list_of(doctype, "create")
	read = _read(meta, _mine(file))
	rows = [["" if v is None else v for v in row.as_list()] for row in read.data[:MOST_ROWS]]
	return {"heads": _heads(meta, read), "rows": frappe.parse_json(frappe.as_json(rows)), "count": len(read.data)}


def _log(run):
	"""An import's log by row: the names made, and each row refused with the site's own message and error."""
	rows = frappe.get_all("Data Import Log", filters={"data_import": run}, fields=["row_indexes", "success", "docname", "messages", "exception"], order_by="log_index", limit=5000)
	names, refused = [], []
	for r in rows:
		if r.success:
			names.append(r.docname)
			continue
		try:
			said = json.loads(r.messages or "[]")
		except Exception:
			said = []
		message = str((said[0] or {}).get("message") or "") if said and isinstance(said[0], dict) else ""
		error = str(r.exception or "").strip().splitlines()[-1] if r.exception else ""
		try:
			at = (json.loads(r.row_indexes or "[]") or [0])[0]
		except Exception:
			at = 0
		refused.append({"row": at, **({"message": message[:TEXT_MOST]} if message else {}), **({"error": error[:TEXT_MOST]} if error else {})})
	return names, refused


def imported(run):
	"""How an import stands, as the site keeps it: {run, kind, status, total, added, names, refused, refused_count,
	warning?}; each row by its place in the sheet the import read (its heading is row 1)."""
	doc = frappe.get_doc("Data Import", str(run or ""))
	if doc.owner != frappe.session.user:
		refuse(NotAllowed, right="import", doctype="Data Import", name=doc.name)
	names, refused = _log(doc.name)
	warning = ""
	if doc.get("template_warnings"):
		try:
			warning = str((json.loads(doc.template_warnings) or [{}])[0].get("message") or "")[:TEXT_MOST]
		except Exception:
			warning = ""
	return {"run": doc.name, "kind": doc.reference_doctype, "status": doc.status, "total": int(doc.get("payload_count") or 0), "added": len(names),
		"names": names[-FIRST_ROWS:], "refused": refused[:REFUSED_MOST], "refused_count": len(refused), **({"warning": warning} if warning else {})}  # fmt: skip


def add(doctype, cols=None, rows=None):
	"""Adds these rows (values of these fields, in order) with Frappe's own Data Import, as the person: the import's
	state, at once for up to WITHIN rows, queued for more."""
	meta = _list_of(doctype, "read", "create", "import")
	cols = [c for c in cols or [] if meta.has_field(c)]
	rows = [list(r) for r in rows or [] if isinstance(r, list)]
	if not cols or not rows:
		return {"kind": meta.name, "status": "Success", "total": 0, "added": 0, "names": [], "refused": [], "refused_count": 0}
	doc = frappe.get_doc({"doctype": "Data Import", "reference_doctype": meta.name, "import_type": "Insert New Records", "mute_emails": 1,
		"import_file": _typed_file(meta, cols, rows), "template_options": json.dumps(_options(dict(enumerate(cols))))})  # fmt: skip
	doc.insert()
	frappe.db.commit()  # nosemgrep: frappe-manual-commit
	if len(rows) > WITHIN:
		doc.start_import()
		return {"run": doc.name, "kind": meta.name, "status": "Pending", "total": len(rows), "added": 0, "names": [], "refused": [], "refused_count": 0}
	from frappe.core.doctype.data_import.data_import import start_import

	start_import(doc.name)
	return imported(doc.name)


def most_kept():
	"""The lists of records the person may read that this site holds most of, largest first, each with the app it
	belongs to and whether it was made on the site: [{kind, app, custom}] (a whole-site scan)."""
	rows = frappe.db.sql(
		"select table_name from information_schema.tables where table_schema = database() and table_name like 'tab%%' order by table_rows desc limit 200"
	)
	out = []
	for (table,) in rows:
		kind = str(table)[3:]
		if not frappe.db.exists("DocType", kind):
			continue
		meta = frappe.get_meta(kind)
		if meta.issingle or meta.istable or getattr(meta, "is_virtual", 0) or not frappe.has_permission(kind, "read"):
			continue
		out.append({"kind": kind, "app": frappe.local.module_app.get(frappe.scrub(meta.module)) or "", "custom": bool(meta.custom)})
	return out


def modules():
	"""Which app each module of the site belongs to: {module, as scrubbed: app}."""
	return dict(frappe.local.module_app or {})
