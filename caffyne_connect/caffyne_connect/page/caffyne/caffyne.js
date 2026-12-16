// The Caffyne page: a System Manager connects the site here, by signing in to Caffyne or with a connection code, and
// sets how Caffyne may work on the site.

frappe.pages["caffyne"].on_page_load = function (wrapper) {
	frappe.ui.make_app_page({ parent: wrapper, title: "Caffyne", single_column: true });
	$(wrapper).find(".page-head").addClass("hide");
	const root = $('<div class="cf-page"></div>').appendTo($(wrapper).find(".layout-main-section"));
	wrapper.caffyne = new CaffynePage(root[0], CaffynePage.returned());
};

const UPDATE_COMMAND = "bench update --apps caffyne_connect";

frappe.pages["caffyne"].on_page_show = function (wrapper) {
	if (wrapper.caffyne) wrapper.caffyne.load();
};

class CaffynePage {
	constructor(root, returned) {
		this.root = root;
		this.state = null;
		this.editing = false;
		this.error = "";
		this.busy = "";
		// Read again when the site says the connection changed (settings.CHANGED), one read at a time.
		this.reading = null;
		this.again = false;
		frappe.realtime.on("caffyne_connection", () => this.load());
		this.returned = returned;
		this.coding = false;
	}

	static returned() {
		const hash = window.location.hash || "";
		let found = null;
		if (hash === "#caffyne-connect") found = { start: true };
		else if (hash.indexOf("caffyne_code=") !== -1) {
			const said = new URLSearchParams(hash.slice(1));
			found = { code: said.get("caffyne_code") || "", state: said.get("caffyne_state") || "" };
		}
		if (found) history.replaceState(history.state, "", window.location.pathname + window.location.search);
		return found;
	}

	static openedHere() {
		try {
			return !!window.opener && window.opener !== window && window.opener.location.origin === window.location.origin;
		} catch (e) {
			return false;
		}
	}

	call(method, args) {
		return new Promise((resolve, reject) => {
			frappe.call({
				method: "caffyne_connect." + (method.indexOf(".") === -1 ? "settings." + method : method),
				args: args || {},
				silent: true,
				callback: (r) => resolve(r.message),
				error: (r) => reject(new Error(CaffynePage.said(r))),
			});
		});
	}

	static ago(seconds) {
		const mins = Math.round(Number(seconds) / 60);
		if (!isFinite(mins)) return "";
		if (mins < 2) return "just now";
		if (mins < 60) return `${mins} minutes ago`;
		const hours = Math.round(mins / 60);
		if (hours < 24) return hours === 1 ? "an hour ago" : `${hours} hours ago`;
		const days = Math.round(hours / 24);
		return days === 1 ? "yesterday" : `${days} days ago`;
	}

	static said(r) {
		try {
			const messages = JSON.parse((r && r._server_messages) || "[]");
			const first = messages.length ? JSON.parse(messages[0]) : null;
			const text = first && (first.message || first);
			if (text) return $("<div>").html(String(text)).text();
		} catch (e) {
			/* fall through to the generic message */
		}
		return "That didn't work. Try again.";
	}

	// Every read goes through here: one at a time, and a change heard meanwhile reads again after it.
	load() {
		if (this.reading) return void (this.again = true);
		this.reading = this.read().finally(() => {
			this.reading = null;
			if (this.again) (this.again = false), this.load();
		});
	}

	async read() {
		try {
			this.state = await this.call("status");
			if (this.state && this.state.connected) [this.tools, this.access, this.raven] = await Promise.all([this.call("tools.listed"), this.call("access.setting"), this.call("raven.state")]);
		} catch (e) {
			this.error = e.message;
		}
		const returned = this.returned;
		this.returned = null;
		if (returned && returned.code) return this.finish(returned);
		if (returned && returned.start && this.state && this.state.may_change) return this.start(null);
		this.draw();
	}

