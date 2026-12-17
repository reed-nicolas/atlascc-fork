"""Linux console, 8N2, including nonstandard baud for the measured default clock."""
import fcntl
import os
import select
import struct
import termios
import time


class UART:
    def __init__(self, device, baud):
        self.fd = os.open(device, os.O_RDONLY | os.O_NOCTTY | os.O_NONBLOCK)
        try:
            fcntl.flock(self.fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            # x86-64 Linux TCGETS2 / TCSETS2 and BOTHER, as in run_kit.py.
            attrs = bytearray(44)
            fcntl.ioctl(self.fd, 0x802c542a, attrs)
            flags = termios.CS8 | termios.CSTOPB | termios.CREAD | termios.CLOCAL | 0x1000
            struct.pack_into('IIII', attrs, 0, 0, 0, flags, 0)
            struct.pack_into('II', attrs, 36, baud, baud)
            fcntl.ioctl(self.fd, 0x402c542b, attrs)
        except BaseException:
            self.close()
            raise

    def clear(self):
        termios.tcflush(self.fd, termios.TCIFLUSH)

    def records(self, seconds, log):
        deadline = time.monotonic() + seconds
        data = bytearray()
        while True:
            left = deadline - time.monotonic()
            if left <= 0 or not select.select([self.fd], [], [], left)[0]:
                raise TimeoutError('UART completion timeout')
            chunk = os.read(self.fd, 65536)
            if not chunk or len(data) + len(chunk) > 1048576:
                raise ValueError('disconnected or excessive UART data')
            log.write(chunk)
            log.flush()
            data.extend(chunk)
            if b'\n' in data and not data.startswith(b'ATLAS STATUS 0 CYCLES '):
                raise ValueError('nonzero status or malformed UART')
            if b'ATLAS COMPLETE' in data and data.endswith(b'\n'):
                return bytes(data)

    def close(self):
        os.close(self.fd)
