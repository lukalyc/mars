import { isAuthorized, serverErrorResponse, unauthorizedResponse, withSecurityHeaders, type Env } from "../_lib/auth";
import { streamDriveFileByPath } from "../_lib/gdrive";

export const onRequestOptions: PagesFunction<Env> = async () => {
  return new Response(null, { status: 204, headers: withSecurityHeaders() });
};

export const onRequestGet: PagesFunction<Env> = async ({ request, env, params }) => {
  if (!(await isAuthorized(request, env))) return unauthorizedResponse();
  const raw = params.path;
  let segments: string[];
  try {
    segments = Array.isArray(raw) ? raw.map(decodeURIComponent) : [decodeURIComponent(String(raw ?? ""))];
  } catch {
    return new Response("Malformed media path", { status: 400, headers: withSecurityHeaders() });
  }
  if (segments.length === 0 || !segments[0]) {
    return new Response("Missing media path", { status: 400, headers: withSecurityHeaders() });
  }
  try {
    return await streamDriveFileByPath(env, segments, request);
  } catch (err) {
    return serverErrorResponse(err, "Failed to load file");
  }
};
