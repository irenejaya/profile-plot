"""Tiny HTTP server that hands the 3D surface to the browser viewer.

It runs on Qt's own event loop (``QTcpServer``), so there are no threads to
race QGIS, and it listens on 127.0.0.1 only.  Every URL starts with a random
token, so no other web page or program can guess it.  The viewer page, its
scripts and the surface data all come from this one origin: browsers block
ES modules and ``fetch()`` on pages opened from ``file://``.

Routes, all under ``/<token>/``:

* static files from the plugin's ``viewer`` folder (``index.html`` etc.)
* ``scene.json`` and ``heights.bin``: the current surface, set with
  :meth:`ViewerServer.set_scene`
* ``map?scene=N``: the QGIS map image to lay on the ground (Map).  Drawing it
  takes a second or a few, so the map handler answers 202 until it is ready
  and the viewer asks again.

Only the latest surface is kept, in memory; nothing is written to disk.
"""

import json
import mimetypes
import os
import secrets
from urllib.parse import parse_qs, unquote, urlsplit

from qgis.PyQt.QtCore import QObject
from qgis.PyQt.QtNetwork import QHostAddress, QTcpServer

MAX_REQUEST_BYTES = 16 * 1024  # a GET with a short path never comes close

CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".json": "application/json",
    ".bin": "application/octet-stream",
    ".jpg": "image/jpeg",
    ".svg": "image/svg+xml",
}

STATUS_TEXT = {200: "OK", 202: "Accepted", 400: "Bad Request", 404: "Not Found",
               405: "Method Not Allowed", 409: "Conflict", 431: "Request Header Fields Too Large",
               500: "Internal Server Error"}


class ViewerServer(QObject):
    def __init__(self, root_dir, parent=None):
        super().__init__(parent)
        self._root = os.path.realpath(root_dir)
        self._token = secrets.token_urlsafe(16)
        self._server = QTcpServer(self)
        self._server.newConnection.connect(self._on_new_connection)
        self._buffers = {}  # socket -> bytes received so far
        self._scene_json = b""
        self._heights = b""
        self._map_handler = None

    # ------------------------------------------------------------ public
    def start(self):
        """Start listening on a free local port.  Returns ``True`` on success."""
        if self._server.isListening():
            return True
        return self._server.listen(QHostAddress(QHostAddress.SpecialAddress.LocalHost), 0)

    def stop(self):
        self._server.close()
        for socket in list(self._buffers):
            socket.abort()
        self._buffers.clear()
        self.clear()

    def is_listening(self):
        return self._server.isListening()

    def error_text(self):
        return self._server.errorString()

    def url(self, name="index.html"):
        return "http://127.0.0.1:{}/{}/{}".format(self._server.serverPort(), self._token, name)

    def set_scene(self, payload, heights_bytes):
        self._scene_json = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        self._heights = heights_bytes or b""

    def clear(self):
        self._scene_json = b""
        self._heights = b""

    def set_map_handler(self, handler):
        """``handler(query)`` gets the map query as a dict of strings and
        returns ``(status, body_bytes, content_type)``."""
        self._map_handler = handler

    # ----------------------------------------------------------- sockets
    def _on_new_connection(self):
        while self._server.hasPendingConnections():
            socket = self._server.nextPendingConnection()
            self._buffers[socket] = b""
            socket.readyRead.connect(lambda s=socket: self._on_ready_read(s))
            socket.disconnected.connect(lambda s=socket: self._on_disconnected(s))

    def _on_disconnected(self, socket):
        self._buffers.pop(socket, None)
        socket.deleteLater()

    def _on_ready_read(self, socket):
        if socket not in self._buffers:
            return  # already answered
        data = self._buffers[socket] + socket.readAll().data()
        if b"\r\n\r\n" not in data:
            if len(data) > MAX_REQUEST_BYTES:
                self._send(socket, 431, b"", "text/plain")
            else:
                self._buffers[socket] = data
            return
        del self._buffers[socket]
        if len(data) > MAX_REQUEST_BYTES:
            self._send(socket, 431, b"", "text/plain")
            return
        try:
            request_line = data.split(b"\r\n", 1)[0].decode("latin-1")
            method, target, _version = request_line.split(" ", 2)
        except ValueError:
            self._send(socket, 400, b"", "text/plain")
            return
        if method not in ("GET", "HEAD"):
            self._send(socket, 405, b"", "text/plain")
            return
        status, body, content_type = self._route(target)
        self._send(socket, status, b"" if method == "HEAD" else body, content_type,
                   length=len(body))

    def _send(self, socket, status, body, content_type, length=None):
        headers = (
            "HTTP/1.1 {} {}\r\n"
            "Content-Type: {}\r\n"
            "Content-Length: {}\r\n"
            "Cache-Control: no-store\r\n"
            "X-Content-Type-Options: nosniff\r\n"
            "Connection: close\r\n\r\n"
        ).format(status, STATUS_TEXT.get(status, "Error"), content_type,
                 len(body) if length is None else length).encode("latin-1")
        self._buffers.pop(socket, None)
        socket.write(headers + body)
        socket.disconnectFromHost()  # closes once everything is written

    # ------------------------------------------------------------ routes
    def _route(self, target):
        parts = urlsplit(target)
        path = unquote(parts.path)
        prefix = "/{}/".format(self._token)
        if not path.startswith(prefix):
            return 404, b"Not found", "text/plain"
        name = path[len(prefix):] or "index.html"
        if name == "scene.json":
            if not self._scene_json:
                return 404, b"No surface", "text/plain"
            return 200, self._scene_json, CONTENT_TYPES[".json"]
        if name == "heights.bin":
            if not self._scene_json:
                return 404, b"No surface", "text/plain"
            return 200, self._heights, CONTENT_TYPES[".bin"]
        if name == "map":
            query = {key: values[0] for key, values in parse_qs(parts.query).items()}
            try:
                if self._map_handler is None:
                    raise RuntimeError("no map handler")
                return self._map_handler(query)
            except Exception as exc:  # noqa: BLE001 - never let the map kill the server
                reply = {"message": "QGIS could not draw the map: {}".format(exc)}
                return 500, json.dumps(reply).encode("utf-8"), CONTENT_TYPES[".json"]
        return self._static(name)

    def _static(self, name):
        full = os.path.realpath(os.path.join(self._root, name))
        # Only files inside the viewer folder, never anything above it.
        if not full.startswith(self._root + os.sep) or not os.path.isfile(full):
            return 404, b"Not found", "text/plain"
        ext = os.path.splitext(full)[1].lower()
        content_type = (CONTENT_TYPES.get(ext) or mimetypes.guess_type(full)[0]
                        or "application/octet-stream")
        with open(full, "rb") as handle:
            return 200, handle.read(), content_type
