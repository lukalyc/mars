import { isAuthorized, jsonResponse, serverErrorResponse, unauthorizedResponse, withSecurityHeaders, type Env } from "./_lib/auth";
import { hasControlChars, hasDriveConfig, isSafePathSegment, listMatchesForEvent } from "./_lib/gdrive";

export const onRequestOptions: PagesFunction<Env> = async () => {
  return new Response(null, { status: 204, headers: withSecurityHeaders() });
};

export const onRequestGet: PagesFunction<Env> = async ({ request, env }) => {
  if (!(await isAuthorized(request, env))) return unauthorizedResponse();
  const url = new URL(request.url);
  const rawEvent = url.searchParams.get("event");
  if (rawEvent === null) {
    return jsonResponse({ error: "Missing required ?event= parameter" }, 400);
  }
  if (hasControlChars(rawEvent)) {
    return jsonResponse({ error: "Invalid ?event= parameter" }, 400);
  }
  const eventDir = rawEvent.trim();
  if (!eventDir) {
    return jsonResponse({ error: "Missing required ?event= parameter" }, 400);
  }
  if (!isSafePathSegment(eventDir)) {
    return jsonResponse({ error: "Invalid ?event= parameter" }, 400);
  }
  if (!hasDriveConfig(env)) {
    return jsonResponse({ matches: [], configured: false });
  }
  const refresh = url.searchParams.get("refresh") === "1";
  try {
    const matches = await listMatchesForEvent(env, eventDir, { refresh });
    return jsonResponse({ event: eventDir, matches });
  } catch (err) {
    return serverErrorResponse(err, "Failed to list matches");
  }
};