	async relink() {
		this.busy = "relink";
		this.error = "";
		this.draw();
		try {
			await this.call("connection", { again: 1 });
		} catch (e) {
			this.error = e.message;
		}
		this.busy = "";
		this.load();
	}

	async act(what, method, args) {
		this.busy = what;
		this.error = "";
		this.draw();
		try {
			this.state = await this.call(method, args);
			if (what === "connect") (this.editing = false), (this.coding = false);
		} catch (e) {
			this.error = e.message;
		}
		this.busy = "";
		this.draw();
		this.load();
	}

	// The window is opened in the press itself.
	async start(win) {
		if (this.busy) return;
		if (win === undefined) {
			win = window.open("", "caffyne-connect", "popup,width=520,height=720");
			if (!win) {
				this.error = "Your browser blocked the Caffyne window. Allow pop-ups for this site, then try again.";
				return this.draw();
			}
		}
		this.busy = "start";
		this.error = "";
		this.draw();
		try {
			const begun = await this.call("begin_connecting");
			if (!win) return window.location.assign(begun.open);
			win.location.replace(begun.open);
			this.wait(win);
		} catch (e) {
			if (win) win.close();
			this.busy = "";
			this.error = e.message;
			this.draw();
		}
	}

	wait(win) {
		const done = () => {
			window.removeEventListener("focus", back);
			frappe.realtime.off("caffyne_connection", made);
			this.busy = "";
			this.editing = false;
			this.load();
		};
		const was = this.state && this.state.connected_on;
		const made = () => this.call("status").then((now) => now && now.connected && now.connected_on !== was && done(), () => undefined);
		const back = () => win.closed && done();
		window.addEventListener("focus", back);
		frappe.realtime.on("caffyne_connection", made);
	}

	// Back from Caffyne with a one-time code: the site claims the connection with it.
	async finish(returned) {
		this.busy = "finish";
		this.error = "";
		this.draw();
		try {
			this.state = await this.call("finish_connecting", returned);
			this.editing = false;
			if (CaffynePage.openedHere()) return window.close();
		} catch (e) {
			this.error = e.message;
		}
		this.busy = "";
		this.load();
	}

