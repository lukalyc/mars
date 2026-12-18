import { isAuthorized, serverErrorResponse, unauthorizedResponse, withSecurityHeaders, type Env } from "../_lib/auth";
import { decodeAndValidatePathSegments, streamDriveFileByPath } from "../_lib/gdrive";

export const onRequestOptions: PagesFunction<Env> = async () => {
  return new Response(null, { status: 204, headers: withSecurityHeaders() });
};

const handleMediaFile: PagesFunction<Env> = async ({ request, env, params }) => {
  const isHead = request.method.toUpperCase() === "HEAD";
  if (!(await isAuthorized(request, env))) {
    const resp = unauthorizedResponse();
    return isHead ? new Response(null, { status: resp.status, headers: resp.headers }) : resp;
  }

  const segments = decodeAndValidatePathSegments(params.path as string | string[] | undefined, request.url);
  if (!segments) {
    return new Response(isHead ? null : "Invalid media path", {
      status: 400,
      headers: withSecurityHeaders(),
    });
  }

  try {
    return await streamDriveFileByPath(env, segments, request, "media");
  } catch (err) {
    const resp = serverErrorResponse(err, "Failed to load file");
    return isHead ? new Response(null, { status: resp.status, headers: resp.headers }) : resp;
  }
};

export const onRequestGet: PagesFunction<Env> = handleMediaFile;
export const onRequestHead: PagesFunction<Env> = handleMediaFile;
