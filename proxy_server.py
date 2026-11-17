#!/usr/bin/env python3
"""
proxy_server.py — Servidor HTTP con proxy CORS para Geoportal INE
=================================================================
Puerto: 3000 (archivos estáticos + proxy a GeoServer :8080)

Rutas de proxy:
  /proxy/wms  → http://localhost:8080/geoserver/INE/wms
  /proxy/wfs  → http://localhost:8080/geoserver/INE/wfs

Uso:
  python proxy_server.py
"""

import http.server
import urllib.request
import urllib.error
import urllib.parse
import os
import sys

# ── Configuración ─────────────────────────────────────────────
PORT        = 3000
HOST        = '0.0.0.0'
STATIC_ROOT = os.path.dirname(os.path.abspath(__file__))

PROXY_ROUTES = {
    '/proxy/wms': 'http://localhost:8080/geoserver/INE/wms',
    '/proxy/wfs': 'http://localhost:8080/geoserver/INE/wfs',
}

CORS_HEADERS = {
    'Access-Control-Allow-Origin':  '*',
    'Access-Control-Allow-Methods': 'GET, OPTIONS',
    'Access-Control-Allow-Headers': 'Content-Type, Authorization',
}

# ── Handler ────────────────────────────────────────────────────
class ProxyHandler(http.server.SimpleHTTPRequestHandler):

    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=STATIC_ROOT, **kwargs)

    # ----------------------------------------------------------
    def do_OPTIONS(self):
        """Responder a preflight CORS"""
        self.send_response(200)
        for k, v in CORS_HEADERS.items():
            self.send_header(k, v)
        self.end_headers()

    # ----------------------------------------------------------
    def do_GET(self):
        parsed   = urllib.parse.urlparse(self.path)
        path     = parsed.path
        qs       = parsed.query  # query string original

        # ── ¿Es una ruta de proxy? ──────────────────────────
        matched_prefix = None
        for prefix in PROXY_ROUTES:
            if path == prefix or path.startswith(prefix + '?') or path.startswith(prefix + '/'):
                matched_prefix = prefix
                break

        if matched_prefix:
            self._proxy(matched_prefix, qs)
        else:
            # Servir archivo estático normal
            super().do_GET()

    # ----------------------------------------------------------
    def _proxy(self, prefix: str, query_string: str):
        """Reenvía la petición a GeoServer y devuelve la respuesta con headers CORS."""
        target_base = PROXY_ROUTES[prefix]
        target_url  = target_base + ('?' + query_string if query_string else '')

        print(f'[PROXY] {prefix} -> {target_url}')

        try:
            req = urllib.request.Request(
                target_url,
                headers={'User-Agent': 'GeoportalINE-Proxy/1.0'}
            )
            with urllib.request.urlopen(req, timeout=15) as resp:
                data         = resp.read()
                content_type = resp.headers.get('Content-Type', 'application/xml')
                status       = resp.status

            self.send_response(status)
            self.send_header('Content-Type',   content_type)
            self.send_header('Content-Length', str(len(data)))
            for k, v in CORS_HEADERS.items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(data)

        except urllib.error.URLError as e:
            err_msg = f'Proxy error connecting to GeoServer: {e.reason}'.encode('utf-8')
            self.send_response(502)
            self.send_header('Content-Type',   'text/plain; charset=utf-8')
            self.send_header('Content-Length', str(len(err_msg)))
            for k, v in CORS_HEADERS.items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(err_msg)
            print(f'[PROXY ERROR] {e}')

    # ----------------------------------------------------------
    def log_message(self, fmt, *args):
        """Suprimir log de archivos estáticos para mayor claridad."""
        path = args[0] if args else ''
        if isinstance(path, str) and '/proxy/' in path:
            print(f'[HTTP] {fmt % args}')
        # Para otros archivos estáticos, imprimir igualmente
        else:
            super().log_message(fmt, *args)


# ── Entry point ────────────────────────────────────────────────
if __name__ == '__main__':
    os.chdir(STATIC_ROOT)

    # Evitar problemas de codificación en consola Windows
    sys.stdout.reconfigure(encoding='utf-8')
    sys.stderr.reconfigure(encoding='utf-8')

    server_address = (HOST, PORT)
    httpd = http.server.ThreadingHTTPServer(server_address, ProxyHandler)
    print(f'✅ Servidor estático y proxy CORS corriendo en: http://localhost:{PORT}')
    print(f'   -> /proxy/wms apunta a {PROXY_ROUTES["/proxy/wms"]}')
    print(f'   -> /proxy/wfs apunta a {PROXY_ROUTES["/proxy/wfs"]}')
    print('Presiona Ctrl+C para detener...\n')
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print('\n[!] Servidor detenido.')
        sys.exit(0)
