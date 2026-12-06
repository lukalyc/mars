import { isAuthorized, jsonResponse, serverErrorResponse, unauthorizedResponse, withSecurityHeaders, type Env } from "../_lib/auth";
import { hasDriveConfig, listAllWpilogPaths } from "../_lib/gdrive";

export const onRequestOptions: PagesFunction<Env> = async () => {
  return new Response(null, { status: 204, headers: withSecurityHeaders() });
};

export const onRequestGet: PagesFunction<Env> = async ({ request, env }) => {
  if (!(await isAuthorized(request, env))) return unauthorizedResponse();
  if (!hasDriveConfig(env)) return jsonResponse([]);

  const folder = new URL(request.url).searchParams.get("folder")?.trim() || undefined;
  try {
    const paths = await listAllWpilogPaths(env, folder);
    return jsonResponse(paths);
  } catch (err) {
    return serverErrorResponse(err, "Failed to list logs");
  }
};
