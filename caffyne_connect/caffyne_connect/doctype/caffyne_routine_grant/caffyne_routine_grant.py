"""What a routine published in Caffyne may do on this site, and as whom. Revocable here by a System Manager."""

import frappe
from frappe.model.document import Document


class CaffyneRoutineGrant(Document):
	pass


@frappe.whitelist(methods=["POST"])
def revoke(name):
	"""Revoke a routine's grant: its runs do nothing more on this site until its person publishes it again."""
	frappe.only_for("System Manager")
	if not frappe.db.exists("Caffyne Routine Grant", name):
		frappe.throw("No such grant.", frappe.DoesNotExistError)
	frappe.db.set_value("Caffyne Routine Grant", name, {"revoked": 1, "revoked_by": frappe.session.user, "revoked_on": frappe.utils.now()}, update_modified=True)
	return {"revoked": True}
