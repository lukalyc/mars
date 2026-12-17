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

// 1. Happy path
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
assert.ok(patched.includes('type: "ascope-ready"'), "Should notify parent frame when AdvantageScope Lite is ready");

// 2. Verify idempotency
const patchedTwice = patchLiteMainTs(patched);
assert.equal(patchedTwice, patched, "patchLiteMainTs must be idempotent");

// 3. Multi-occurrence MOBILE_WARNING test (/g flag)
const multiMobileSample = `${sampleMainTs}
function onResize() {
  MOBILE_WARNING.hidden = window.innerWidth > 500;
  MOBILE_WARNING.hidden =
    navigator.maxTouchPoints === 0;
}
`;
const patchedMulti = patchLiteMainTs(multiMobileSample);
const mobileMatches = patchedMulti.match(/MOBILE_WARNING\.hidden\s*=\s*true;/g) ?? [];
assert.equal(mobileMatches.length, 3, "Should replace ALL occurrences of MOBILE_WARNING.hidden");
assert.ok(!patchedMulti.includes("window.innerWidth > 500"), "Second MOBILE_WARNING assignment must be replaced");
assert.ok(!patchedMulti.includes("navigator.maxTouchPoints === 0"), "Third MOBILE_WARNING assignment must be replaced");

// 4. Negative tests: every single required replacement must throw if unmatched
const negativeCases = [
  {
    name: "missing TOO_SMALL_WARNING.hidden",
    mutator: (src) => src.replace(/TOO_SMALL_WARNING\.hidden\s*=\s*[^;]+;/, "// removed too small warning"),
  },
  {
    name: "missing MOBILE_WARNING.hidden",
    mutator: (src) => src.replace(/MOBILE_WARNING\.hidden\s*=\s*[\s\S]*?;/, "// removed mobile warning"),
  },
  {
    name: "missing logs list fetch",
    mutator: (src) => src.replace("fetch(`logs?folder=${encodeURIComponent(path)}`)", "fetch('/other')"),
  },
  {
    name: "missing log file fetch",
    mutator: (src) =>
      src.replace(
        "fetch(`logs/${encodeURIComponent(path)}?folder=${encodeURIComponent(prefs.remotePath)}`)",
        "fetch('/other-file')"
      ),
  },
  {
    name: "missing show-when-ready hook",
    mutator: (src) => src.replace('sendMessage(hubPort, "show-when-ready");', "// removed hook"),
  },
];

for (const tc of negativeCases) {
  const broken = tc.mutator(sampleMainTs);
  assert.notEqual(broken, sampleMainTs, `Test setup error: mutator for '${tc.name}' did not modify sample`);
  assert.throws(
    () => patchLiteMainTs(broken),
    Error,
    `patchLiteMainTs MUST throw an Error for ${tc.name}`
  );
}

// 5. Broken/partially-patched files that already carry PATCH_MARKER must also throw
const brokenMarkedCases = [
  {
    name: "marked file missing ascope-ready",
    src: patched.replace('type: "ascope-ready"', 'type: "other"'),
  },
  {
    name: "marked file missing /api/logs?folder=",
    src: patched.replace("fetch(`/api/logs?folder=${encodeURIComponent(path)}`)", "fetch(`logs?folder=${encodeURIComponent(path)}`)"),
  },
  {
    name: "marked file missing /api/logs/ file fetch",
    src: patched.replace(
      'fetch(`/api/logs/${path.split("/").map(encodeURIComponent).join("/")}?folder=${encodeURIComponent(prefs.remotePath)}`)',
      "fetch(`logs/${encodeURIComponent(path)}`)"
    ),
  },
  {
    name: "marked file with leftover unpatched MOBILE_WARNING",
    src: `${patched}\nMOBILE_WARNING.hidden = window.innerWidth > 500;\n`,
  },
];

for (const tc of brokenMarkedCases) {
  assert.throws(
    () => patchLiteMainTs(tc.src),
    Error,
    `patchLiteMainTs MUST throw an Error for ${tc.name}`
  );
}

console.log("patch-ascope-lite tests passed!");
