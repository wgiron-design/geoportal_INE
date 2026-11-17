#!/usr/bin/env python3
"""
proxy_server.py — Servidor HTTP con proxy CORS seguro para Geoportal INE
=========================================================================
Puerto: 3000 (archivos estáticos + proxy restringido a GeoServer :8080)

Rutas de proxy (lista blanca estricta, sin subrutas ni hosts arbitrarios):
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

ALLOWED_GEOSERVER_HOST = 'localhost:8080'
MAX_POST_BYTES         = 65536  # 64 KB para SLD_BODY largo

PROXY_ROUTES = {
    '/proxy/wms': f'http://{ALLOWED_GEOSERVER_HOST}/geoserver/INE/wms',
    '/proxy/wfs': f'http://{ALLOWED_GEOSERVER_HOST}/geoserver/INE/wfs',
}

ALLOWED_WMS_REQUESTS = {
    'getcapabilities', 'getmap', 'getfeatureinfo', 'getlegendgraphic', 'describelayer'
}
ALLOWED_WFS_REQUESTS = {
    'getcapabilities', 'getfeature', 'describefeaturetype'
}

# Lista blanca de parámetros OGC permitidos (en minúsculas).
# Nota: Se excluye intencionalmente 'sld' (URL externa) para evitar SSRF en GeoServer.
ALLOWED_QUERY_PARAMS = {
    'service', 'version', 'request',
    'layers', 'query_layers', 'layer', 'styles', 'style',
    'sld_body', 'env',
    'crs', 'srs', 'bbox', 'width', 'height', 'format', 'transparent',
    'info_format', 'i', 'j', 'x', 'y', 'feature_count',
    'typename', 'typenames', 'outputformat', 'srsname',
    'cql_filter', 'maxfeatures', 'count', 'sortby', 'propertyname',
    'exceptions', 'format_options', 'tiled', 'scale', 'legend_options',
    'styles', 'width', 'height',
}

CORS_HEADERS = {
    'Access-Control-Allow-Origin':  '*',
    'Access-Control-Allow-Methods': 'GET, POST, OPTIONS',
    'Access-Control-Allow-Headers': 'Content-Type, Authorization',
}


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Evita seguir redirecciones HTTP hacia hosts externos desde el proxy."""
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        parsed = urllib.parse.urlparse(newurl)
        if parsed.netloc and parsed.netloc != ALLOWED_GEOSERVER_HOST:
            raise urllib.error.HTTPError(
                newurl, 403, 'Redirección bloqueada por política del proxy', headers, fp
            )
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_OPENER = urllib.request.build_opener(_NoRedirectHandler())


def _validate_ogc_params(prefix: str, query_string: str):
    """
    Valida parámetros OGC contra lista blanca para prevenir SSRF y abuso de parámetros.
    Retorna (True, sanitized_qs) o (False, error_msg).
    """
    if not query_string:
        return True, ''

    pairs = urllib.parse.parse_qsl(query_string, keep_blank_values=True)
    param_map = {}
    for k, v in pairs:
        kl = k.lower()
        if kl not in ALLOWED_QUERY_PARAMS:
            return False, f'Parámetro no permitido: {k}'
        param_map[kl] = v

    service = param_map.get('service', '').upper()
    req_op  = param_map.get('request', '').lower()

    if prefix == '/proxy/wms':
        if service and service != 'WMS':
            return False, 'SERVICE debe ser WMS para /proxy/wms'
        if req_op and req_op not in ALLOWED_WMS_REQUESTS:
            return False, f'Operación WMS no permitida: {req_op}'
    elif prefix == '/proxy/wfs':
        if service and service != 'WFS':
            return False, 'SERVICE debe ser WFS para /proxy/wfs'
        if req_op and req_op not in ALLOWED_WFS_REQUESTS:
            return False, f'Operación WFS no permitida: {req_op}'

    return True, urllib.parse.urlencode(pairs)


