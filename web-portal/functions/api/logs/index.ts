import { isAuthorized, jsonResponse, unauthorizedResponse, withCorsHeaders, type Env } from "../_lib/auth";
import { hasDriveConfig, listAllWpilogPaths } from "../_lib/gdrive";

export const onRequestOptions: PagesFunction<Env> = async () => {
  return new Response(null, { status: 204, headers: withCorsHeaders() });
};

export const onRequestGet: PagesFunction<Env> = async ({ request, env }) => {
  if (!isAuthorized(request, env)) return unauthorizedResponse();
  if (!hasDriveConfig(env)) return jsonResponse([]);

  const folder = new URL(request.url).searchParams.get("folder")?.trim() || undefined;
  try {
    const paths = await listAllWpilogPaths(env, folder);
    return jsonResponse(paths);
  } catch (err) {
    return jsonResponse({ error: err instanceof Error ? err.message : "Failed to list logs" }, 500);
  }
};
