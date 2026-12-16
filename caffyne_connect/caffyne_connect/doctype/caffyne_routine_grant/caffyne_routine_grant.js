// A routine's grant, revocable here by a System Manager.
frappe.ui.form.on("Caffyne Routine Grant", {
	refresh(frm) {
		if (frm.doc.revoked || !frappe.user.has_role("System Manager")) return;
		frm.add_custom_button(__("Revoke"), () =>
			frappe.confirm(__("Revoke this routine's grant? Its runs do nothing on this site until it is published again."), () =>
				frappe
					.xcall("caffyne_connect.caffyne_connect.doctype.caffyne_routine_grant.caffyne_routine_grant.revoke", { name: frm.doc.name })
					.then(() => frm.reload_doc())
			)
		);
	},
});
