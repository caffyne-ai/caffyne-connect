// Caffyne in the desk: a Caffyne row (and Ctrl+Shift+E, ⌘⇧E on a Mac) opens Caffyne's chat in a panel beside any desk
// page, for users the site lets use Caffyne.
(function () {
	"use strict";
	if (window.parent !== window || window.__caffyneDesk) return;
	window.__caffyneDesk = true;

	// tokens:begin (generated from Caffyne's design tokens; never edited by hand)
	// Caffyne's accent and the words on it, for the dot and count that say something waits.
	const ACCENT = "#e16c10";
	const ON_ACCENT = "#23180f";
	const PAGE = "#f9f7f3";
	const PAGE_DARK = "#1f1e1c";
	const EASE = "cubic-bezier(0.2, 0.8, 0.2, 1)";
	const EASE_IN_OUT = "cubic-bezier(0.4, 0, 0.2, 1)";
	const DUR = {"quick":120,"base":200,"shimmer":1600};
	const WEIGHT = 600;
	const BADGE = 13;
	const BADGE_TEXT = 9;
	// tokens:end

	const PANEL_WIDTH = 420;
	const MIN_WIDTH = 340;
	// The room the page keeps beside the panel; narrower, the panel lies over the page.
	const MIN_PAGE_WIDTH = 880;
	const SLIDE_TIME = DUR.base;
	// The loading C shows until the chat says it has painted, at most this long.
	const WAIT_AT_MOST = 20000;
	const LAYER = 1035;
	const ASSETS = "/assets/caffyne_connect/images/";
	const SHORTCUT = "shift+ctrl+e";
	const SHORTCUT_LABEL = "ctrl+shift+e";
	// How long a page with its panel put away waits before claiming a sound.
	const CLAIM_AFTER = 150;
	// How near the viewport's right edge a fixed thing ends to count as pinned there.
	const PINNED_WITHIN = 64;

	let panel = null;

	// Draws the row for what the boot says now, and takes it away when it says nothing.
	function start() {
		const given = window.frappe && frappe.boot && frappe.boot.caffyne_desk;
		const shell = given && typeof given.shell === "string" ? given.shell : "";
		let origin = "";
		try {
			origin = new URL(shell).origin;
		} catch (e) {
			origin = "";
		}
		if (!origin || origin !== shell.replace(/\/+$/, "")) return panel && panel.gone();
		if (panel) return panel.back(origin);
		panel = new Panel(origin);
		panel.button();
	}

	// Follows the connection: the site says when it changed (settings.CHANGED), and the newest answer is drawn.
	let asked = 0;
	function follow() {
		const live = window.frappe && frappe.realtime;
		if (!live || !live.socket || typeof live.on !== "function" || follow.on) return;
		follow.on = true;
		live.on("caffyne_connection", () => {
			const n = ++asked;
			frappe.xcall("caffyne_connect.desk.mine").then((given) => {
				if (n !== asked) return;
				frappe.boot.caffyne_desk = given || null;
				start();
			}, () => undefined);
		});
	}

	class Panel {
		constructor(shell) {
			this.shell = shell;
			// Read from the boot.
			this.user = (frappe.boot.user && frappe.boot.user.name) || frappe.session.user || "";
			this.key = "caffyne_desk:" + this.user;
			this.state = this.load();
			this.frame = null;
			this.ran = false;
			if (this.state.open) this.open({ slide: false, focus: false });
			window.addEventListener("resize", () => this.place());
			window.addEventListener("message", (e) => this.heard(e));
			document.addEventListener("keydown", (e) => {
				if (e.key !== "Escape" || !this.state.open || e.defaultPrevented) return;
				if (document.querySelector(".modal.show, .dropdown-menu.show, .awesomplete > ul:not([hidden])")) return;
				const at = document.activeElement;
				if (at && (at.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(at.tagName))) return;
				this.close();
			});
			new MutationObserver(() => this.tellTheme()).observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme"] });
			// What the desk adds over the page (a toast's stack, a dialog) is added to the body.
			new MutationObserver((list) => list.forEach((m) => this.pin(m.addedNodes))).observe(document.body, { childList: true });
			this.hearNeeds();
		}

		// What waits on the user, as the site tells it.
		hearNeeds() {
			const hear = () => {
				const live = window.frappe && frappe.realtime;
				const socket = live && live.socket;
				if (!socket || typeof socket.on !== "function" || this.hearing) return;
				this.hearing = true;
				socket.on("caffyne_needs", (m) => {
					if (!m || !Number.isInteger(m.count) || m.count < 0) return;
					const was = this.counted ? this.badge.count : null;
					this.badgeSays({ count: m.count });
					if (was !== null && m.count > was) this.chime(m.id);
				});
				socket.on("connect", () => this.recount());
				if (live && typeof live.connect === "function") live.connect();
			};
			hear();
			if (!this.hearing && window.jQuery) jQuery(document).one("app_ready", hear);
		}

		recount() {
			this.say({ caffyne_desk: 1, event: "recount" });
		}

		load() {
			try {
				return JSON.parse(localStorage.getItem(this.key)) || {};
			} catch (e) {
				return {};
			}
		}

		save() {
			try {
				localStorage.setItem(this.key, JSON.stringify({ open: !!this.state.open, width: this.state.width || 0 }));
			} catch (e) {
				// blocked storage only forgets the panel's place
			}
		}

		theme() {
			const t = document.documentElement.getAttribute("data-theme");
			return t === "dark" ? "dark" : "light";
		}

		// ---- the row that opens it ----

		// Drawn beside the desk's own controls.
		button() {
			this.style();
			let queued = false;
			const fill = () => {
				queued = false;
				if (this.away) return;
				try {
					this.place16() || this.placeNavbar();
					this.fitRow();
					if (this.badge) this.showBadge();
				} catch (e) {
					// The desk keeps working without the row.
				}
			};
			fill();
			this.fill = fill;
			// The desk draws its sidebar and bar after this script runs, and again on some navigations.
			new MutationObserver(() => {
				if (!queued) (queued = true), requestAnimationFrame(fill);
			}).observe(document.body, { childList: true, subtree: true });
			new MutationObserver(() => this.fitRow()).observe(document.body, { attributes: true, attributeFilter: ["class"] });
			if (window.jQuery) jQuery(document).on("sidebar-expand", () => requestAnimationFrame(() => this.badge && this.showBadge()));
			window.addEventListener("resize", () => this.fitRow());
			this.shortcut();
			this.watchFlow();
			this.loadWhenIdle();
		}

		// Loads the chat out of sight once the desk is idle.
		loadWhenIdle() {
			const go = () => {
				try {
					this.make();
				} catch (e) {
					// The row works without it; the panel loads when opened.
				}
			};
			const idle = () => (window.requestIdleCallback ? requestIdleCallback(go, { timeout: 8000 }) : setTimeout(go, 3000));
			if (document.readyState === "complete") idle();
			else window.addEventListener("load", idle, { once: true });
		}

		askForNeeds() {
			this.needsAsked = !this.chatReady;
			if (this.chatReady) this.say({ caffyne_desk: 1, event: "needs" });
		}

		// What the row shows: a `count`, else a dot for an `unseen` reply, else nothing.
		badgeSays(change) {
			this.badge = Object.assign({ count: 0, unseen: false }, this.badge, change);
			if ("count" in change) this.counted = true;
			this.showBadge();
		}

		// Something new waits: two soft notes, once per browser, not while this panel is open or sounds are muted.
		chime(id) {
			if (typeof id !== "string" || !id) return;
			const open = !!this.state.open;
			if (!open && ((frappe.boot.user && frappe.boot.user.mute_sounds) || (navigator.userActivation && !navigator.userActivation.hasBeenActive))) return;
			const key = "caffyne_desk_chimed:" + this.user;
			const claim = () => {
				try {
					if (localStorage.getItem(key) === id) return;
					localStorage.setItem(key, id);
				} catch (e) {
					// without storage each page decides alone
				}
				if (!open) tone();
			};
			const take = () => (navigator.locks ? navigator.locks.request(key, claim) : claim());
			if (open) take();
			else setTimeout(take, CLAIM_AFTER);
		}

		showBadge() {
			const b = this.badge || { count: 0, unseen: false };
			const n = b.count > 99 ? "99+" : b.count > 0 ? String(b.count) : "";
			const label = n ? __("Caffyne, {0} waiting", [n]) : b.unseen ? __("Caffyne, a reply to read") : __("Caffyne");
			document.querySelectorAll(".standard-items-band > [data-caffyne-desk-button]").forEach((row) => {
				const suffix = row.querySelector(".sidebar-item-suffix");
				if (!suffix) return;
				const want = n ? "count:" + n : b.unseen ? "dot" : "keys";
				const anchor = row.querySelector(".item-anchor");
				if (anchor) anchor.setAttribute("aria-label", label);
				if (suffix.dataset.caffyneShows === want) return;
				suffix.dataset.caffyneShows = want;
				suffix.innerHTML = n
					? '<span class="notification-count">' + n + "</span>"
					: b.unseen
						? '<span class="caffyne-desk-dot"></span>'
						: '<span class="keyboard-shortcut">' + frappe.utils.escape_html(shortcutLabel()) + "</span>";
			});
			document.querySelectorAll(".dock-utilities [data-caffyne-desk-button], [data-caffyne-desk-button] > .caffyne-desk-nav").forEach((el) => {
				el.setAttribute("aria-label", label);
			});
			document.querySelectorAll(".dock-utilities [data-caffyne-desk-button], [data-caffyne-desk-button] > .caffyne-desk-nav, .standard-items-band > [data-caffyne-desk-button] .caffyne-desk-glyph").forEach((el) => {
				let badge = el.querySelector(":scope > .caffyne-desk-badge");
				if (!n && !b.unseen) {
					if (badge) badge.remove();
				} else {
					if (!badge) {
						badge = document.createElement("span");
						el.appendChild(badge);
					}
					badge.className = "caffyne-desk-badge " + (n ? "caffyne-desk-count" : "caffyne-desk-dot");
					badge.textContent = n;
					badge.style.setProperty("--caffyne-desk-ring", surfaceUnder(el));
				}
			});
		}

		mark() {
			return '<img class="caffyne-desk-mark" alt="" aria-hidden="true" width="13" height="16" src="' + this.markSrc() + '">';
		}

		glyph() {
			return '<span class="icon icon-sm caffyne-desk-glyph">' + this.mark() + "</span>";
		}

		markSrc() {
			return ASSETS + "caffyne-mark-" + this.theme() + ".svg";
		}

		place16() {
			const sidebar = window.frappe && frappe.app && frappe.app.sidebar;
			const band = document.querySelector(".body-sidebar .standard-items-band");
			const utilities = document.querySelector(".dock-utilities");
			if (!sidebar || (!band && !utilities)) return false;
			const label = __("Caffyne");
			if (band && !band.querySelector(":scope > [data-caffyne-desk-button]") && typeof sidebar.make_sidebar_item === "function") {
				const row = sidebar.make_sidebar_item({
					container: band,
					item: {
						label: label,
						icon: "list",
						standard: true,
						type: "Button",
						class: "caffyne-desk-row",
						suffix: { keyboard_shortcut: SHORTCUT_LABEL },
						onClick: () => this.toggle(),
					},
				});
				const el = row && row.wrapper && row.wrapper[0];
				if (el) {
					el.setAttribute("data-caffyne-desk-button", "");
					const icon = el.querySelector(".sidebar-item-icon");
					if (icon) icon.innerHTML = this.glyph();
					const flow = band.querySelector(":scope > .sidebar-flow");
					if (flow) flow.after(el);
				}
			}
			if (utilities && !utilities.querySelector("[data-caffyne-desk-button]")) {
				const dock = sidebar.dock;
				let tile = dock && typeof dock.make_utility === "function" ? dock.make_utility({ label: label, icon: "list", css_class: "caffyne-desk-tile" }) : null;
				tile = tile && tile[0] ? tile[0] : $('<button class="dock-item caffyne-desk-tile"></button>').attr("aria-label", label).attr("title", label).append('<span class="dock-item-icon"></span>')[0];
				tile.setAttribute("data-caffyne-desk-button", "");
				const icon = tile.querySelector(".dock-item-icon");
				if (icon) icon.innerHTML = this.glyph();
				tile.addEventListener("click", () => this.toggle());
				utilities.appendChild(tile);
			}
			return true;
		}

		placeNavbar() {
			const bell = document.querySelector(".navbar .dropdown-notifications");
			const bar = bell ? bell.parentElement : document.querySelector(".navbar .navbar-nav");
			if (!bar || bar.querySelector(":scope > [data-caffyne-desk-button]")) return;
			const label = __("Caffyne");
			const li = $('<li class="nav-item" data-caffyne-desk-button></li>');
			const b = $('<button class="btn-reset nav-link caffyne-desk-nav"></button>')
				.attr("aria-label", label)
				.attr("title", label + " (" + shortcutLabel() + ")")
				.append(this.mark());
			b.on("click", () => this.toggle());
			li.append(b);
			if (bell) bar.insertBefore(li[0], bell);
			else bar.prepend(li[0]);
		}

		fitRow() {
			const row = document.querySelector(".standard-items-band > [data-caffyne-desk-button]");
			if (!row) return;
			const peers = Array.from(row.parentElement.children).filter((el) => el !== row && !el.classList.contains("hidden"));
			row.classList.remove("hidden");
			const taken = peers.length > 0 && peers.every((el) => getComputedStyle(el).display === "none");
			row.classList.toggle("hidden", taken);
		}

		shortcut() {
			if (!(frappe.ui && frappe.ui.keys && typeof frappe.ui.keys.add_shortcut === "function")) return;
			frappe.ui.keys.add_shortcut({
				shortcut: SHORTCUT,
				action: () => this.toggle(),
				description: __("Open or close Caffyne"),
				ignore_inputs: true,
			});
		}

		// Opening another panel on the right edge closes this one, and the other way round.
		watchFlow() {
			const find = () => {
				if (this.flowPanel) return;
				const host = document.querySelector("flow-launcher");
				const panel = host && host.shadowRoot && host.shadowRoot.querySelector("[role=dialog]");
				if (!panel) return;
				this.flowPanel = panel;
				const seen = () => {
					if (this.flowOpen() && this.state.open) this.close();
				};
				new MutationObserver(seen).observe(panel, { attributes: true, attributeFilter: ["inert"] });
				seen();
			};
			find();
			if (this.flowPanel) return;
			const look = new MutationObserver(() => {
				find();
				if (this.flowPanel) look.disconnect();
			});
			look.observe(document.body, { childList: true });
			setTimeout(() => look.disconnect(), 30000);
		}

		flowOpen() {
			return !!this.flowPanel && !this.flowPanel.inert;
		}

		closeFlow() {
			if (this.flowOpen() && window.flow && typeof window.flow.toggle === "function") window.flow.toggle();
		}

		markTheme() {
			const src = this.markSrc();
			document.querySelectorAll(".caffyne-desk-mark").forEach((img) => {
				if (img.getAttribute("src") !== src) img.setAttribute("src", src);
			});
		}

		style() {
			if (document.getElementById("caffyne-desk-style")) return;
			const s = document.createElement("style");
			s.id = "caffyne-desk-style";
			s.textContent = PAGE_STYLE;
			document.head.appendChild(s);
		}

		// ---- the panel ----

		make() {
			if (this.host) return;
			this.host = document.createElement("caffyne-desk");
			const root = this.host.attachShadow({ mode: "open" });
			root.innerHTML =
				"<style>" + STYLE + "</style>" +
				'<div class="panel" role="complementary" aria-label="Caffyne" inert>' +
				'<div class="window"><div class="wait" aria-hidden="true"><img class="wait-mark" alt="" width="26" height="32"></div></div>' +
				'<div class="shield"></div>' +
				'<div class="edge" title="' + frappe.utils.escape_html(__("Drag to resize, double-click to reset")) + '"></div>' +
				"</div>";
			this.panel = root.querySelector(".panel");
			this.wait = root.querySelector(".wait");
			this.waitMark = root.querySelector(".wait-mark");
			const edge = root.querySelector(".edge");
			edge.addEventListener("pointerdown", (e) => this.resize(e));
			edge.addEventListener("dblclick", () => {
				this.state.width = PANEL_WIDTH;
				this.place();
				this.save();
			});
			// Focus going into the chat stays here.
			this.host.addEventListener("focusin", (e) => e.stopPropagation());
			document.body.appendChild(this.host);
			this.window = root.querySelector(".window");
			this.tellTheme();
			this.waiting(true);
			this.check();
		}

		// Asks the site whether Caffyne still holds it before showing the chat.
		check(again = false) {
			this.waiting(true);
			if (this.said) this.said.remove(), (this.said = null);
			frappe
				.xcall("caffyne_connect.settings.connection", again ? { again: 1 } : {})
				.then((r) => this.linked((r && r.link) || "unreachable"), () => this.linked("unreachable"));
		}

		linked(link) {
			if (link === "connected" || link === "") return this.frameChat();
			this.waiting(false);
			if (link === "not_connected") this.gone();
			const manager = frappe.user && typeof frappe.user.has_role === "function" && frappe.user.has_role("System Manager");
			const esc = frappe.utils.escape_html;
			const act = link === "not_connected" ? (manager ? ["connect", __("Connect again")] : null) : ["retry", __("Try again")];
			this.said = document.createElement("div");
			this.said.className = "said";
			this.said.setAttribute("role", "status");
			this.said.innerHTML =
				'<p><span class="said-name">Caffyne</span><span class="said-sep" aria-hidden="true">·</span>' + esc(link === "not_connected" ? __("Not connected") : __("Unreachable")) + "</p>" +
				(act ? '<button type="button" data-do="' + act[0] + '">' + esc(act[1]) + "</button>" : "");
			const button = this.said.querySelector("button");
			if (button)
				button.addEventListener("click", () => {
					if (act[0] === "retry") return this.check(true);
					this.close();
					frappe.set_route("caffyne");
				});
			this.window.appendChild(this.said);
		}

		frameChat() {
			if (this.frame) return;
			this.frame = document.createElement("iframe");
			this.frame.title = "Caffyne";
			this.frame.setAttribute("allow", "clipboard-write");
			this.frame.src = this.shell + "/embed?" + new URLSearchParams({ site: location.origin, theme: this.theme() }).toString();
			// The workspace code is asked for only once the panel has been opened on this page.
			this.frame.addEventListener("load", () => {
				this.loaded = true;
				if (this.used) this.askForCode();
			});
			this.window.appendChild(this.frame);
			if (this.state.open) this.frame.focus();
		}

		gone() {
			this.away = true;
			document.querySelectorAll("[data-caffyne-desk-button]").forEach((el) => el.remove());
		}

		// Given again, perhaps by another Caffyne: the row comes back, and a chat framed for another is let go.
		back(shell) {
			if (shell !== this.shell) {
				this.close();
				if (this.frame) this.frame.remove();
				this.frame = null;
				this.loaded = false;
				this.shell = shell;
			}
			this.away = false;
			if (this.fill) this.fill();
			if (this.window && !this.frame) this.check();
		}

		waiting(on) {
			if (!this.wait) return;
			clearTimeout(this.waitTimer);
			this.wait.classList.toggle("gone", !on);
			if (on) this.waitTimer = setTimeout(() => this.waiting(false), WAIT_AT_MOST);
		}

		open({ slide = true, focus = true } = {}) {
			this.closeFlow();
			this.make();
			this.used = true;
			if (this.loaded) this.askForCode();
			this.badgeSays({ unseen: false });
			this.recount();
			if (this.badge && this.badge.count > 0) this.askForNeeds();
			if (slide) this.slide();
			this.state.open = true;
			this.panel.inert = false;
			this.place();
			this.save();
			if (focus && this.frame) this.frame.focus();
		}

		// Hidden, not removed.
		close() {
			if (!this.host) return;
			const inside = this.host.contains(document.activeElement) || document.activeElement === this.host;
			this.slide();
			this.state.open = false;
			this.panel.inert = true;
			this.squeeze();
			this.save();
			if (inside) {
				if (this.frame) this.frame.blur();
				document.activeElement.blur();
				window.focus();
			}
		}

		toggle() {
			if (this.state.open) this.close();
			else this.open();
		}

		width() {
			return Math.min(Math.max(this.state.width || PANEL_WIDTH, MIN_WIDTH), Math.max(MIN_WIDTH, innerWidth - MIN_PAGE_WIDTH));
		}

		place() {
			if (!this.panel) return;
			this.panel.style.setProperty("--width", this.width() + "px");
			this.squeeze();
		}

		squeeze() {
			const docked = !!this.state.open && innerWidth - this.width() >= MIN_PAGE_WIDTH;
			const page = document.documentElement;
			page.style.setProperty("--caffyne-dock-width", docked ? this.width() + "px" : "");
			page.toggleAttribute("data-caffyne-docked", docked);
			page.style.setProperty("--caffyne-panel-width", this.state.open && this.panel ? this.panel.offsetWidth + "px" : "");
			if (docked) this.pin(document.body.children);
		}

		// Moves what is fixed at the page's right edge beside the panel, and ends what spans the window at its edge.
		pin(nodes) {
			if (!document.documentElement.hasAttribute("data-caffyne-docked")) return;
			const look = (el) => {
				// Caffyne's own layers place themselves beside the panel.
				if (el === this.host || el.closest("[data-caffyne], [id^='caffyne-']") || el.hasAttribute("data-caffyne-pinned") || el.hasAttribute("data-caffyne-spanned") || getComputedStyle(el).position !== "fixed") return;
				const r = el.getBoundingClientRect();
				if (!r.width) return this.watch(el, look);
				if (r.left <= 0 && r.right >= innerWidth - PINNED_WITHIN) el.setAttribute("data-caffyne-spanned", "");
				else if (r.right >= innerWidth - PINNED_WITHIN) el.setAttribute("data-caffyne-pinned", "");
			};
			for (const n of Array.from(nodes)) {
				if (!(n instanceof Element)) continue;
				look(n);
				for (const c of n.children) {
					look(c);
					for (const g of c.children) look(g);
				}
			}
		}

		// Looks again at a fixed thing when it is shown.
		watch(el, look) {
			this.watched = this.watched || new WeakSet();
			if (this.watched.has(el)) return;
			this.watched.add(el);
			new MutationObserver(() => look(el)).observe(el, { attributes: true, attributeFilter: ["class", "style"] });
		}

		slide() {
			const page = document.documentElement;
			page.toggleAttribute("data-caffyne-sliding", true);
			this.host.toggleAttribute("data-sliding", true);
			clearTimeout(this.sliding);
			this.sliding = setTimeout(() => {
				page.removeAttribute("data-caffyne-sliding");
				this.host.removeAttribute("data-sliding");
			}, SLIDE_TIME + 50);
		}

		resize(event) {
			if (event.button !== 0) return;
			event.preventDefault();
			const edge = event.currentTarget;
			const from = event.clientX;
			const was = this.width();
			const move = (e) => {
				this.state.width = Math.round(was + from - e.clientX);
				this.place();
			};
			const end = () => {
				edge.removeEventListener("pointermove", move);
				edge.removeEventListener("lostpointercapture", end);
				this.panel.classList.remove("busy");
				this.state.width = this.width();
				this.save();
			};
			edge.setPointerCapture(event.pointerId);
			edge.addEventListener("pointermove", move);
			edge.addEventListener("lostpointercapture", end);
			this.panel.classList.add("busy");
		}

		tellTheme() {
			const theme = this.theme();
			this.markTheme();
			if (this.host) this.host.dataset.theme = theme;
			if (this.waitMark) this.waitMark.src = ASSETS + "caffyne-mark-" + theme + ".svg";
			if (this.badge) requestAnimationFrame(() => this.showBadge());
			this.say({ caffyne_desk: 1, event: "theme", theme: theme });
		}

		// ---- talking to the chat ----

		say(message) {
			if (this.frame && this.frame.contentWindow) this.frame.contentWindow.postMessage(message, this.shell);
		}

		heard(e) {
			if (!this.frame || e.source !== this.frame.contentWindow || e.origin !== this.shell) return;
			const m = e.data;
			if (!m || typeof m !== "object") return;
			if (m.caffyne_desk === 1 && m.event === "assertion" && typeof m.id === "string") return this.assertion(m.id);
			if (m.caffyne_desk === 1 && m.event === "close") return this.close();
			if (m.caffyne_desk === 1 && (m.event === "ready" || m.event === "leaving")) {
				this.chatReady = m.event === "ready";
				if (this.chatReady && this.needsAsked) this.askForNeeds();
				return this.waiting(m.event === "leaving");
			}
			if (m.caffyne_desk === 1 && m.event === "needs" && Number.isInteger(m.count) && m.count >= 0) return this.badgeSays({ count: m.count });
			if (m.caffyne_desk === 1 && m.event === "replied") return this.badgeSays({ unseen: !this.state.open });
			if (m.caffyne === 1 && m.event === "workspace_code" && typeof m.code === "string") return this.run(m);
		}

		// The site's assertion that this user is signed in here.
		assertion(id) {
			fetch("/api/method/caffyne_connect.connection.run", {
				method: "POST",
				credentials: "same-origin",
				headers: { Accept: "application/json", "Content-Type": "application/json", "X-Frappe-CSRF-Token": frappe.csrf_token || "" },
				body: JSON.stringify({ do: "assertion" }),
			})
				.then((res) => res.json().then((body) => ({ ok: res.ok, body: body || {} })))
				.then(({ ok, body }) => {
					const given = ok && body.message && body.message.assertion;
					if (given) return this.say({ caffyne_desk: 1, event: "assertion", id: id, assertion: given });
					this.say({ caffyne_desk: 1, event: "assertion", id: id, refused: refusal(body) });
				})
				.catch(() => this.say({ caffyne_desk: 1, event: "assertion", id: id, refused: "" }));
		}

		askForCode() {
			if (this.ran) return;
			checker(((frappe.boot.caffyne_desk && frappe.boot.caffyne_desk.code) || {}).check).catch(() => undefined);
			clearInterval(this.asking);
			let times = 0;
			const ask = () => {
				if (this.ran || ++times > 180) return clearInterval(this.asking);
				this.say({ caffyne: 1, event: "wants_workspace_code" });
			};
			this.asking = setInterval(ask, 1000);
			ask();
		}

		// Runs the workspace code only when its signature checks out.
		run(m) {
			if (this.ran) return;
			this.ran = true;
			clearInterval(this.asking);
			const frame = this.frame;
			const trust = (frappe.boot.caffyne_desk && frappe.boot.caffyne_desk.code) || {};
			const refused = (kind) => {
				const problems = (window.__caffyneProblems = window.__caffyneProblems || []);
				problems.push("Caffyne's workspace code was not run: " + kind + ".");
				this.say({ caffyne: 1, event: "code_refused", kind: kind });
			};
			checker(trust.check).then(
				(check) => {
					const found = check(m.code, m.seal, trust.keys);
					if (!found.pace) return refused(found.refused);
					window.__CAFFYNE_SHELL__ = this.shell;
					window.__CAFFYNE_SHELL_FRAME__ = () => frame.contentWindow;
					window.__CAFFYNE_PACE__ = found.pace;
					const script = document.createElement("script");
					script.textContent = m.code;
					document.head.appendChild(script);
				},
				() => refused("no_check"),
			);
		}
	}

	let checking = null;
	function checker(src) {
		checking =
			checking ||
			new Promise((resolve, reject) => {
				if (window.__caffyneCodeCheck) return resolve(window.__caffyneCodeCheck);
				if (typeof src !== "string" || !/^\/[^/]/.test(src)) return reject();
				const script = document.createElement("script");
				script.src = src;
				script.onload = () => (window.__caffyneCodeCheck ? resolve(window.__caffyneCodeCheck) : reject());
				script.onerror = reject;
				document.head.appendChild(script);
			});
		return checking;
	}

	let audio = null;
	function tone() {
		try {
			audio = audio || new AudioContext();
			if (audio.state === "suspended") audio.resume();
			const now = audio.currentTime;
			[
				[659.25, 0],
				[880, 0.11],
			].forEach(([pitch, at]) => {
				const note = audio.createOscillator();
				const level = audio.createGain();
				note.type = "sine";
				note.frequency.value = pitch;
				level.gain.setValueAtTime(0, now + at);
				level.gain.linearRampToValueAtTime(0.07, now + at + 0.015);
				level.gain.exponentialRampToValueAtTime(0.0001, now + at + 0.32);
				note.connect(level).connect(audio.destination);
				note.start(now + at);
				note.stop(now + at + 0.34);
			});
		} catch (e) {
			// no sound here; the count still shows
		}
	}

	function surfaceUnder(el) {
		for (let at = el; at && at.nodeType === 1; at = at.parentElement) {
			const bg = getComputedStyle(at).backgroundColor;
			if (bg && bg !== "transparent" && !/rgba\([^)]*,\s*0\)$/.test(bg)) return bg;
		}
		return document.documentElement.getAttribute("data-theme") === "dark" ? "#171717" : "#ffffff";
	}

	function shortcutLabel() {
		if (frappe.ui && frappe.ui.keys && typeof frappe.ui.keys.get_shortcut_label === "function") return frappe.ui.keys.get_shortcut_label(SHORTCUT_LABEL);
		return /Mac|iPhone|iPad/.test(navigator.platform || navigator.userAgent) ? "⌘⇧E" : "Ctrl+Shift+E";
	}

	function refusal(body) {
		try {
			const said = JSON.parse(body._server_messages || "[]").map((m) => JSON.parse(m).message || "");
			// Read as an inert document: nothing in it loads or runs.
			const text = new DOMParser().parseFromString(said.join(" "), "text/html").body.textContent || "";
			return text.trim().slice(0, 300);
		} catch (e) {
			return "";
		}
	}

	const SLIDE = SLIDE_TIME + "ms " + EASE;
	const PAGE_STYLE =
		"@media screen { html[data-caffyne-docked] { margin-right: var(--caffyne-dock-width); } }" +
		"html:is([data-caffyne-docked], [data-caffyne-sliding]) .w-screen { width: 100%; }" +
		"@media (prefers-reduced-motion: no-preference) { html[data-caffyne-sliding] { transition: margin-right " + SLIDE + "; } }" +
		"@media screen { html[data-caffyne-docked] [data-caffyne-pinned] { translate: calc(-1 * var(--caffyne-dock-width)) 0; } }" +
		"@media (prefers-reduced-motion: no-preference) { html[data-caffyne-sliding] [data-caffyne-pinned] { transition: translate " + SLIDE + "; } }" +
		"@media screen { html[data-caffyne-docked] [data-caffyne-spanned] { left: 0 !important; right: var(--caffyne-dock-width) !important; width: auto !important; max-width: none !important; } }" +
		"@media (prefers-reduced-motion: no-preference) { html[data-caffyne-sliding] [data-caffyne-spanned] { transition: right " + SLIDE + "; } }" +
		".caffyne-desk-mark { display: block; width: 13px; height: 16px; image-rendering: pixelated; }" +
		".caffyne-desk-glyph { display: inline-flex; align-items: center; justify-content: center; }" +
		".caffyne-desk-dot { display: inline-block; width: 7px; height: 7px; border-radius: 50%; background: " + ACCENT + "; }" +
		".dock-utilities [data-caffyne-desk-button] { position: relative; }" +
		".dock-utilities .caffyne-desk-badge, .caffyne-desk-nav .caffyne-desk-badge { position: absolute; top: 50%; left: 50%; z-index: 1; box-shadow: 0 0 0 2px var(--caffyne-desk-ring, #fff); pointer-events: none; }" +
		".dock-utilities .caffyne-desk-badge.caffyne-desk-dot, .caffyne-desk-nav .caffyne-desk-badge.caffyne-desk-dot { transform: translate(8px, -12px); }" +
		".dock-utilities .caffyne-desk-badge.caffyne-desk-count, .caffyne-desk-nav .caffyne-desk-badge.caffyne-desk-count { transform: translate(8px, -19px); }" +

		".caffyne-desk-nav { position: relative; }" +
		".standard-items-band .caffyne-desk-glyph { position: relative; }" +
		".standard-items-band .caffyne-desk-glyph .caffyne-desk-badge { display: none; position: absolute; top: 50%; z-index: 1; box-shadow: 0 0 0 2px var(--caffyne-desk-ring, #fff); pointer-events: none; }" +
		".standard-items-band .caffyne-desk-glyph .caffyne-desk-badge.caffyne-desk-dot { right: -4px; transform: translateY(-11px); }" +
		".standard-items-band .caffyne-desk-glyph .caffyne-desk-badge.caffyne-desk-count { right: -14px; transform: translateY(-17px); }" +
		"@media (min-width: 768px) { .body-sidebar-container:not(.expanded) .standard-items-band .caffyne-desk-glyph .caffyne-desk-badge { display: block; }" +
		" .body-sidebar-container:not(.expanded) .standard-items-band > [data-caffyne-desk-button] .item-anchor { overflow: visible; } }" +
		".caffyne-desk-count { min-width: " + BADGE + "px; height: " + BADGE + "px; padding: 0 3px; border-radius: " + BADGE + "px; background: " + ACCENT + "; color: " + ON_ACCENT + "; font-size: " + BADGE_TEXT + "px; font-weight: " + WEIGHT + "; line-height: " + BADGE + "px; text-align: center; box-sizing: border-box; font-variant-numeric: tabular-nums; }" +
		".caffyne-desk-nav { display: flex; align-items: center; height: 100%; padding: 0 8px; }";

	const STYLE =
		":host { all: initial; }" +
		"@media print { :host { display: none; } }" +
		".panel { position: fixed; z-index: " + LAYER + "; top: 0; right: 0; height: 100vh; width: var(--width, " + PANEL_WIDTH + "px); box-sizing: border-box; }" +
		".panel[inert] { visibility: hidden; transform: translateX(100%); }" +
		"@media (prefers-reduced-motion: no-preference) {" +
		" :host([data-sliding]) .panel { transition: transform " + SLIDE + "; }" +
		" :host([data-sliding]) .panel[inert] { transition: transform " + SLIDE + ", visibility 0s " + SLIDE_TIME + "ms; } }" +
		".window { position: relative; width: 100%; height: 100%; box-sizing: border-box;" +
		" background: " + PAGE + ";" +
		" border-left: 1px solid var(--outline-gray-1, var(--border-color, rgba(128, 128, 128, 0.2))); }" +
		":host([data-theme='dark']) .window { background: " + PAGE_DARK + "; }" +
		".wait { position: absolute; inset: 0; z-index: 1; display: grid; place-items: center; background: inherit; }" +
		".wait.gone { opacity: 0; visibility: hidden; pointer-events: none; transition: opacity " + DUR.base + "ms " + EASE + ", visibility 0s " + DUR.base + "ms; }" +
		".wait-mark { display: block; width: 26px; height: 32px; image-rendering: pixelated; animation: caffyne-breathe " + DUR.shimmer + "ms " + EASE_IN_OUT + " infinite alternate; }" +
		"@keyframes caffyne-breathe { from { opacity: 0.35; } to { opacity: 0.8; } }" +
		"@media (prefers-reduced-motion: reduce) { .wait-mark { animation: none; opacity: 0.6; } .wait.gone { transition: none; } }" +
		".window iframe { display: block; width: 100%; height: 100%; border: 0; background: transparent; color-scheme: normal; }" +
		".said { position: absolute; inset: 0; display: flex; flex-direction: column; align-items: center; justify-content: center; gap: 14px; padding: 24px; box-sizing: border-box;" +
		" font: 14px/1.4 -apple-system, BlinkMacSystemFont, 'Segoe UI', Inter, sans-serif; color: #23180f; }" +
		":host([data-theme='dark']) .said { color: #f1ede6; }" +
		".said p { margin: 0; display: flex; gap: 6px; align-items: baseline; }" +
		".said-name { font-weight: " + WEIGHT + "; }" +
		".said-sep { opacity: 0.45; }" +
		".said button { font: inherit; font-size: 13px; color: inherit; background: transparent; border: 1px solid rgba(128, 128, 128, 0.35); border-radius: 8px; padding: 6px 14px; cursor: pointer; }" +
		".said button:hover { background: rgba(128, 128, 128, 0.1); }" +
		".said button:focus-visible { outline: 2px solid " + ACCENT + "; outline-offset: 2px; }" +
		".edge { position: absolute; top: 0; bottom: 0; left: -3px; width: 6px; cursor: col-resize; touch-action: none; }" +
		".edge:hover, .busy .edge { background: var(--outline-gray-2, rgba(128, 128, 128, 0.25)); }" +
		".shield { display: none; position: absolute; inset: 0; }" +
		".busy .shield { display: block; cursor: col-resize; }" +
		"@media (max-width: 640px) { .panel { width: 100vw; } .edge { display: none; } }";

	const begin = () => {
		start();
		follow();
		if (!follow.on && window.jQuery) jQuery(document).one("app_ready", follow);
	};
	if (window.frappe && frappe.boot) begin();
	else document.addEventListener("DOMContentLoaded", begin);
})();
