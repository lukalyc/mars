import { isAuthorized, jsonResponse, serverErrorResponse, unauthorizedResponse, withSecurityHeaders, type Env } from "../_lib/auth";
import { hasControlChars, hasDriveConfig, isSafePathSegment, listAllWpilogPaths } from "../_lib/gdrive";

export const onRequestOptions: PagesFunction<Env> = async () => {
  return new Response(null, { status: 204, headers: withSecurityHeaders() });
};

export const onRequestGet: PagesFunction<Env> = async ({ request, env }) => {
  if (!(await isAuthorized(request, env))) return unauthorizedResponse();

  const rawFolder = new URL(request.url).searchParams.get("folder");
  let folder: string | undefined;
  if (rawFolder !== null && rawFolder !== "") {
    if (hasControlChars(rawFolder)) {
      return jsonResponse({ error: "Invalid ?folder= parameter" }, 400);
    }
    const trimmed = rawFolder.trim();
    if (!isSafePathSegment(trimmed)) {
      return jsonResponse({ error: "Invalid ?folder= parameter" }, 400);
    }
    folder = trimmed;
  }

  if (!hasDriveConfig(env)) return jsonResponse([]);

  try {
    const paths = await listAllWpilogPaths(env, folder);
    return jsonResponse(paths);
  } catch (err) {
    return serverErrorResponse(err, "Failed to list logs");
  }
};
