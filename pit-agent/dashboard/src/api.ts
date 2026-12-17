export class ApiError extends Error {
  readonly status: number;

  constructor(message: string, status: number) {
    super(message);
    this.name = "ApiError";
    this.status = status;
  }
}

export async function parseApiError(resp: Response, fallback?: string): Promise<string> {
  try {
    const body: unknown = await resp.json();
    if (typeof body === "object" && body !== null) {
      const record = body as { detail?: unknown; message?: unknown };
      if (typeof record.detail === "string" && record.detail.trim()) {
        return record.detail.trim();
      }
      if (typeof record.message === "string" && record.message.trim()) {
        return record.message.trim();
      }
    }
  } catch {
    // ignore non-JSON error responses
  }
  return fallback ?? `Request failed (HTTP ${resp.status})`;
}

export async function apiJson<T = unknown>(
  url: string,
  init?: RequestInit,
  fallbackError?: string
): Promise<T> {
  let resp: Response;
  try {
    resp = await fetch(url, init);
  } catch {
    throw new ApiError(fallbackError ?? "Could not reach the Pit Agent backend.", 0);
  }
  if (!resp.ok) {
    const msg = await parseApiError(resp, fallbackError);
    throw new ApiError(msg, resp.status);
  }
  if (resp.status === 204) {
    return undefined as T;
  }
  const text = await resp.text();
  if (!text) return undefined as T;
  return JSON.parse(text) as T;
}

export async function apiPost<T = unknown>(
  url: string,
  body?: unknown,
  fallbackError?: string
): Promise<T> {
  const isFormData = typeof FormData !== "undefined" && body instanceof FormData;
  return apiJson<T>(
    url,
    {
      method: "POST",
      headers:
        body !== undefined && !isFormData
          ? { "Content-Type": "application/json" }
          : undefined,
      body:
        body === undefined
          ? undefined
          : isFormData
            ? body
            : JSON.stringify(body),
    },
    fallbackError
  );
}

export async function apiPut<T = unknown>(
  url: string,
  body?: unknown,
  fallbackError?: string
): Promise<T> {
  return apiJson<T>(
    url,
    {
      method: "PUT",
      headers: body !== undefined ? { "Content-Type": "application/json" } : undefined,
      body: body !== undefined ? JSON.stringify(body) : undefined,
    },
    fallbackError
  );
}

export async function apiDelete<T = unknown>(
  url: string,
  fallbackError?: string
): Promise<T> {
  return apiJson<T>(url, { method: "DELETE" }, fallbackError);
}