	// Frappe's own buttons, menu, indicator, checkboxes, grid and controls; Caffyne's mark and accent on top.
	draw() {
		const s = this.state;
		const esc = frappe.utils.escape_html;
		const mark = '<h1 class="cf-mark" aria-label="Caffyne">caffyne</h1>';
		if (!s) {
			this.root.innerHTML = mark + (this.error ? `<p class="cf-wrong" role="alert">${esc(this.error)}</p>` : '<p class="text-muted">Loading</p>');
			return;
		}
		const form = () =>
			`<form class="cf-connect">
				<div class="form-group">
					<label class="control-label" for="cf-code">Connection code</label>
					<textarea id="cf-code" class="form-control cf-code" rows="3" spellcheck="false" autocomplete="off" placeholder="caffyne-…"></textarea>
				</div>
				${this.error ? `<p class="cf-wrong" role="alert">${esc(this.error)}</p>` : ""}
				<div class="cf-row">
					<button type="submit" class="btn btn-primary btn-sm" ${this.busy ? "disabled" : ""}>${this.busy === "connect" ? "Connecting" : "Connect with this code"}</button>
					<button type="button" class="btn btn-default btn-sm" data-do="uncode">Cancel</button>
				</div>
			</form>`;

		if (this.busy === "finish") {
			this.root.innerHTML = `${mark}<h2 class="cf-title">Connecting</h2>`;
		} else if (!s.connected || this.editing) {
			const waiting = this.busy === "start";
			const start = s.may_change
				? `<div class="cf-row cf-start">
						<button type="button" class="btn btn-primary cf-big" data-do="start" ${this.busy ? "disabled" : ""}>${waiting ? "Waiting for Caffyne" : "Connect to Caffyne"}</button>
						${this.editing && !waiting ? '<button type="button" class="btn btn-default" data-do="keep">Cancel</button>' : ""}
					</div>
					${waiting ? '<p class="cf-hint text-muted">Finish in Caffyne. This page updates by itself.</p>' : ""}
					${!waiting && !this.coding ? '<button type="button" class="btn-reset cf-code-link" data-do="code">Have a connection code?</button>' : ""}
					${!waiting && this.coding ? form() : ""}
					${!this.coding && this.error ? `<p class="cf-wrong" role="alert">${esc(this.error)}</p>` : ""}`
				: '<p class="text-muted">Only a System Manager can connect this site. Ask one to open this page.</p>';
			this.root.innerHTML = `${mark}
				<h2 class="cf-title">${this.editing ? "Connect again" : "Connect this site"}</h2>
				${start}`;
		} else {
			const used = s.heard_ago !== null && s.heard_ago !== undefined ? CaffynePage.ago(s.heard_ago) : "";
			const lost = s.link === "not_connected", away = s.link === "unreachable";
			const pill = (colour, said) => `<span class="indicator-pill ${colour}">${said}</span>`;
			const connection = lost
				? pill("gray", "Not connected")
				: away
					? pill("red", "Can't reach Caffyne")
					: used
						? `${pill("green", "Connected")}<p class="cf-under text-muted">Last used ${esc(used)}</p>`
						: `${pill("orange", "Connecting")}<p class="cf-under text-muted">Finish in Caffyne. This page updates by itself.</p>`;
			const act = lost
				? s.may_change
					? '<button type="button" class="btn btn-default btn-sm" data-do="again">Connect again</button>'
					: ""
				: away
					? `<button type="button" class="btn btn-default btn-sm" data-do="relink" ${this.busy ? "disabled" : ""}>${this.busy === "relink" ? "Trying" : "Try again"}</button>`
					: `<a class="btn btn-primary btn-sm" href="${esc(s.shell)}" target="_blank" rel="noopener">Open Caffyne</a>`;
			// Rare actions, under ···.
			const rare = s.may_change && !lost ? [["again", "Connect again"], ...(this.access ? [["engine", "Policy engine"]] : [])] : [];
			const more = rare.length
				? `<div class="dropdown">
						<button type="button" class="btn btn-default btn-sm icon-btn" data-toggle="dropdown" aria-haspopup="true" aria-expanded="false" aria-label="More">${frappe.utils.icon("dot-horizontal", "sm")}</button>
						<div class="dropdown-menu dropdown-menu-right" role="menu">${rare.map(([d, l]) => `<button type="button" class="dropdown-item" role="menuitem" data-do="${d}">${l}</button>`).join("")}</div>
					</div>`
				: "";
			const locked = s.may_change ? "" : '<p class="cf-note text-muted">Only a System Manager can change these settings.</p>';
			this.root.innerHTML = `${mark}
				${locked}
				<section class="cf-rows">
					<div class="cf-item">
						<div class="cf-state">${connection}</div>
						<div class="cf-acts-row">${act}${more}</div>
					</div>
					<div class="cf-item">
						${CaffynePage.check("cf-routines", "Routines can create Drafts", "Off: routines can only read.", s.routines, 'data-do="routines"', s.may_change && !this.busy)}
					</div>
					${this.accessDrawn()}
				</section>
				${this.engineDrawn()}
				${this.ravenDrawn()}
				${this.toolsDrawn()}
				${this.error ? `<p class="cf-wrong" role="alert">${esc(this.error)}</p>` : ""}
				${this.foot(s)}`;
		}
		this.wire();
	}

	// The desk's Check field: its box, its label, and the help under it.
	static check(id, label, help, on, attrs, may) {
		return `<div class="checkbox cf-checkbox">
			<label for="${id}"><span class="input-area"><input type="checkbox" id="${id}" ${attrs} ${on ? "checked" : ""} ${may ? "" : "disabled"}></span><span class="label-area">${label}</span></label>
			${help ? `<p class="help-box small text-muted">${help}</p>` : ""}
		</div>`;
	}

