import assert from "node:assert/strict";
import { patchLiteMainTs } from "./patch-ascope-lite.mjs";

const sampleMainTs = `
async function openDownload() {
  const response = await fetch(\`logs?folder=\${encodeURIComponent(path)}\`);
}
async function initHub() {
  sendMessage(hubPort, "show-when-ready");
}
async function handleHubMessage(message) {
  let response = await fetch(\`logs/\${encodeURIComponent(path)}?folder=\${encodeURIComponent(prefs.remotePath)}\`);
}
window.addEventListener("load", () => {
  const updateTooSmallWarning = () => {
    TOO_SMALL_WARNING.hidden = window.innerWidth > 800;
    const userAgent = navigator.userAgent.toLowerCase();
    MOBILE_WARNING.hidden =
      !userAgent.includes("iphone") && !userAgent.includes("android") && !userAgent.includes("mobile");
  };
});
`;

const patched = patchLiteMainTs(sampleMainTs);

assert.ok(patched.includes("TEAM118_PORTAL_PATCHED"), "Should add marker");
assert.ok(patched.includes("TOO_SMALL_WARNING.hidden = true;"), "Should suppress small warning");
assert.ok(patched.includes("MOBILE_WARNING.hidden = true;"), "Should suppress mobile warning");
assert.ok(
  patched.includes("fetch(`/api/logs?folder=${encodeURIComponent(path)}`)"),
  "Should rewrite logs list endpoint to /api/logs"
);
assert.ok(
  patched.includes('fetch(`/api/logs/${path.split("/").map(encodeURIComponent).join("/")}?folder=${encodeURIComponent(prefs.remotePath)}`)'),
  "Should rewrite log file fetch endpoint while preserving slashes"
);
assert.ok(patched.includes('new URLSearchParams(window.location.search).get("log")'), "Should inject ?log= auto-loader");
assert.ok(patched.includes('event.data.type === "open-log"'), "Should inject postMessage handler");
assert.ok(patched.includes("event.origin !== window.location.origin"), "postMessage handler must check origin");

// Verify idempotency
const patchedTwice = patchLiteMainTs(patched);
assert.equal(patchedTwice, patched, "patchLiteMainTs must be idempotent");

console.log("patch-ascope-lite tests passed!");
