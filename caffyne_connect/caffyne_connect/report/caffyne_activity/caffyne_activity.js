// Caffyne Activity. A filter's choices are the list field's own options.
frappe.query_reports["Caffyne Activity"] = {
	filters: [
		{ fieldname: "from_date", label: __("From"), fieldtype: "Date", default: frappe.datetime.add_days(frappe.datetime.get_today(), -7) },
		{ fieldname: "to_date", label: __("To"), fieldtype: "Date", default: frappe.datetime.get_today() },
		{ fieldname: "outcome", label: __("Outcome"), fieldtype: "Select", options: [""] },
		{ fieldname: "on_behalf", label: __("On behalf of"), fieldtype: "Select", options: [""] },
		{ fieldname: "acted_as", label: __("Acted as"), fieldtype: "Link", options: "User" },
	],
	onload(report) {
		frappe.model.with_doctype("Caffyne Call", () => {
			["outcome", "on_behalf"].forEach((name) => {
				const field = frappe.meta.get_docfield("Caffyne Call", name);
				const filter = report.get_filter(name);
				if (!field || !filter) return;
				filter.df.options = ["", ...String(field.options || "").split("\n").filter(Boolean)];
				filter.refresh();
			});
		});
	},
};