	ravenDrawn() {
		const r = this.raven;
		if (!r || !r.installed) return "";
		const act = r.joined
			? '<span class="indicator-pill green">Added</span>'
			: `<button type="button" class="btn btn-default btn-sm" data-do="raven" ${r.may_change && !this.busy ? "" : "disabled"}>${this.busy === "raven" ? "Adding" : "Add to Raven"}</button>`;
		return `<section class="cf-rows cf-gap"><div class="cf-item">
			<div><h2>Caffyne in Raven</h2><p class="cf-under text-muted">Message Caffyne, or mention it in a channel.</p></div>
			${act}</div></section>`;
	}

	toolsDrawn() {
		const t = this.tools, esc = frappe.utils.escape_html;
		if (!t || !t.apps || !t.apps.length) return "";
		const DOES = { read: "reads", write: "makes and changes", submit: "submits", cancel: "cancels", delete: "deletes" };
		const app = (a) => {
			const tools = a.tools.map((x) => `<li><span>${esc(x.name.split("/").pop().replace(/_/g, " "))}</span> <span class="text-muted">· ${esc(x.effects.map((e) => DOES[e]).join(", "))}${x.doctypes.length ? " " + esc(x.doctypes.join(", ")) : ""}</span></li>`).join("");
			const wrong = a.problems.map((p) => `<li class="text-muted">${esc(p.tool)}: ${esc(p.problem)}</li>`).join("");
			const id = "cf-app-" + a.app.replace(/[^\w-]/g, "");
			return `<div class="cf-item cf-top">
				<div>${CaffynePage.check(id, esc(a.title), "", a.on, `data-do="tools" data-app="${esc(a.app)}"`, t.may_change && !this.busy)}<ul class="cf-list">${tools}${wrong}</ul></div>
			</div>`;
		};
		return `<h2 class="cf-head">Tools from other apps</h2>
			<p class="cf-under text-muted">Each runs with the permissions of the user who asks.</p>
			<section class="cf-rows">${t.apps.map(app).join("")}</section>`;
	}

	// Role Permissions for Caffyne: one row while nothing is limited, the role table (the desk's grid) once something is.
	accessDrawn() {
		const a = this.access, esc = frappe.utils.escape_html;
		if (!a) return "";
		const NAMES = { read: "Read", write: "Write", submit: "Submit", cancel: "Cancel", delete: "Delete" };
		const may = a.may_change && !this.busy;
		const who = (r) => esc(r.role || r.user);
		const head = (said) => `<div><h2>Role Permissions for Caffyne</h2><p class="cf-under text-muted">${said}</p></div>`;
		if (a.engine) return `<div class="cf-item">${head("Set by your policy engine.")}</div>`;
		const open = a.rules.length === 1 && a.rules[0].role === "All" && a.abilities.every((ab) => a.rules[0].abilities.indexOf(ab) !== -1);
		const edit = a.may_change ? `<button type="button" class="btn btn-default btn-sm" data-do="perms">Edit</button>` : "";
		if (open && this.opened !== "perms") return `<div class="cf-item">${head("No limits. Each user's own Role Permissions apply.")}${edit}</div>`;
		const taken = new Set(a.rules.map((r) => r.role).filter(Boolean));
		const left = a.roles.filter((r) => !taken.has(r));
		const cell = (inner, more = "") => `<div class="col grid-static-col ${more}">${inner}</div>`;
		const box = (r, i, ab) =>
			cell(`<input type="checkbox" aria-label="${who(r)}: ${NAMES[ab]}" data-do="ability" data-rule="${i}" data-ability="${ab}" ${r.abilities.indexOf(ab) !== -1 ? "checked" : ""} ${may ? "" : "disabled"}>`, "cf-tick");
		const remove = (i, r) => (a.may_change ? `<button type="button" class="btn btn-link btn-xs cf-x" data-do="unrule" data-rule="${i}" aria-label="Remove ${who(r)}" ${may ? "" : "disabled"}>×</button>` : "");
		const rows = a.rules.map((r, i) => `<div class="grid-row"><div class="data-row row m-0">${cell(who(r), "cf-role")}${a.abilities.map((ab) => box(r, i, ab)).join("")}${cell(remove(i, r), "cf-end")}</div></div>`);
		if (this.adding) rows.push(`<div class="grid-row"><div class="data-row row m-0">${cell('<div class="cf-pick-role"></div>', "cf-role cf-editing")}${a.abilities.map(() => cell("", "cf-tick")).join("")}${cell('<button type="button" class="btn btn-link btn-xs cf-x" data-do="unadd" aria-label="Cancel">×</button>', "cf-end")}</div></div>`);
		const grid = `<div class="form-grid-container cf-grid"><div class="form-grid">
				<div class="grid-heading-row"><div class="grid-row"><div class="data-row row m-0">${cell("Role", "cf-role")}${a.abilities.map((ab) => cell(NAMES[ab], "cf-tick")).join("")}${cell("", "cf-end")}</div></div></div>
				<div class="grid-body"><div class="rows">${rows.join("")}</div>${rows.length ? "" : '<div class="grid-empty text-center text-extra-muted">No role can use Caffyne.</div>'}</div>
			</div></div>`;
		const add = a.may_change && left.length && !this.adding ? `<div class="grid-footer"><button type="button" class="btn btn-xs btn-secondary grid-add-row" data-do="addrow" ${may ? "" : "disabled"}>Add Row</button></div>` : "";
		return `<div class="cf-item cf-top cf-perms">${head("A role can use Caffyne only as ticked here.")}${grid}${add}</div>`;
	}

