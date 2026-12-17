const PATCH_MARKER = "/* TEAM118_PORTAL_PATCHED */";

function replaceRequired(input, pattern, replacement, description) {
  let matches = 0;
  const output = input.replace(pattern, () => {
    matches += 1;
    return replacement;
  });
  if (matches === 0) {
    throw new Error(`Expected AdvantageScope Lite pattern not found: ${description}`);
  }
  return output;
}

function assertPatchedInvariants(source) {
  const requiredSnippets = [
    "TOO_SMALL_WARNING.hidden = true;",
    "MOBILE_WARNING.hidden = true;",
    "fetch(`/api/logs?folder=${encodeURIComponent(path)}`)",
    'fetch(`/api/logs/${path.split("/").map(encodeURIComponent).join("/")}?folder=${encodeURIComponent(prefs.remotePath)}`)',
    'type: "ascope-ready"',
    'event.data.type === "open-log"',
  ];
  for (const snippet of requiredSnippets) {
    if (!source.includes(snippet)) {
      throw new Error(`Existing ${PATCH_MARKER} file is missing required patch snippet: ${snippet}`);
    }
  }
  for (const m of source.matchAll(/MOBILE_WARNING\.hidden\s*=\s*([^;]+);/g)) {
    if (m[1].trim() !== "true") {
      throw new Error(`Existing ${PATCH_MARKER} file still contains an unpatched MOBILE_WARNING.hidden assignment`);
    }
  }
  for (const m of source.matchAll(/TOO_SMALL_WARNING\.hidden\s*=\s*([^;]+);/g)) {
    if (m[1].trim() !== "true") {
      throw new Error(`Existing ${PATCH_MARKER} file still contains an unpatched TOO_SMALL_WARNING.hidden assignment`);
    }
  }
}

/**
 * Patch Mechanical-Advantage/AdvantageScope's `src/main/lite/main.ts` so it:
 * 1. Works cleanly on mobile/small viewports inside an embedded portal frame
 * 2. Routes log listing/fetching to `/api/logs`
 * 3. Supports `?log=<path>` query param and `window.postMessage({ type: "open-log", file })`
 */
export function patchLiteMainTs(source) {
  if (source.includes(PATCH_MARKER)) {
    assertPatchedInvariants(source);
    return source;
  }

  let out = `${PATCH_MARKER}\n${source}`;

  // 1. Suppress blocking mobile & small-viewport overlays so mobile/tablet portal users can view logs
  out = replaceRequired(
    out,
    /TOO_SMALL_WARNING\.hidden\s*=\s*[^;]+;/g,
    "TOO_SMALL_WARNING.hidden = true;",
    "TOO_SMALL_WARNING.hidden assignment"
  );
  out = replaceRequired(
    out,
    /MOBILE_WARNING\.hidden\s*=\s*[\s\S]*?;/g,
    "MOBILE_WARNING.hidden = true;",
    "MOBILE_WARNING.hidden assignment"
  );

  // 2. Route AdvantageScope Lite log API fetches to `/api/logs`
  out = replaceRequired(
    out,
    /fetch\(`logs\?folder=\$\{encodeURIComponent\(path\)\}`\)/g,
    "fetch(`/api/logs?folder=${encodeURIComponent(path)}`)",
    "logs list fetch endpoint"
  );
  out = replaceRequired(
    out,
    /fetch\(`logs\/\$\{encodeURIComponent\(path\)\}\?folder=\$\{encodeURIComponent\(prefs\.remotePath\)\}`\)/g,
    'fetch(`/api/logs/${path.split("/").map(encodeURIComponent).join("/")}?folder=${encodeURIComponent(prefs.remotePath)}`)',
    "log file fetch endpoint"
  );

  // 3. Auto-open ?log=... and listen for postMessage({ type: "open-log", file }) after initHub sends show-when-ready
  const hookNeedle = 'sendMessage(hubPort, "show-when-ready");';
  if (!out.includes(hookNeedle)) {
    throw new Error(`Expected hook needle not found in src/main/lite/main.ts: ${hookNeedle}`);
  }

  const portalHook = `${hookNeedle}
  const initialPortalLog = new URLSearchParams(window.location.search).get("log");
  if (initialPortalLog) {
    sendMessage(hubPort, "open-files", { files: [initialPortalLog], merge: false });
  }
  window.addEventListener("message", (event) => {
    // Only the portal page that embeds this frame (same origin) may open logs
    if (event.origin !== window.location.origin) return;
    if (event.data && event.data.type === "open-log" && typeof event.data.file === "string") {
      sendMessage(hubPort, "open-files", { files: [event.data.file], merge: false });
    }
  });
  if (window.parent && window.parent !== window) {
    window.parent.postMessage({ type: "ascope-ready" }, window.location.origin);
  }`;

  out = out.replace(hookNeedle, () => portalHook);
  return out;
}