# ── Handler ────────────────────────────────────────────────────
class ProxyHandler(http.server.SimpleHTTPRequestHandler):

    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=STATIC_ROOT, **kwargs)

    def end_headers(self):
        path = getattr(self, 'path', '')
        if not path.startswith('/proxy'):
            self.send_header('Cache-Control', 'no-cache, must-revalidate')
        super().end_headers()

    def _send_error_cors(self, status: int, msg: str):
        body = msg.encode('utf-8')
        self.send_response(status)
        self.send_header('Content-Type',   'text/plain; charset=utf-8')
        self.send_header('Content-Length', str(len(body)))
        for k, v in CORS_HEADERS.items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    # ----------------------------------------------------------
    def do_OPTIONS(self):
        """Responder a preflight CORS"""
        self.send_response(200)
        for k, v in CORS_HEADERS.items():
            self.send_header(k, v)
        self.end_headers()

    # ----------------------------------------------------------
    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        path   = parsed.path
        qs     = parsed.query

        # Bloquear cualquier ruta /proxy/* no incluida exactamente en la lista blanca
        if path.startswith('/proxy'):
            if path not in PROXY_ROUTES:
                self._send_error_cors(403, f'Ruta de proxy no permitida: {path}')
                return
            ok, validated_qs_or_err = _validate_ogc_params(path, qs)
            if not ok:
                self._send_error_cors(400, validated_qs_or_err)
                return
            self._proxy('GET', path, validated_qs_or_err)
            return

        # Servir archivo estático normal (bloqueando archivos ocultos/git)
        if '/.git' in path or path.startswith('/.git'):
            self.send_error(404, 'Not Found')
            return
        super().do_GET()

    # ----------------------------------------------------------
    def do_POST(self):
        parsed = urllib.parse.urlparse(self.path)
        path   = parsed.path

        if path != '/proxy/wms':
            self._send_error_cors(403, 'POST permitido únicamente en /proxy/wms')
            return

        content_length = int(self.headers.get('Content-Length', '0') or '0')
        if content_length <= 0 or content_length > MAX_POST_BYTES:
            self._send_error_cors(413, 'Cuerpo POST inválido o excede límite permitido (64 KB)')
            return

        ctype = (self.headers.get('Content-Type') or '').split(';')[0].strip().lower()
        if ctype not in ('application/x-www-form-urlencoded', 'text/xml', 'application/xml'):
            self._send_error_cors(415, f'Content-Type no permitido: {ctype}')
            return

        body = self.rfile.read(content_length)
        if ctype == 'application/x-www-form-urlencoded':
            ok, validated_or_err = _validate_ogc_params(path, body.decode('utf-8', errors='replace'))
            if not ok:
                self._send_error_cors(400, validated_or_err)
                return
            body = validated_or_err.encode('utf-8')

        self._proxy('POST', path, parsed.query, body=body, content_type=ctype)

    # ----------------------------------------------------------
    def _proxy(self, method: str, prefix: str, query_string: str, body: bytes = None, content_type: str = None):
        """Reenvía la petición validada a GeoServer (:8080) y devuelve la respuesta con CORS."""
        target_base = PROXY_ROUTES[prefix]
        parsed_target = urllib.parse.urlparse(target_base)
        if parsed_target.netloc != ALLOWED_GEOSERVER_HOST:
            self._send_error_cors(403, 'Host destino no autorizado')
            return

        target_url = target_base + ('?' + query_string if query_string else '')
        headers = {'User-Agent': 'GeoportalINE-Proxy/1.1'}
        if content_type:
            headers['Content-Type'] = content_type

        try:
            req = urllib.request.Request(target_url, data=body, headers=headers, method=method)
            with _OPENER.open(req, timeout=20) as resp:
                data      = resp.read()
                resp_type = resp.headers.get('Content-Type', 'application/xml')
                status    = resp.status

            self.send_response(status)
            self.send_header('Content-Type',   resp_type)
            self.send_header('Content-Length', str(len(data)))
            for k, v in CORS_HEADERS.items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(data)

        except urllib.error.HTTPError as e:
            err_data = e.read() if hasattr(e, 'read') else str(e).encode('utf-8')
            self.send_response(e.code)
            self.send_header('Content-Type', e.headers.get('Content-Type', 'text/plain; charset=utf-8') if e.headers else 'text/plain; charset=utf-8')
            self.send_header('Content-Length', str(len(err_data)))
            for k, v in CORS_HEADERS.items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(err_data)

        except urllib.error.URLError as e:
            self._send_error_cors(502, f'Proxy error conectando a GeoServer: {e.reason}')
            print(f'[PROXY ERROR] {e}')

    # ----------------------------------------------------------
    def log_message(self, fmt, *args):
        """Log HTTP limpio."""
        path = args[0] if args else ''
        if isinstance(path, str) and '/proxy/' in path:
            print(f'[HTTP] {fmt % args}')
        else:
            super().log_message(fmt, *args)


# ── Entry point ────────────────────────────────────────────────
if __name__ == '__main__':
    os.chdir(STATIC_ROOT)

    sys.stdout.reconfigure(encoding='utf-8')
    sys.stderr.reconfigure(encoding='utf-8')

    server_address = (HOST, PORT)
    httpd = http.server.ThreadingHTTPServer(server_address, ProxyHandler)
    print(f'✅ Servidor estático y proxy CORS seguro corriendo en: http://localhost:{PORT}')
    print(f'   -> /proxy/wms apunta a {PROXY_ROUTES["/proxy/wms"]}')
    print(f'   -> /proxy/wfs apunta a {PROXY_ROUTES["/proxy/wfs"]}')
    print('Presiona Ctrl+C para detener...\n')
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print('\n[!] Servidor detenido.')
        sys.exit(0)