	// The policy engine's address, opened from ···.
	engineDrawn() {
		const a = this.access, esc = frappe.utils.escape_html;
		if (!a || !a.may_change || this.opened !== "engine") return "";
		const may = !this.busy;
		return `<form class="cf-connect cf-engine">
				<div class="form-group">
					<label class="control-label" for="cf-engine">Policy engine URL</label>
					<input id="cf-engine" class="form-control" type="url" placeholder="https://pdp.example.com/access/v1/evaluation" value="${esc(a.engine || "")}">
					<p class="help-box small text-muted">OpenID AuthZEN 1.0 Access Evaluation API.</p>
				</div>
				<div class="form-group">
					<label class="control-label" for="cf-engine-token">Token${a.engine_token ? " (saved)" : ""}</label>
					<input id="cf-engine-token" class="form-control" type="password" autocomplete="off">
				</div>
				<div class="cf-row"><button type="submit" class="btn btn-primary btn-sm" ${may ? "" : "disabled"}>Save</button>${a.engine ? '<button type="button" class="btn btn-default btn-sm" data-do="noengine">Stop using it</button>' : ""}<button type="button" class="btn btn-default btn-sm" data-do="engine">Cancel</button></div>
			</form>`;
	}
	saveAccess(rules, engine, token) {
		const a = this.access;
		this.busy = "access";
		this.error = "";
		this.draw();
		const args = { rules: JSON.stringify(rules), engine: engine === undefined ? a.engine || "" : engine };
		if (token !== undefined) args.engine_token = token;
		return this.call("access.save", args)
			.then((now) => (this.access = now), (e) => (this.error = e.message))
			.finally(() => ((this.busy = ""), this.draw()));
	}

	static release(text) {
		const out = [];
		for (const part of String(text || "").trim().split(".")) {
			const digits = /^\d+/.exec(part);
			if (!digits) break;
			out.push(Number(digits[0]));
		}
		return out;
	}

	static after(a, b) {
		const x = CaffynePage.release(a), y = CaffynePage.release(b);
		for (let i = 0; i < Math.max(x.length, y.length); i++) if ((x[i] || 0) !== (y[i] || 0)) return (x[i] || 0) > (y[i] || 0);
		return false;
	}

