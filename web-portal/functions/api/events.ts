import { isAuthorized, jsonResponse, unauthorizedResponse, withCorsHeaders, type Env } from "./_lib/auth";
import { hasDriveConfig, listEvents } from "./_lib/gdrive";

export const onRequestOptions: PagesFunction<Env> = async () => {
  return new Response(null, { status: 204, headers: withCorsHeaders() });
};

export const onRequestGet: PagesFunction<Env> = async ({ request, env }) => {
  if (!isAuthorized(request, env)) return unauthorizedResponse();
  if (!hasDriveConfig(env)) {
    return jsonResponse({ events: [], configured: false });
  }
  try {
    const events = await listEvents(env);
    return jsonResponse({ events, configured: true });
  } catch (err) {
    return jsonResponse({ error: err instanceof Error ? err.message : "Failed to list events" }, 500);
  }
};
