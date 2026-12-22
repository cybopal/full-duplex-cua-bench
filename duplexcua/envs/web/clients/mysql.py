"""Minimal MySQL / MariaDB wire-protocol client (standard library only: mysql_native_password, text queries), so that
no MySQL driver is needed to read the application databases."""
import hashlib
import socket
import struct


class DbError(Exception):
    pass


def sql_quote(value):
    if value is None:
        return "NULL"
    if isinstance(value, (int, float)):
        return str(value)
    return "'" + str(value).replace("\\", "\\\\").replace("'", "\\'") + "'"


class Db:
    """One connection, text protocol. rows() returns a list of dicts with str values (None for NULL)."""

    def __init__(self, *, user, password, host, port, database):
        self.sock = socket.create_connection((host, port), timeout=30)
        self.seq = 0
        self._handshake(user, password, database)

    def _read(self):
        head = self._recv(4)
        length = head[0] | head[1] << 8 | head[2] << 16
        self.seq = (head[3] + 1) & 0xFF
        return self._recv(length)

    def _recv(self, n):
        buf = b""
        while len(buf) < n:
            chunk = self.sock.recv(n - len(buf))
            if not chunk:
                raise DbError("connection closed")
            buf += chunk
        return buf

    def _send(self, payload):
        self.sock.sendall(struct.pack("<I", len(payload))[:3] + bytes([self.seq]) + payload)
        self.seq = (self.seq + 1) & 0xFF

    @staticmethod
    def _scramble(password, salt):
        if not password:
            return b""
        h1 = hashlib.sha1(password.encode()).digest()
        h3 = hashlib.sha1(salt + hashlib.sha1(h1).digest()).digest()
        return bytes(a ^ b for a, b in zip(h1, h3))

    @staticmethod
    def _error(pkt):
        return DbError(f"MySQL error {struct.unpack('<H', pkt[1:3])[0]}: {pkt[9:].decode(errors='replace')}")

    def _handshake(self, user, password, database):
        pkt = self._read()
        pos = pkt.index(b"\0", 1) + 1 + 4
        salt = pkt[pos:pos + 8]
        pos += 8 + 1 + 2 + 1 + 2 + 2
        auth_len = pkt[pos]
        pos += 1 + 10
        salt += pkt[pos:pos + max(13, auth_len - 8) - 1]
        caps = 0x1 | 0x8 | 0x200 | 0x2000 | 0x8000 | 0x20000 | 0x80000
        auth = self._scramble(password, salt)
        self._send(struct.pack("<IIB23x", caps, 1 << 24, 45) + user.encode() + b"\0" + bytes([len(auth)]) + auth
                   + database.encode() + b"\0" + b"mysql_native_password\0")
        pkt = self._read()
        if pkt[0] == 0xFE:  # auth switch request
            plugin_end = pkt.index(b"\0", 1)
            self._send(self._scramble(password, pkt[plugin_end + 1:].rstrip(b"\0")))
            pkt = self._read()
        if pkt[0] == 0xFF:
            raise self._error(pkt)

    @staticmethod
    def _lenenc(buf, pos):
        first = buf[pos]
        if first < 0xFB:
            return first, pos + 1
        if first == 0xFB:
            return None, pos + 1
        size = {0xFC: 2, 0xFD: 3, 0xFE: 8}[first]
        return int.from_bytes(buf[pos + 1:pos + 1 + size], "little"), pos + 1 + size

    def _lenenc_str(self, buf, pos):
        n, pos = self._lenenc(buf, pos)
        if n is None:
            return None, pos
        return buf[pos:pos + n].decode("utf-8", errors="replace"), pos + n

    def execute(self, sql):
        """Run one statement; returns rows (list of dicts) for a result set, else the affected-rows count."""
        self.seq = 0
        self._send(b"\x03" + sql.encode("utf-8"))
        pkt = self._read()
        if pkt[0] == 0xFF:
            raise self._error(pkt)
        if pkt[0] == 0x00:
            return self._lenenc(pkt, 1)[0]
        ncols = self._lenenc(pkt, 0)[0]
        names = []
        for _ in range(ncols):
            col, pos = self._read(), 0
            for _ in range(4):
                _, pos = self._lenenc_str(col, pos)
            name, pos = self._lenenc_str(col, pos)
            names.append(name)
        if (pkt := self._read())[0] != 0xFE:
            raise DbError("expected EOF after column definitions")
        rows = []
        while True:
            pkt = self._read()
            if pkt[0] == 0xFE and len(pkt) < 9:
                return rows
            if pkt[0] == 0xFF:
                raise self._error(pkt)
            pos, row = 0, {}
            for name in names:
                row[name], pos = self._lenenc_str(pkt, pos)
            rows.append(row)

    def rows(self, sql):
        return self.execute(sql)

    def one(self, sql):
        rows = self.execute(sql)
        return rows[0] if rows else None

    def value(self, sql):
        row = self.one(sql)
        return None if row is None else next(iter(row.values()))

    def close(self):
        try:
            self.seq = 0
            self._send(b"\x01")
        except OSError:
            pass
        self.sock.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
