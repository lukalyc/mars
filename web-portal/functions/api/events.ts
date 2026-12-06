import { isAuthorized, jsonResponse, serverErrorResponse, unauthorizedResponse, withSecurityHeaders, type Env } from "./_lib/auth";
import { hasDriveConfig, listEvents } from "./_lib/gdrive";

export const onRequestOptions: PagesFunction<Env> = async () => {
  return new Response(null, { status: 204, headers: withSecurityHeaders() });
};

export const onRequestGet: PagesFunction<Env> = async ({ request, env }) => {
  if (!(await isAuthorized(request, env))) return unauthorizedResponse();
  if (!hasDriveConfig(env)) {
    return jsonResponse({ events: [], configured: false });
  }
  try {
    const events = await listEvents(env);
    return jsonResponse({ events, configured: true });
  } catch (err) {
    return serverErrorResponse(err, "Failed to list events");
  }
};
