"""While Caffyne acts, a save writes only the document's own child rows; a row named after another document's row is
written as a new row."""

import frappe


def _own_rows_only(doc, fieldname, df):
	df = df or doc.meta.get_field(fieldname)
	if df is None or getattr(df, "is_virtual", 0) or not df.options or frappe.get_meta(df.options).is_virtual:
		return
	given = [row for row in doc.get(df.fieldname) or [] if row.name and not row.is_new()]
	if not given:
		return
	tbl = frappe.qb.DocType(df.options)
	own = {
		str(r[0])
		for r in frappe.qb.from_(tbl)
		.select(tbl.name)
		.where(tbl.name.isin([str(row.name) for row in given]))
		.where(tbl.parent == str(doc.name))
		.where(tbl.parenttype == doc.doctype)
		.where(tbl.parentfield == df.fieldname)
		.run()
	}
	for row in given:
		if str(row.name) not in own:
			row.name = None
			row.__dict__["__islocal"] = 1


def install():
	"""Once per process, from before_request."""
	from frappe.model.document import Document

	from caffyne_connect.flow import acting

	if getattr(Document.update_child_table, "_caffyne_rows", False):
		return
	original = Document.update_child_table

	def update_child_table(self, fieldname, df=None):
		if acting() and (frappe.local.flags.caffyne_saving or 0) == 1:
			_own_rows_only(self, fieldname, df)
		return original(self, fieldname, df)

	update_child_table._caffyne_rows = True
	Document.update_child_table = update_child_table