	// Footer: the installed version, and for a System Manager whether a newer release exists.
	foot(s) {
		const esc = frappe.utils.escape_html;
		const r = s.release;
		const has = `<span class="cf-soft">Caffyne Connect ${esc(s.version)}</span>`;
		const dot = `<span class="cf-soft" aria-hidden="true">·</span>`;
		if (!r) return `<footer class="cf-foot">${has}</footer>`;
		if (r.state !== "available" && r.state !== "needed") {
			const said = this.busy === "check" ? "Checking" : this.checked === "failed" ? "Couldn't check" : r.state === "current" ? "Up to date" : "";
			return `<footer class="cf-foot">${has}${said ? `${dot}<span class="cf-soft" role="status">${said}</span>` : ""}
				<button type="button" class="cf-plain cf-soft cf-again${this.busy === "check" ? " going" : ""}" data-do="check" aria-label="Check for a newer version" title="Check for a newer version" ${this.busy === "check" ? "disabled" : ""}>
					<svg viewBox="0 0 16 16" width="13" height="13" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M13.5 8a5.5 5.5 0 1 1-1.6-3.9"/><path d="M13.5 2.5v3h-3"/></svg>
				</button></footer>`;
		}
		const standing = r.state === "needed" ? `<span class="cf-firm">Update needed</span>` : `<span class="cf-soft">${esc(r.latest)} available</span>`;
		const button = (what, label) => `<button type="button" class="cf-plain cf-act" data-do="${what}" aria-expanded="${this.opened === what ? "true" : "false"}">${label}</button>`;
		const notes = r.notes && r.notes.length ? button("notes", "What’s new") : "";
		let open = "";
		if (this.opened === "notes" && notes) {
			const each = r.notes.map((n) => `<li><b>${esc(n.version)}</b><ul>${n.lines.map((l) => `<li>${esc(l)}</li>`).join("")}</ul></li>`).join("");
			const more = r.more ? `<p class="cf-soft">${r.more} earlier ${r.more === 1 ? "release" : "releases"} not shown</p>` : "";
			open = `<div class="cf-update cf-notes"><ul>${each}</ul>${more}</div>`;
		} else if (this.opened === "how") {
			const needs = r.state === "needed" ? `<p class="cf-soft">Caffyne works with Caffyne Connect ${esc(r.least)} or newer.</p>` : "";
			open =
				r.host === "frappe_cloud"
					? `<div class="cf-update">${needs}<p class="cf-soft">In the Frappe Cloud dashboard, open this site’s bench group, deploy the available update, then update this site.</p></div>`
					: `<div class="cf-update">${needs}<p class="cf-soft">On the site’s server, in the bench folder, run:</p><div class="cf-cmd"><pre>${UPDATE_COMMAND}</pre><button type="button" class="btn btn-default btn-xs" data-do="copy">${this.copied ? "Copied" : "Copy"}</button></div></div>`;
		}
		return `<footer class="cf-foot"><span class="cf-said">${has}${dot}${standing}</span><span class="cf-acts">${notes}${button("how", "How to update")}</span></footer>${open}`;
	}

