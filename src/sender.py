"""通过串口向 GRBL 固件发送 G 代码。依赖 pyserial（可选，仅发送时需要）。"""
from __future__ import annotations

import threading
import time

try:
    import serial
    from serial.tools import list_ports
except Exception:  # pyserial 未安装时，仅影响“直接发送”功能
    serial = None
    list_ports = None


class GrblSender:
    def __init__(self):
        self.ser = None
        self._thread = None
        self._stop = threading.Event()
        self._pause = threading.Event()
        self._pause.clear()

    @staticmethod
    def available():
        return serial is not None

    @staticmethod
    def ports():
        if list_ports is None:
            return []
        return [p.device for p in list_ports.comports()]

    @staticmethod
    def probe_grbl(port: str, baud: int = 115200, timeout: float = 2.5):
        """探测端口是否连着一台 GRBL 设备；是则返回响应文本，否则返回 None。

        不拉高 DTR/RTS（避免 ESP32 反复复位），先读启动横幅，读不到就定期发 '?'
        等 GRBL 的 <状态> 回复。
        """
        if serial is None:
            return None
        ser = None
        try:
            ser = serial.Serial()
            ser.port = port
            ser.baudrate = baud
            ser.timeout = 0.2
            ser.write_timeout = 1.0
            ser.dtr = False
            ser.rts = False
            ser.open()
            deadline = time.time() + timeout
            buf = b""
            last_poll = 0.0
            while time.time() < deadline:
                chunk = ser.read(4096)
                if chunk:
                    buf += chunk
                    text = buf.decode("utf-8", errors="replace")
                    if "Grbl" in text or ("<" in text and ">" in text):
                        return text
                if time.time() - last_poll > 0.6:
                    ser.write(b"?")
                    last_poll = time.time()
            return None
        except Exception:
            return None
        finally:
            if ser is not None:
                try:
                    ser.close()
                except Exception:
                    pass

    @property
    def connected(self):
        return self.ser is not None and self.ser.is_open

    @property
    def busy(self):
        return self._thread is not None and self._thread.is_alive()

    def connect(self, port: str, baud: int = 115200, boot_wait: float = 2.0):
        if serial is None:
            raise RuntimeError("未安装 pyserial，请先执行: pip install pyserial")
        self.disconnect()
        self.ser = serial.Serial(port, baud, timeout=0.2, write_timeout=1.0)
        time.sleep(boot_wait)
        banner = self.ser.read(4096)
        self.ser.reset_input_buffer()
        return banner.decode("utf-8", errors="replace")

    def disconnect(self):
        if self.ser is not None:
            try:
                self.ser.close()
            except Exception:
                pass
            self.ser = None

    def feed_hold(self):
        if self.connected:
            self.ser.write(b"!")

    def cycle_resume(self):
        self._pause.clear()
        if self.connected:
            self.ser.write(b"~")

    def soft_reset(self):
        self._stop.set()
        self._pause.clear()
        if self.connected:
            try:
                self.ser.write(b"!\x18")
            except Exception:
                pass

    def wait_idle(self, timeout: float = 5.0):
        """发送状态查询 '?'，等待机器回到 Idle，用于开始前确认。"""
        if not self.connected:
            return None
        self.ser.write(b"?")
        deadline = time.time() + timeout
        state = None
        while time.time() < deadline:
            line = self.ser.readline().decode("utf-8", errors="replace").strip()
            if line.startswith("<"):
                state = line
            if "Idle" in line:
                return line
        return state

    def query_status(self, timeout: float = 2.0):
        """发送 '?'，返回最新的 <...> 状态行。"""
        if not self.connected:
            raise RuntimeError("未连接机器")
        self.ser.write(b"?")
        deadline = time.time() + timeout
        while time.time() < deadline:
            raw = self.ser.readline().decode("utf-8", errors="replace").strip()
            if raw.startswith("<"):
                return raw
        return ""

    def send_line(self, line: str, timeout: float = 3.0):
        """同步发送一条命令并等待 ok/error，返回固件响应文本。"""
        if not self.connected:
            raise RuntimeError("未连接机器")
        if self.busy:
            raise RuntimeError("正在发送作业中")
        self.ser.write((line + "\n").encode("ascii"))
        deadline = time.time() + timeout
        chunks = []
        while time.time() < deadline:
            raw = self.ser.readline().decode("utf-8", errors="replace").strip()
            if not raw:
                continue
            chunks.append(raw)
            if raw.lower().startswith("ok") or raw.lower().startswith("error") or "ALARM" in raw:
                break
        return " | ".join(chunks)

    def send_job(self, lines, on_progress, on_done):
        """后台线程逐行发送，每行等待 ok；回调从该线程触发。"""
        if not self.connected:
            on_done(False, "未连接机器")
            return
        if self.busy:
            on_done(False, "正在发送中")
            return
        self._stop.clear()
        self._pause.clear()
        self._thread = threading.Thread(
            target=self._worker, args=(list(lines), on_progress, on_done), daemon=True
        )
        self._thread.start()

    def _worker(self, lines, on_progress, on_done):
        total = len(lines)
        try:
            if self.ser is not None:
                self.ser.reset_input_buffer()
            for i, line in enumerate(lines, 1):
                while self._pause.is_set() and not self._stop.is_set():
                    time.sleep(0.05)
                if self._stop.is_set():
                    on_done(False, f"已停止（第 {i}/{total} 行）")
                    return
                self.ser.write((line + "\n").encode("ascii"))
                while True:
                    if self._stop.is_set():
                        on_done(False, f"已停止（第 {i}/{total} 行）")
                        return
                    raw = self.ser.readline().decode("utf-8", errors="replace").strip()
                    if not raw:
                        continue
                    if raw.lower().startswith("ok"):
                        break
                    if raw.lower().startswith("error"):
                        on_done(False, f"固件报错 {raw}（第 {i} 行: {line}）")
                        return
                    if "ALARM" in raw:
                        on_done(False, f"机器报警 {raw}（第 {i} 行）")
                        return
                if i % 5 == 0 or i == total:
                    on_progress(i, total)
            on_done(True, f"发送完成，共 {total} 行")
        except Exception as exc:  # 串口断开等
            on_done(False, f"发送失败: {exc}")
