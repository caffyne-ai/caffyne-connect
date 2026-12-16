// Caffyne's small C on each line of a record's Activity done through Caffyne, and beside "Created by" and
// "Last edited by" when that was, for everyone who opens the record.
(function () {
	"use strict";
	if (window.__caffyneThrough) return;
	window.__caffyneThrough = true;

	const ASSETS = "/assets/caffyne_connect/images/";
	const KEY = "caffyne_through";
	const MARK = "caffyne-through";
	const WIDTH = 10;
	const HEIGHT = 12;

	const words = () => (window.__ ? __("Done through Caffyne") : "Done through Caffyne");

	function style() {
		if (document.getElementById(MARK + "-style")) return;
		const art = (theme) => "url('" + ASSETS + "caffyne-mark-" + theme + ".svg') center / contain no-repeat";
		const c = "content: ''; display: block; width: " + WIDTH + "px; height: " + HEIGHT + "px; border-radius: 0; background: " + art("light") + ";";
		const s = document.createElement("style");
		s.id = MARK + "-style";
		s.textContent =
			".timeline-dot." + MARK + "::before, .timeline-badge." + MARK + "::before { " + c + " }" +
			".timeline-badge." + MARK + " > svg { display: none; }" +
			"span." + MARK + " { display: inline-block; width: " + WIDTH + "px; height: " + HEIGHT + "px; margin: 0 2px 0 4px; vertical-align: -1px; background: " + art("light") + "; }" +
			"[data-theme='dark'] .timeline-dot." + MARK + "::before, [data-theme='dark'] .timeline-badge." + MARK + "::before, [data-theme='dark'] span." + MARK + " { background: " + art("dark") + "; }";
		document.head.appendChild(s);
	}

	// What the form was given about its record: the times and the lines done through Caffyne.
	function given(frm) {
		const got = frm && frm.doc && frm.doc.__onload && frm.doc.__onload[KEY];
		if (!got || !Array.isArray(got.at)) return null;
		if (!got._at) {
			got._at = new Set(got.at.map(String));
			got._rows = new Set((got.rows || []).map(String));
		}
		return got;
	}

	function said(el) {
		el.addClass(MARK).attr({ title: words(), "aria-label": words() });
		if (jQuery.fn.tooltip) el.tooltip({ delay: { show: 400, hide: 100 }, trigger: "hover" });
	}

	// One line of Activity: its dot, or its icon, becomes the C.
	function line(frm, el) {
		const got = given(frm);
		if (!got || !el || !el.length) return;
		const at = String(el.attr("data-timestamp") || "");
		const kind = el.attr("data-doctype");
		const name = el.attr("data-name");
		if (at && got.now && at > String(got.now) && at > (frm.__caffyneSeen || "")) {
			frm.__caffyneSeen = at;
			later(frm);
		}
		if (!(at && got._at.has(at)) && !(kind && name && got._rows.has(kind + "\n" + name))) return;
		const dot = el.children(".timeline-dot, .timeline-badge").first();
		if (dot.length && !dot.hasClass(MARK)) said(dot);
	}

	function lines(frm) {
		const wrap = frm && frm.timeline && frm.timeline.timeline_items_wrapper;
		if (wrap) wrap.children(".timeline-item").each((i, el) => line(frm, $(el)));
	}

	// "Created by" and "Last edited by": the C after the person's name.
	function beside(li, on) {
		if (!li || !li.length) return;
		li.find("span." + MARK).remove();
		if (!on) return;
		const c = $("<span>");
		said(c);
		const who = li.find("a").first();
		if (who.length) return who.after(c);
		const node = li[0];
		for (const n of Array.from(node.childNodes)) {
			if (n.nodeName === "BR") return c.insertBefore(n);
			const cut = n.nodeType === 3 ? n.nodeValue.indexOf(" · ") : -1;
			if (cut >= 0) return c.insertBefore(n.splitText(cut));
		}
		li.append(c);
	}

	function sidebar(frm) {
		const got = given(frm);
		const side = frm && frm.sidebar && frm.sidebar.sidebar;
		if (!got || !side) return;
		beside(side.find(".created-by"), got._at.has(String(frm.doc.creation)));
		beside(side.find(".modified-by"), got._at.has(String(frm.doc.modified)));
	}

	// A line newer than what the form was given (a comment or mail that reached the open form): asked again once.
	function later(frm) {
		if (frm.__caffyneAsking || frm.doc.__islocal) return;
		frm.__caffyneAsking = true;
		const doctype = frm.doctype;
		const name = frm.doc.name;
		setTimeout(() => {
			frappe.xcall("caffyne_connect.through.of", { doctype: doctype, name: name }).then((got) => {
				frm.__caffyneAsking = false;
				if (!got || !Array.isArray(got.at) || frm.doctype !== doctype || frm.doc.name !== name) return;
				frm.doc.__onload = Object.assign(frm.doc.__onload || {}, { [KEY]: got });
				lines(frm);
				sidebar(frm);
			}, () => (frm.__caffyneAsking = false));
		}, 300);
	}

	// Frappe's own drawing of a line and of the sidebar, followed by the C where it belongs.
	function follow(frm) {
		const timeline = frm && frm.timeline;
		let proto = timeline && Object.getPrototypeOf(timeline);
		while (proto && !Object.prototype.hasOwnProperty.call(proto, "get_timeline_item")) proto = Object.getPrototypeOf(proto);
		if (proto && !proto.get_timeline_item.__caffyne) {
			const real = proto.get_timeline_item;
			proto.get_timeline_item = function () {
				const el = real.apply(this, arguments);
				try {
					if (this.frm) line(this.frm, el);
				} catch (e) {
					// The line stays as Frappe drew it.
				}
				return el;
			};
			proto.get_timeline_item.__caffyne = true;
		}
		const Sidebar = frappe.ui.form && frappe.ui.form.Sidebar;
		if (Sidebar && !Sidebar.prototype.refresh.__caffyne) {
			const real = Sidebar.prototype.refresh;
			Sidebar.prototype.refresh = function () {
				const out = real.apply(this, arguments);
				try {
					sidebar(this.frm);
				} catch (e) {
					// The sidebar stays as Frappe drew it.
				}
				return out;
			};
			Sidebar.prototype.refresh.__caffyne = true;
		}
	}

	function refreshed(e, frm) {
		if (!frm || !frm.doc || frm.doc.__islocal) return;
		style();
		follow(frm);
		lines(frm);
		sidebar(frm);
	}

	if (window.jQuery) jQuery(document).on("form-refresh", refreshed);
})();
