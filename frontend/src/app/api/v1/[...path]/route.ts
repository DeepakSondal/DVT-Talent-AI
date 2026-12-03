import { NextRequest } from "next/server";

export const dynamic = "force-dynamic";

const HOP_BY_HOP_HEADERS = new Set([
  "connection",
  "keep-alive",
  "proxy-authenticate",
  "proxy-authorization",
  "te",
  "trailer",
  "transfer-encoding",
  "upgrade",
  "host",
  "content-length",
]);

function getBackendOrigin(): string {
  const isProd = process.env.NODE_ENV === "production";
  const fallback = isProd ? "https://api.dvttalent.com" : "http://127.0.0.1:8000";
  return (process.env.BACKEND_API_URL || process.env.INTERNAL_API_URL || fallback)
    .replace(/\/api\/v1\/?$/, "")
    .replace(/\/$/, "");
}

async function proxyRequest(
  req: NextRequest,
  context: { params: Promise<{ path: string[] }> },
): Promise<Response> {
  const { path } = await context.params;
  const targetUrl = new URL(`/api/v1/${path.join("/")}`, getBackendOrigin());
  targetUrl.search = req.nextUrl.search;

  const forwardHeaders = new Headers();
  req.headers.forEach((value, key) => {
    if (!HOP_BY_HOP_HEADERS.has(key.toLowerCase())) {
      forwardHeaders.set(key, value);
    }
  });
  forwardHeaders.set("x-forwarded-host", req.headers.get("host") || req.nextUrl.host);
  forwardHeaders.set("x-forwarded-proto", req.nextUrl.protocol.replace(":", ""));

  const hasBody = !["GET", "HEAD"].includes(req.method.toUpperCase());
  const upstreamResp = await fetch(targetUrl.toString(), {
    method: req.method,
    headers: forwardHeaders,
    body: hasBody ? await req.arrayBuffer() : undefined,
    // Critical for OAuth (Google/GitHub/Gmail): pass 3xx Location headers to browser instead of following server-side
    redirect: "manual",
  });

  const respHeaders = new Headers();
  upstreamResp.headers.forEach((value, key) => {
    const lower = key.toLowerCase();
    if (!HOP_BY_HOP_HEADERS.has(lower) && lower !== "set-cookie") {
      respHeaders.append(key, value);
    }
  });

  // Preserve multiple Set-Cookie headers (e.g. session cookie + CSRF/OAuth state)
  const rawGetSetCookie = (upstreamResp.headers as unknown as { getSetCookie?: () => string[] }).getSetCookie;
  if (typeof rawGetSetCookie === "function") {
    for (const cookie of rawGetSetCookie.call(upstreamResp.headers)) {
      respHeaders.append("set-cookie", cookie);
    }
  } else {
    const singleCookie = upstreamResp.headers.get("set-cookie");
    if (singleCookie) {
      respHeaders.append("set-cookie", singleCookie);
    }
  }

  return new Response(upstreamResp.body, {
    status: upstreamResp.status,
    statusText: upstreamResp.statusText,
    headers: respHeaders,
  });
}

export const GET = proxyRequest;
export const POST = proxyRequest;
export const PUT = proxyRequest;
export const PATCH = proxyRequest;
export const DELETE = proxyRequest;
export const OPTIONS = proxyRequest;
export const HEAD = proxyRequest;
