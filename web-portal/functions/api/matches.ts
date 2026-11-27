import { isAuthorized, jsonResponse, unauthorizedResponse, withCorsHeaders, type Env } from "./_lib/auth";
import { hasDriveConfig, listMatchesForEvent } from "./_lib/gdrive";

export const onRequestOptions: PagesFunction<Env> = async () => {
  return new Response(null, { status: 204, headers: withCorsHeaders() });
};

export const onRequestGet: PagesFunction<Env> = async ({ request, env }) => {
  if (!isAuthorized(request, env)) return unauthorizedResponse();
  if (!hasDriveConfig(env)) {
    return jsonResponse({ matches: [], configured: false });
  }
  const eventDir = new URL(request.url).searchParams.get("event")?.trim();
  if (!eventDir) {
    return jsonResponse({ error: "Missing required ?event= parameter" }, 400);
  }
  try {
    const matches = await listMatchesForEvent(env, eventDir);
    return jsonResponse({ event: eventDir, matches });
  } catch (err) {
    return jsonResponse({ error: err instanceof Error ? err.message : "Failed to list matches" }, 500);
  }
};
