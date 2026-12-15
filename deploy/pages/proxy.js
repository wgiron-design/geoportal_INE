/**
 * Proxy same-origin para Cloudflare Pages Functions -> Backend FastAPI (Render / Cloud Run / HF).
 * Mantiene cookies HttpOnly SameSite=Lax, X-CSRF-Token, redirecciones 302 y streaming de subidas.
 */
export async function proxyToBackend(context) {
  const backendBase = String(context.env?.BACKEND_URL || "")
    .trim()
    .replace(/\/+$/, "");

  if (!backendBase) {
    return new Response(
      JSON.stringify({
        detail:
          "BACKEND_URL no está configurado en las variables de entorno de Cloudflare Pages.",
      }),
      {
        status: 503,
        headers: { "content-type": "application/json; charset=utf-8" },
      }
    );
  }

  const incomingUrl = new URL(context.request.url);
  const targetUrl = `${backendBase}${incomingUrl.pathname}${incomingUrl.search}`;

  const headers = new Headers(context.request.headers);
  headers.delete("host");
  headers.set("X-Forwarded-Host", incomingUrl.host);
  headers.set(
    "X-Forwarded-Proto",
    incomingUrl.protocol.replace(":", "") || "https"
  );

  const clientIp = context.request.headers.get("CF-Connecting-IP");
  if (clientIp) {
    const existingFff = headers.get("X-Forwarded-For");
    headers.set(
      "X-Forwarded-For",
      existingFff ? `${existingFff}, ${clientIp}` : clientIp
    );
  }

  const method = context.request.method.toUpperCase();
  const hasBody = method !== "GET" && method !== "HEAD";

  try {
    const upstream = await fetch(targetUrl, {
      method,
      headers,
      body: hasBody ? context.request.body : undefined,
      redirect: "manual",
    });

    const respHeaders = new Headers(upstream.headers);
    return new Response(upstream.body, {
      status: upstream.status,
      statusText: upstream.statusText,
      headers: respHeaders,
    });
  } catch (err) {
    return new Response(
      JSON.stringify({
        detail:
          "No se pudo conectar con el backend del Geoportal. Si el servicio gratuito estaba suspendido por inactividad, reintente en 30 segundos.",
      }),
      {
        status: 502,
        headers: {
          "content-type": "application/json; charset=utf-8",
          "cache-control": "no-store",
        },
      }
    );
  }
}
