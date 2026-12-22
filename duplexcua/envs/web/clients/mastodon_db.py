"""Minimal read-only PostgreSQL client (standard library only) for the Mastodon state digest.

Why not the REST API: Mastodon rate-limits the API per token (300 requests / 5 min) and per user (1,500 / 5 min,
shared with Jordan's browser session). A 1 Hz digest needs about seven reads of Jordan's state per sample, which
exhausts both within a minute and then also starves the agent's own browser. The digest therefore reads the database
as a SELECT-only role with read-only transactions (created when the image is built). The final-state checks still
use the REST API (a dozen requests per call).

Protocol subset: startup, SCRAM-SHA-256 authentication, simple query; every value comes back as text.
"""
import base64
import hashlib
import hmac
import os
import socket
import struct

from duplexcua.envs.web import image_names

HOST = os.environ.get("DUPLEXCUA_WEB_MASTODON_DB_HOST", os.environ.get("DUPLEXCUA_WEB_MASTODON_HOST", "172.17.0.1"))
PORT = int(os.environ.get("DUPLEXCUA_WEB_MASTODON_DB_PORT", "19201"))
USER = image_names.MASTODON_DB_USER
PASSWORD = image_names.MASTODON_DB_PASSWORD
DATABASE = "mastodon"


class PgError(Exception):
    pass


class Reader:
    """One connection, reopened after an error (a reset restarts PostgreSQL between trials)."""

    def __init__(self, host=HOST, port=PORT):
        self.host, self.port = host, port
        self.sock = None

    def _send(self, kind, payload):
        self.sock.sendall(kind + struct.pack("!I", len(payload) + 4) + payload)

    def _recv_exact(self, n):
        buf = b""
        while len(buf) < n:
            chunk = self.sock.recv(n - len(buf))
            if not chunk:
                raise PgError("connection closed")
            buf += chunk
        return buf

    def _recv(self):
        head = self._recv_exact(5)
        return head[:1], self._recv_exact(struct.unpack("!I", head[1:])[0] - 4)

    @staticmethod
    def _error(payload):
        fields = dict((f[:1], f[1:].decode(errors="replace")) for f in payload.split(b"\0") if f)
        return PgError(f"{fields.get(b'S', '')} {fields.get(b'C', '')}: {fields.get(b'M', '')}")

    def _connect(self):
        self.sock = socket.create_connection((self.host, self.port), timeout=10)
        params = b"".join(k.encode() + b"\0" + v.encode() + b"\0" for k, v in
                          (("user", USER), ("database", DATABASE), ("client_encoding", "UTF8"))) + b"\0"
        payload = struct.pack("!I", 196608) + params
        self.sock.sendall(struct.pack("!I", len(payload) + 4) + payload)
        nonce = base64.b64encode(os.urandom(18)).decode()
        first_bare = f"n=,r={nonce}"
        server_sig = None
        while True:
            kind, data = self._recv()
            if kind == b"E":
                raise self._error(data)
            if kind == b"R":
                code = struct.unpack("!I", data[:4])[0]
                if code == 0:
                    continue
                if code == 10:  # SASL: start SCRAM-SHA-256
                    msg = ("n,," + first_bare).encode()
                    self._send(b"p", b"SCRAM-SHA-256\0" + struct.pack("!I", len(msg)) + msg)
                elif code == 11:  # SASL continue
                    server_first = data[4:].decode()
                    attrs = dict(kv.split("=", 1) for kv in server_first.split(","))
                    salted = hashlib.pbkdf2_hmac("sha256", PASSWORD.encode(), base64.b64decode(attrs["s"]),
                                                 int(attrs["i"]))
                    client_key = hmac.new(salted, b"Client Key", "sha256").digest()
                    final_bare = f"c=biws,r={attrs['r']}"
                    auth = f"{first_bare},{server_first},{final_bare}".encode()
                    sig = hmac.new(hashlib.sha256(client_key).digest(), auth, "sha256").digest()
                    proof = base64.b64encode(bytes(a ^ b for a, b in zip(client_key, sig))).decode()
                    server_key = hmac.new(salted, b"Server Key", "sha256").digest()
                    server_sig = base64.b64encode(hmac.new(server_key, auth, "sha256").digest()).decode()
                    self._send(b"p", f"{final_bare},p={proof}".encode())
                elif code == 12:  # SASL final
                    if data[4:].decode() != f"v={server_sig}":
                        raise PgError("SCRAM server signature mismatch")
                else:
                    raise PgError(f"unsupported authentication method {code}")
            elif kind == b"Z":
                return

    def query(self, sql):
        """Rows (lists of str or None) of a single SELECT."""
        try:
            if self.sock is None:
                self._connect()
            return self._query(sql)
        except (OSError, PgError):
            self.close()
            self._connect()
            return self._query(sql)

    def _query(self, sql):
        self._send(b"Q", sql.encode() + b"\0")
        rows, error = [], None
        while True:
            kind, data = self._recv()
            if kind == b"D":
                n = struct.unpack("!H", data[:2])[0]
                pos, row = 2, []
                for _ in range(n):
                    size = struct.unpack("!i", data[pos:pos + 4])[0]
                    pos += 4
                    row.append(None if size < 0 else data[pos:pos + size].decode())
                    pos += max(size, 0)
                rows.append(row)
            elif kind == b"E":
                error = self._error(data)
            elif kind == b"Z":
                if error:
                    raise error
                return rows

    def close(self):
        if self.sock is not None:
            try:
                self.sock.close()
            finally:
                self.sock = None
