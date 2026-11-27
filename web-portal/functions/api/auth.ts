import { isAuthorized, jsonResponse, withCorsHeaders, type Env } from "./_lib/auth";

export const onRequestOptions: PagesFunction<Env> = async () => {
  return new Response(null, { status: 204, headers: withCorsHeaders() });
};

export const onRequestGet: PagesFunction<Env> = async ({ request, env }) => {
  const expected = (env.PORTAL_ACCESS_CODE ?? "").trim();
  return jsonResponse({
    authRequired: Boolean(expected),
    authorized: isAuthorized(request, env),
  });
};

export const onRequestPost: PagesFunction<Env> = async ({ request, env }) => {
  const expected = (env.PORTAL_ACCESS_CODE ?? "").trim();
  if (!expected) {
    return jsonResponse({ authorized: true, authRequired: false });
  }
  const body = (await request.json().catch(() => ({}))) as { code?: string };
  if (body.code?.trim() !== expected) {
    return jsonResponse({ authorized: false, error: "Invalid access code" }, 401);
  }
  const headers = withCorsHeaders({
    "Content-Type": "application/json; charset=utf-8",
    "Set-Cookie": `portal_auth=${encodeURIComponent(expected)}; Path=/; Max-Age=604800; SameSite=Lax; Secure`,
  });
  return new Response(JSON.stringify({ authorized: true }), { status: 200, headers });
};
