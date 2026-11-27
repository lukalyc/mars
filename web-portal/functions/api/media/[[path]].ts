import { isAuthorized, unauthorizedResponse, withCorsHeaders, type Env } from "../_lib/auth";
import { streamDriveFileByPath } from "../_lib/gdrive";

export const onRequestOptions: PagesFunction<Env> = async () => {
  return new Response(null, { status: 204, headers: withCorsHeaders() });
};

export const onRequestGet: PagesFunction<Env> = async ({ request, env, params }) => {
  if (!isAuthorized(request, env)) return unauthorizedResponse();
  const raw = params.path;
  const segments = Array.isArray(raw) ? raw.map(decodeURIComponent) : [decodeURIComponent(String(raw ?? ""))];
  if (segments.length === 0 || !segments[0]) {
    return new Response("Missing media path", { status: 400, headers: withCorsHeaders() });
  }
  return streamDriveFileByPath(env, segments, request);
};
