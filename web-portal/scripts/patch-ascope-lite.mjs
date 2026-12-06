const PATCH_MARKER = "/* TEAM118_PORTAL_PATCHED */";

/**
 * Patch Mechanical-Advantage/AdvantageScope's `src/main/lite/main.ts` so it:
 * 1. Works cleanly on mobile/small viewports inside an embedded portal frame
 * 2. Routes log listing/fetching to `/api/logs`
 * 3. Supports `?log=<path>` query param and `window.postMessage({ type: "open-log", file })`
 */
export function patchLiteMainTs(source) {
  if (source.includes(PATCH_MARKER)) {
    return source;
  }

  let out = `${PATCH_MARKER}\n${source}`;

  // 1. Suppress blocking mobile & small-viewport overlays so mobile/tablet portal users can view logs
  out = out.replace(
    /TOO_SMALL_WARNING\.hidden\s*=\s*[^;]+;/g,
    "TOO_SMALL_WARNING.hidden = true;"
  );
  out = out.replace(
    /MOBILE_WARNING\.hidden\s*=\s*[\s\S]*?;/,
    "MOBILE_WARNING.hidden = true;"
  );

  // 2. Route AdvantageScope Lite log API fetches to `/api/logs`
  out = out.replace(
    /fetch\(`logs\?folder=\$\{encodeURIComponent\(path\)\}`\)/g,
    "fetch(`/api/logs?folder=${encodeURIComponent(path)}`)"
  );
  out = out.replace(
    /fetch\(`logs\/\$\{encodeURIComponent\(path\)\}\?folder=\$\{encodeURIComponent\(prefs\.remotePath\)\}`\)/g,
    'fetch(`/api/logs/${path.split("/").map(encodeURIComponent).join("/")}?folder=${encodeURIComponent(prefs.remotePath)}`)'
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
  });`;

  out = out.replace(hookNeedle, portalHook);
  return out;
}
