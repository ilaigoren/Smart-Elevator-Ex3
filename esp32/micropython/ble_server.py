"""BLE GATT server (Nordic UART Service layout) for MicroPython on ESP32.

PC -> ESP32 : write to RX characteristic  (6E400002-...)
ESP32 -> PC : notifications on TX         (6E400003-...)

Frames are UTF-8 JSON terminated by b"\\n" and may span several ATT
packets in both directions.  The IRQ handler only buffers bytes; complete
lines are processed by ``poll()`` from the main loop.
"""
import struct

import bluetooth
from micropython import const

_IRQ_CENTRAL_CONNECT = const(1)
_IRQ_CENTRAL_DISCONNECT = const(2)
_IRQ_GATTS_WRITE = const(3)
_IRQ_MTU_EXCHANGED = const(21)

_FLAG_READ = const(0x0002)
_FLAG_WRITE_NO_RESPONSE = const(0x0004)
_FLAG_WRITE = const(0x0008)
_FLAG_NOTIFY = const(0x0010)

_UART_UUID = bluetooth.UUID("6E400001-B5A3-F393-E0A9-E50E24DCCA9E")
_UART_TX = (bluetooth.UUID("6E400003-B5A3-F393-E0A9-E50E24DCCA9E"), _FLAG_READ | _FLAG_NOTIFY)
_UART_RX = (bluetooth.UUID("6E400002-B5A3-F393-E0A9-E50E24DCCA9E"), _FLAG_WRITE | _FLAG_WRITE_NO_RESPONSE)
_UART_SERVICE = (_UART_UUID, (_UART_TX, _UART_RX))

_MAX_FRAME = 8192


def _ad(adtype, value):
    return struct.pack("BB", len(value) + 1, adtype) + value


class BleUartServer:
    def __init__(self, name, line_handler):
        self._handler = line_handler
        self._ble = bluetooth.BLE()
        self._ble.active(True)
        try:
            self._ble.config(gap_name=name, mtu=247)
        except Exception:
            self._ble.config(gap_name=name)
        self._ble.irq(self._irq)
        ((self._tx, self._rx),) = self._ble.gatts_register_services((_UART_SERVICE,))
        self._ble.gatts_set_buffer(self._rx, 512, True)
        self._conns = set()
        self._mtu = {}
        self._buf = {}
        self._lines = []
        self._adv = _ad(0x01, b"\x06") + _ad(0x09, name.encode())
        self._resp = _ad(0x07, bytes(_UART_UUID))  # complete list of 128-bit UUIDs
        self._advertise()

    def _advertise(self):
        self._ble.gap_advertise(100000, adv_data=self._adv, resp_data=self._resp)

    def _irq(self, event, data):
        if event == _IRQ_CENTRAL_CONNECT:
            conn, _, _ = data
            self._conns.add(conn)
            self._mtu[conn] = 23
            self._buf[conn] = bytearray()
        elif event == _IRQ_CENTRAL_DISCONNECT:
            conn, _, _ = data
            self._conns.discard(conn)
            self._mtu.pop(conn, None)
            self._buf.pop(conn, None)
            self._advertise()
        elif event == _IRQ_MTU_EXCHANGED:
            conn, mtu = data
            self._mtu[conn] = mtu
        elif event == _IRQ_GATTS_WRITE:
            conn, handle = data
            if handle == self._rx and conn in self._buf:
                buf = self._buf[conn]
                buf.extend(self._ble.gatts_read(self._rx))
                while True:
                    i = buf.find(b"\n")
                    if i < 0:
                        break
                    self._lines.append((conn, bytes(buf[:i])))
                    buf[:] = buf[i + 1:]
                if len(buf) > _MAX_FRAME:   # garbage / missing newline
                    buf[:] = b""

    def _send(self, conn, data):
        chunk = max(20, self._mtu.get(conn, 23) - 3)
        for i in range(0, len(data), chunk):
            self._ble.gatts_notify(conn, self._tx, data[i:i + chunk])

    def poll(self):
        """Process queued frames. Returns True if any frame was handled."""
        handled = False
        while self._lines:
            conn, line = self._lines.pop(0)
            if conn in self._conns:
                self._send(conn, self._handler(line))
                handled = True
        return handled
