// Checks Caffyne's signature on the workspace code before it runs. Built into
// ../caffyne_connect/public/js/code-check.js (npm run build).
import { hashes, verify } from "@noble/ed25519";
import { sha512 } from "@noble/hashes/sha2.js";

hashes.sha512 = sha512;

const encoder = new TextEncoder();
function bytes(b64url) {
	const plain = String(b64url).replace(/-/g, "+").replace(/_/g, "/");
	const raw = atob(plain + "===".slice((plain.length + 3) % 4));
	const out = new Uint8Array(raw.length);
	for (let i = 0; i < raw.length; i++) out[i] = raw.charCodeAt(i);
	return out;
}

// Returns {pace} when the code may run, else {refused: unsealed | unknown_key | altered | expired}.
function check(code, seal, trusted) {
	const parts = typeof seal === "string" ? seal.split(".") : [];
	if (typeof code !== "string" || parts.length !== 3 || parts[0] !== "v1") return { refused: "unsealed" };
	let said;
	try {
		said = JSON.parse(new TextDecoder().decode(bytes(parts[1])));
	} catch (e) {
		return { refused: "unsealed" };
	}
	if (!said || typeof said.key !== "string" || (trusted || []).indexOf(said.key) === -1) return { refused: "unknown_key" };
	const head = encoder.encode("v1." + parts[1] + "\n");
	const body = encoder.encode(code);
	const message = new Uint8Array(head.length + body.length);
	message.set(head, 0);
	message.set(body, head.length);
	let good = false;
	try {
		good = verify(bytes(parts[2]), message, bytes(said.key), { zip215: false });
	} catch (e) {
		good = false;
	}
	if (!good) return { refused: "altered" };
	if (!(Number(said.until) > Date.now() / 1000)) return { refused: "expired" };
	return { pace: said.pace && typeof said.pace === "object" ? said.pace : {} };
}

if (!("__caffyneCodeCheck" in window)) Object.defineProperty(window, "__caffyneCodeCheck", { value: check, writable: false, configurable: false });
