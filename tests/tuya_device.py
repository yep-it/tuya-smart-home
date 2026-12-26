"""A pretend Tuya device on 127.0.0.1 that decodes and records every frame it receives."""

import hmac
import json
import os
import socket
import struct
import threading
from hashlib import sha256

from tinytuya.core import header as H
from tinytuya.core.crypto_helper import AESCipher
from tinytuya.core.message_helper import TuyaMessage, pack_message, parse_header, unpack_message

from smarthome.link import TinyTuyaTransport

KEY = "0123456789abcdef"
FRAMES = {3: "key start", 5: "key finish", 7: "CONTROL", 9: "heartbeat", 10: "status", 13: "CONTROL", 16: "status",
          18: "refresh"}


class PretendDevice:
    def __init__(self, version, dps, key=KEY):
        self.version, self.dps, self.key = version, dict(dps), key.encode()
        self.frames, self.changes, self.connection, self.applies = [], [], None, True
        self._server = socket.create_server(("127.0.0.1", 0))
        self.port = self._server.getsockname()[1]
        threading.Thread(target=self._serve, daemon=True).start()

    def close(self):
        self._server.close()

    def reset_connection(self):
        self.connection.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("hh", 1, 0))
        self.connection.close()

    def _serve(self):
        while True:
            try:
                connection, _ = self._server.accept()
            except OSError:
                return
            self.connection = connection
            self.frames.append("connect")
            threading.Thread(target=self._talk, args=(connection,), daemon=True).start()

    @staticmethod
    def _read(connection, count):
        data = b""
        while len(data) < count:
            part = connection.recv(count - len(data))
            if not part:
                raise EOFError
            data += part
        return data

    def _talk(self, connection):
        session, number, local, remote = self.key, 1, b"", b""
        v = self.version

        def reply(message, command, payload, key):
            nonlocal number
            number += 1
            if v >= 3.5:
                frame = pack_message(TuyaMessage(number, command, 0, payload, 0, True, H.PREFIX_6699_VALUE, True),
                                     hmac_key=key)
            else:
                payload = AESCipher(key).encrypt(payload, False)
                frame = pack_message(TuyaMessage(message.seqno, command, 0, struct.pack(">I", 0) + payload, 0, True,
                                                 H.PREFIX_55AA_VALUE, False), hmac_key=key if v >= 3.4 else None)
            connection.sendall(frame)

        try:
            while True:
                data = self._read(connection, 4)
                data += self._read(connection, (18 if data == H.PREFIX_6699_BIN else 16) - 4)
                head = parse_header(data)
                data += self._read(connection, head.total_length - len(data))
                if (head.prefix == H.PREFIX_6699_VALUE) != (v >= 3.5):
                    continue  # another protocol version
                message = unpack_message(data, hmac_key=session if v >= 3.4 else None, header=head, no_retcode=True)
                if not message.crc_good:
                    continue
                payload = message.payload
                if v < 3.5:
                    if payload.startswith(b"3."):
                        payload = payload[15:]
                    try:
                        payload = AESCipher(session).decrypt(payload, False, decode_text=False)
                    except Exception:
                        continue
                if payload[:2] == b"3.":
                    payload = payload[15:]
                self.frames.append(FRAMES.get(head.cmd, head.cmd))
                if head.cmd == 3:
                    local, remote = payload, os.urandom(16)
                    reply(message, 4, remote + hmac.new(self.key, local, sha256).digest(), self.key)
                elif head.cmd == 5:
                    mixed, cipher = bytes(a ^ b for a, b in zip(local, remote)), AESCipher(self.key)
                    session = (cipher.encrypt(mixed, False, pad=False) if v == 3.4 else
                               cipher.encrypt(mixed, use_base64=False, pad=False, iv=local[:12])[12:28])
                elif head.cmd in (10, 16):
                    reply(message, head.cmd, json.dumps({"dps": self.dps}).encode(), session)
                elif head.cmd in (7, 13):
                    content = json.loads(payload)
                    change = content.get("dps") or content["data"]["dps"]
                    self.changes.append(change)
                    if self.applies:
                        self.dps.update(change)
                        reply(message, 8, json.dumps({"dps": change}).encode(), session)
        except (EOFError, OSError):
            pass


class LocalTransport(TinyTuyaTransport):
    def __init__(self, device, key=KEY, version=0.0):
        super().__init__("bf00000000000000abcdef", key, version)
        self._port = device.port

    def _make_device(self, ip, version):
        device = super()._make_device(ip, version)
        device.port = self._port
        device.connection_timeout = 0.3
        return device
