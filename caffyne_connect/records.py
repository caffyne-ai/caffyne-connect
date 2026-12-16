"""What a kind's records say of where they came from: whether any was received, and the kinds of user who made them.
Never the records."""

import frappe


def came_from(kind):
	"""Of a DocType (or a report's) the person may read: whether any of its records was received from outside
	(`received`), and the kinds of user its records were made by (`made_by`: "Guest" or a user type); {} where none."""
	if not frappe.db.exists("DocType", kind):
		kind = frappe.db.get_value("Report", kind, "ref_doctype") or ""
		if not kind or not frappe.db.exists("DocType", kind):
			return {}
	meta = frappe.get_meta(kind)
	if meta.issingle or getattr(meta, "is_virtual", 0) or not frappe.db.table_exists(kind):
		return {}
	if not frappe.has_permission(kind, "read"):
		return {}
	marked = meta.get_field("sent_or_received")
	received = bool(marked and "Received" in str(marked.options or "").split("\n") and frappe.get_list(kind, filters={"sent_or_received": "Received"}, pluck="name", limit_page_length=1))
	owners = frappe.get_list(kind, fields=["owner"], group_by="owner", order_by="owner asc", limit_page_length=500, pluck="owner")
	made_by = sorted({"Guest" if o == "Guest" else str(frappe.get_cached_value("User", o, "user_type") or "System User") for o in owners if o})
	return {"received": received, "made_by": made_by}
