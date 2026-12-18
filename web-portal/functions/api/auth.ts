import {
  clearSessionCookie,
  expectedAccessCode,
  isAuthorized,
  isPublicPortal,
  jsonResponse,
  sessionCookie,
  sessionToken,
  verifyAccessCode,
  withSecurityHeaders,
  type Env,
} from "./_lib/auth";

export const onRequestOptions: PagesFunction<Env> = async () => {
  return new Response(null, { status: 204, headers: withSecurityHeaders() });
};

export const onRequestGet: PagesFunction<Env> = async ({ request, env }) => {
  return jsonResponse({
    authRequired: !isPublicPortal(env),
    authorized: await isAuthorized(request, env),
  });
};

export const onRequestPost: PagesFunction<Env> = async ({ request, env }) => {
  if (isPublicPortal(env)) {
    return jsonResponse({ authorized: true, authRequired: false });
  }
  const expected = expectedAccessCode(env);
  if (!expected) {
    return jsonResponse({ authorized: false, error: "Portal access code is not configured" }, 503);
  }
  const body = (await request.json().catch(() => ({}))) as { code?: unknown };
  const code = typeof body.code === "string" ? body.code.trim() : "";
  if (!code || !(await verifyAccessCode(code, expected))) {
    // Slow down guessing; pair with a Cloudflare rate-limiting rule on /api/auth (see SETUP.md)
    await new Promise((resolve) => setTimeout(resolve, 750));
    return jsonResponse({ authorized: false, error: "Invalid access code" }, 401);
  }
  return jsonResponse({ authorized: true }, 200, {
    "Set-Cookie": sessionCookie(await sessionToken(expected), request),
  });
};

export const onRequestDelete: PagesFunction<Env> = async ({ request, env }) => {
  const isPublic = isPublicPortal(env);
  return jsonResponse(
    {
      authorized: isPublic,
      authRequired: !isPublic,
    },
    200,
    { "Set-Cookie": clearSessionCookie(request) }
  );
};
