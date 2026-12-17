"""電源との通信路（USB 仮想 COM / LAN 生ソケット）。

ここはバイト列の送受信だけを受け持ち、コマンドの中身は models.py が決める。
"""

from __future__ import annotations

import logging
import socket
import threading
import time

log = logging.getLogger(__name__)


class CommError(Exception):
    """応答なし・切断など、通信できなかった。"""


class Transport:
    """送受信の共通インタフェース。write / query はスレッドセーフ。"""

    description = ""

    def __init__(self, write_term: str = "\n", read_term: str = "\n") -> None:
        self._lock = threading.Lock()
        self.write_term = write_term
        self.read_term = read_term

    def write(self, cmd: str) -> None:
        with self._lock:
            log.debug("TX %s: %s", self.description, cmd)
            self._send(cmd)

    def query(self, cmd: str) -> str:
        with self._lock:
            self._discard_input()  # タイムアウト後に遅れて届いた古い応答を捨てる
            log.debug("TX %s: %s", self.description, cmd)
            self._send(cmd)
            resp = self._recv_line()
            log.debug("RX %s: %s", self.description, resp)
            return resp

    def close(self) -> None:  # pragma: no cover - 実装側で上書き
        pass

    # --- 実装側で上書きする ---
    def _send(self, cmd: str) -> None:
        raise NotImplementedError

    def _recv_line(self) -> str:
        raise NotImplementedError

    def _discard_input(self) -> None:
        pass


class SerialTransport(Transport):
    """USB 仮想 COM（Windows 標準ドライバで認識される機種）。"""

    def __init__(self, port: str, *, baudrate: int = 9600, bytesize: int = 8, parity: str = "N",
                 stopbits: float = 1, timeout_s: float = 0.5, write_term: str = "\n",
                 read_term: str = "\n") -> None:
        super().__init__(write_term, read_term)
        import serial  # pyserial

        self.description = port
        self.timeout_s = timeout_s
        try:
            self._ser = serial.Serial(port=port, baudrate=baudrate, bytesize=bytesize, parity=parity,
                                      stopbits=stopbits, timeout=timeout_s, write_timeout=timeout_s)
        except (serial.SerialException, ValueError, OSError) as e:
            raise CommError(f"{port} を開けません: {e}") from e

    def _send(self, cmd: str) -> None:
        try:
            self._ser.write((cmd + self.write_term).encode("ascii"))
            self._ser.flush()
        except Exception as e:  # SerialException / SerialTimeoutException / OSError
            raise CommError(f"{self.description} 送信失敗: {e}") from e

    def _recv_line(self) -> str:
        term = self.read_term.encode("ascii")
        try:
            data = self._ser.read_until(term)
        except Exception as e:
            raise CommError(f"{self.description} 受信失敗: {e}") from e
        if not data.endswith(term):
            raise CommError(f"{self.description} 応答なし（{self.timeout_s} 秒）")
        return data.decode("ascii", errors="replace").strip()

    def _discard_input(self) -> None:
        try:
            self._ser.reset_input_buffer()
        except Exception as e:
            raise CommError(f"{self.description} 受信バッファの初期化に失敗: {e}") from e

    def close(self) -> None:
        try:
            self._ser.close()
        except Exception:
            pass


class SocketTransport(Transport):
    """LAN（生ソケット。SCPI-RAW、多くの機種でポート 5025）。"""

    def __init__(self, host: str, port: int, *, timeout_s: float = 0.5, connect_timeout_s: float = 3.0,
                 write_term: str = "\n", read_term: str = "\n") -> None:
        super().__init__(write_term, read_term)
        self.description = f"{host}:{port}"
        self.timeout_s = timeout_s
        self._buf = b""
        try:
            self._sock = socket.create_connection((host, port), timeout=connect_timeout_s)
        except OSError as e:
            raise CommError(f"{self.description} に接続できません: {e}") from e
        self._sock.settimeout(timeout_s)
        self._sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)

    def _send(self, cmd: str) -> None:
        try:
            self._sock.sendall((cmd + self.write_term).encode("ascii"))
        except OSError as e:
            raise CommError(f"{self.description} 送信失敗: {e}") from e

    def _recv_line(self) -> str:
        term = self.read_term.encode("ascii")
        deadline = time.monotonic() + self.timeout_s
        while term not in self._buf:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise CommError(f"{self.description} 応答なし（{self.timeout_s} 秒）")
            self._sock.settimeout(remaining)
            try:
                chunk = self._sock.recv(4096)
            except socket.timeout:
                continue
            except OSError as e:
                raise CommError(f"{self.description} 受信失敗: {e}") from e
            if not chunk:
                raise CommError(f"{self.description} 接続が切れました")
            self._buf += chunk
        line, self._buf = self._buf.split(term, 1)
        return line.decode("ascii", errors="replace").strip()

    def _discard_input(self) -> None:
        self._buf = b""
        try:
            self._sock.setblocking(False)
            while True:
                chunk = self._sock.recv(4096)
                if not chunk:
                    raise CommError(f"{self.description} 接続が切れました")
        except (BlockingIOError, InterruptedError):
            pass
        except OSError as e:
            raise CommError(f"{self.description} 受信失敗: {e}") from e
        finally:
            try:
                self._sock.settimeout(self.timeout_s)
            except OSError:
                pass

    def close(self) -> None:
        try:
            self._sock.close()
        except OSError:
            pass
