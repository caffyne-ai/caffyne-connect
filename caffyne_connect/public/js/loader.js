// Caffyne Connect's page loader: inside Caffyne's frame, it runs the workspace code Caffyne's page hands it, once its
// signature checks out.
(function () {
	"use strict";
	if (window.parent === window || window.__caffyneLoader) return;
	window.__caffyneLoader = true;
	// Writes the user_id cookie when the page cannot read it.
	try {
		var boot = window.frappe && window.frappe.boot;
		var user = boot && boot.user && boot.user.name;
		if (user && user !== "Guest" && !/(?:^|;\s*)user_id=/.test(document.cookie)) {
			document.cookie = "user_id=" + encodeURIComponent(user) + "; Path=/; Secure; SameSite=None; Partitioned";
		}
	} catch (x) { /* never interfere with the page */ }
	// A session ends when the site's answer says so, never because the page cannot read its cookie.
	try {
		var request = window.frappe && window.frappe.request;
		if (request && typeof request.is_session_expired === "function") {
			request.is_session_expired = function (answer) { return !!(answer && answer.session_expired); };
		}
	} catch (x) { /* never interfere with the page */ }
	// The latest few errors the page reports while it loads.
	var problems = (window.__caffyneProblems = []);
	function note(said) {
		var t = String(said || "").replace(/\s+/g, " ").trim().slice(0, 300);
		if (!t || problems.indexOf(t) !== -1) return;
		problems.push(t);
		if (problems.length > 12) problems.shift();
	}
	function worded(a) { return a && a.message ? String(a.message) : typeof a === "string" ? a : ""; }
	window.addEventListener("error", function (e) { note(e && (e.message || worded(e.error))); }, true);
	window.addEventListener("unhandledrejection", function (e) { note(worded(e && e.reason)); });
	var logged = console.error;
	console.error = function () {
		try { note(Array.prototype.map.call(arguments, worded).filter(Boolean).join(" ")); } catch (x) { /* never interfere with the page */ }
		return logged.apply(console, arguments);
	};
	function checker(src) {
		return new Promise(function (resolve, reject) {
			if (window.__caffyneCodeCheck) return resolve(window.__caffyneCodeCheck);
			if (typeof src !== "string" || !/^\/[^/]/.test(src)) return reject();
			var script = document.createElement("script");
			script.src = src;
			script.onload = function () { return window.__caffyneCodeCheck ? resolve(window.__caffyneCodeCheck) : reject(); };
			script.onerror = reject;
			document.head.appendChild(script);
		});
	}
	// A page framed by another page of this site gets the verified code from it.
	var framedBySite = false;
	try { framedBySite = window.parent.location.origin === window.location.origin; } catch (x) { framedBySite = false; }
	if (framedBySite) return;
	fetch("/api/method/caffyne_connect.api.config", { credentials: "same-origin" })
		.then(function (res) { return res.ok ? res.json() : null; })
		.then(function (body) {
			var said = (body && body.message) || {};
			var shell = said.shell;
			var trust = said.code;
			if (!shell || !trust) return;
			var asking = 0;
			var checking = checker(trust.check);
			// Only from Caffyne's origin and the enclosing window.
			function given(e) {
				if (e.origin !== shell || e.source !== window.parent) return;
				var m = e.data;
				if (!m || m.caffyne !== 1 || m.event !== "workspace_code" || typeof m.code !== "string") return;
				window.removeEventListener("message", given);
				clearInterval(asking);
				// A refusal is told to Caffyne's page by its kind.
				function refused(kind) {
					note("Caffyne's workspace code was not run: " + kind + ".");
					window.parent.postMessage({ caffyne: 1, event: "code_refused", kind: kind }, shell);
				}
				checking.then(function (check) {
					var found = check(m.code, m.seal, trust.keys);
					if (!found.pace) return refused(found.refused);
					window.__CAFFYNE_SHELL__ = shell;
					window.__CAFFYNE_PACE__ = found.pace;
					var script = document.createElement("script");
					script.textContent = m.code;
					document.head.appendChild(script);
				}, function () { refused("no_check"); });
			}
			window.addEventListener("message", given);
			// Asks once a second until the enclosing page answers (at most 60 times).
			var times = 0;
			function ask() {
				if (++times > 60) return clearInterval(asking);
				window.parent.postMessage({ caffyne: 1, event: "wants_workspace_code" }, shell);
			}
			asking = setInterval(ask, 1000);
			ask();
		})
		.catch(function () { /* not connected: the page works as usual */ });
})();