	wire() {
		const root = this.root;
		const form = root.querySelector(".cf-connect:not(.cf-engine)");
		if (form) {
			const box = form.querySelector("textarea");
			if (this.kept) box.value = this.kept;
			box.addEventListener("input", () => (this.kept = box.value));
			if (!this.busy) box.focus();
			form.addEventListener("submit", (e) => {
				e.preventDefault();
				const code = box.value.trim();
				if (!code) return box.focus();
				this.act("connect", "connect", { code: code }).then(() => {
					if (!this.error) this.kept = "";
				});
			});
		}
		const engine = root.querySelector(".cf-engine");
		if (engine)
			engine.addEventListener("submit", (e) => {
				e.preventDefault();
				const token = engine.querySelector("#cf-engine-token").value;
				this.saveAccess(this.access.rules, engine.querySelector("#cf-engine").value.trim(), token ? token : undefined).then(() => !this.error && ((this.opened = ""), this.draw()));
			});
		this.pickRole(root.querySelector(".cf-pick-role"));
		root.querySelectorAll("[data-do]").forEach((el) =>
			el.addEventListener(el.type === "checkbox" ? "change" : "click", () => {
				const what = el.getAttribute("data-do");
				if (what === "tools") {
					this.busy = "tools";
					this.draw();
					this.call("tools.switch", { app: el.getAttribute("data-app"), on: el.checked ? 1 : 0 })
						.then((now) => (this.tools = now), (e) => (this.error = e.message))
						.finally(() => ((this.busy = ""), this.draw()));
				}
				if (what === "ability") {
					const i = Number(el.getAttribute("data-rule")), ab = el.getAttribute("data-ability");
					const rules = this.access.rules.map((r, n) => {
						if (n !== i) return r;
						const on = r.abilities.indexOf(ab) !== -1;
						// Without Read, no other ability means anything.
						const abilities = on ? (ab === "read" ? [] : r.abilities.filter((x) => x !== ab)) : [...r.abilities, ab];
						return { ...r, abilities: abilities };
					});
					this.saveAccess(rules);
				}
				if (what === "raven") {
					this.busy = "raven";
					this.draw();
					this.call("raven.setup").then((now) => (this.raven = now), (e) => (this.error = e.message)).finally(() => ((this.busy = ""), this.draw()));
				}
				if (what === "unrule") this.saveAccess(this.access.rules.filter((_, n) => n !== Number(el.getAttribute("data-rule"))));
				if (what === "addrow") (this.adding = true), this.draw();
				if (what === "unadd") (this.adding = false), this.draw();
				if (what === "perms") (this.opened = this.opened === "perms" ? "" : "perms"), this.draw();
				if (what === "engine") (this.opened = this.opened === "engine" ? "" : "engine"), this.draw();
				if (what === "noengine") this.saveAccess(this.access.rules, "", "").then(() => ((this.opened = ""), this.draw()));
				if (what === "routines") this.act("routines", "set_routines", { on: el.checked ? 1 : 0 });
				if (what === "start") this.start();
				if (what === "code") (this.coding = true), (this.error = ""), this.draw();
				if (what === "uncode") (this.coding = false), (this.error = ""), (this.kept = ""), this.draw();
				if (what === "again") (this.editing = true), (this.opened = ""), (this.error = ""), this.draw();
				if (what === "keep") (this.editing = false), (this.coding = false), (this.error = ""), (this.kept = ""), this.draw();
				if (what === "notes" || what === "how") (this.opened = this.opened === what ? "" : what), this.draw();
				if (what === "check") this.act("check", "check_release").then(() => ((this.checked = this.error ? "failed" : "done"), (this.error = ""), this.draw()));
				if (what === "relink") this.relink();
				if (what === "copy") {
					const done = () => ((this.copied = true), this.draw(), setTimeout(() => ((this.copied = false), this.draw()), 1400));
					const text = UPDATE_COMMAND;
					if (navigator.clipboard && navigator.clipboard.writeText) navigator.clipboard.writeText(text).then(done, () => undefined);
				}
			})
		);
	}

	// Add Row: the new row's role, chosen in the desk's own Select control; chosen, it is saved with Read.
	pickRole(parent) {
		if (!parent) return;
		const a = this.access;
		const taken = new Set(a.rules.map((r) => r.role).filter(Boolean));
		const left = a.roles.filter((r) => !taken.has(r));
		const control = frappe.ui.form.make_control({
			parent: parent,
			df: { fieldtype: "Select", fieldname: "cf_role", label: "Role", options: ["", ...left], placeholder: "Role" },
			only_input: true,
			render_input: true,
		});
		control.$input.attr("aria-label", "Role").trigger("focus");
		control.$input.on("change", () => {
			const role = control.get_value();
			if (!role) return;
			this.adding = false;
			this.saveAccess([...a.rules, { role: role, abilities: ["read"] }]);
		});
	}
}
