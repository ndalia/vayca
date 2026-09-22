"""Restricted local origin for the temporary WhatsApp + itinerary tunnel."""

import http.client
import re
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def allowed(method: str, target: str) -> bool:
    path = target.partition("?")[0]
    if path == "/webhooks/whatsapp":
        return method in {"GET", "POST"}
    if method == "GET":
        if re.fullmatch(
            r"/itinerary/api/items/[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}/photo",
            path,
        ):
            return True
        return path in {
            "/itinerary",
            "/itinerary/assets/editor.js",
            "/itinerary/assets/style.css",
            "/itinerary/api",
            "/itinerary/sw.js",
            "/itinerary/api/invitation",
            "/itinerary/api/shares",
        }
    if method == "POST":
        return path in {
            "/itinerary/api/items",
            "/itinerary/api/share",
            "/itinerary/api/preserve",
            "/itinerary/api/reorder",
            "/itinerary/api/recommendations",
            "/itinerary/api/substitute",
        }
    if method == "DELETE":
        return bool(
            re.fullmatch(
                r"/itinerary/api/shares/[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}", path
            )
        )
    return method == "PUT" and bool(
        re.fullmatch(
            r"/itinerary/api/items/[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}", path
        )
    )


HOP_HEADERS = {
    "connection",
    "content-length",
    "host",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "te",
    "trailer",
    "transfer-encoding",
    "upgrade",
}


class PhoneTestProxy(BaseHTTPRequestHandler):
    def _forward(self):
        if not allowed(self.command, self.path):
            self.send_error(404)
            return
        if self.headers.get("Transfer-Encoding"):
            self.send_error(400)
            return
        try:
            lengths = self.headers.get_all("Content-Length", [])
            if len(lengths) > 1:
                raise ValueError
            length = int(lengths[0]) if lengths else 0
            if not 0 <= length <= 1_000_000:
                raise ValueError
        except ValueError:
            self.send_error(400)
            return
        # Forward bearer auth and upstream privacy headers, never log URLs or tokens.
        headers = {
            key: value for key, value in self.headers.items() if key.lower() not in HOP_HEADERS
        }
        upstream = http.client.HTTPConnection("127.0.0.1", 8000, timeout=35)
        try:
            self.connection.settimeout(35)
            body = self.rfile.read(length) if length else b""
            upstream.request(self.command, self.path, body=body, headers=headers)
            response = upstream.getresponse()
            result = response.read()
            self.send_response(response.status)
            for key, value in response.getheaders():
                if key.lower() not in HOP_HEADERS | {"server", "date"}:
                    self.send_header(key, value)
            self.send_header("Content-Length", str(len(result)))
            self.end_headers()
            self.wfile.write(result)
        except (OSError, http.client.HTTPException):
            self.send_error(502)
        finally:
            upstream.close()

    do_GET = do_POST = do_PUT = do_DELETE = _forward

    def log_message(self, format, *args):
        pass


if __name__ == "__main__":
    if "--check" in sys.argv:
        assert allowed("GET", "/webhooks/whatsapp?hub.challenge=test")
        assert allowed("GET", "/itinerary/api")
        assert allowed(
            "GET",
            "/itinerary/api/items/00000000-0000-0000-0000-000000000001/photo",
        )
        assert allowed("POST", "/itinerary/api/recommendations")
        assert allowed("POST", "/itinerary/api/substitute")
        assert allowed("POST", "/itinerary/api/reorder")
        assert allowed("PUT", "/itinerary/api/items/00000000-0000-0000-0000-000000000001")
        for path in (
            "/docs",
            "/openapi.json",
            "/v1/trips",
            "/health",
            "/itinerary/api/admin",
            "/itinerary/../docs",
            "/itinerary/%2e%2e/docs",
            "//itinerary",
            "https://example.com/itinerary",
            "/itinerary/assets/other.js",
        ):
            assert not allowed("GET", path), path
        assert not allowed("POST", "/itinerary")
        assert not allowed("DELETE", "/itinerary/api")
        print("Restricted route checks passed")
    else:
        ThreadingHTTPServer(("127.0.0.1", 8081), PhoneTestProxy).serve_forever()
