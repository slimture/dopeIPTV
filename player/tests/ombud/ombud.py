"""Runs the reference programs for the tests under wine, see ombud.rs.

    python3 ombud.py COMMAND...

Starts COMMAND with OMBUD set, and ends when it is finished. Only accepts connections from
this computer, only with the right secret and only the programs in the list.
"""
import os
import secrets
import socket
import struct
import subprocess
import sys
import threading

PROGRAMS = {"ffmpeg", "ffprobe", "openssl", "python3", "cc", "vpxdec", "aomenc", "aomdec", "dav1d", "rav1e", "SvtAv1EncApp"}


def take(connection, size):
    data = b""
    while len(data) < size:
        part = connection.recv(size - len(data))
        if not part:
            raise EOFError
        data += part
    return data


def message(connection):
    kind, size = struct.unpack("<BI", take(connection, 5))
    return kind, take(connection, size)


def serve(connection, secret):
    with connection:
        connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        got, program, *arguments = message(connection)[1].decode().split("\0")
        if not secrets.compare_digest(got, secret):
            return
        # "kor" runs a program that the test itself has just built.
        if program == "kor" and "/target/" in arguments[0] and ".." not in arguments[0]:
            program, *arguments = arguments
        elif program not in PROGRAMS:
            return
        # Windows joins paths with backslashes.
        arguments = [a.replace("\\", "/") if "/target/" in a else a for a in arguments]
        child = subprocess.Popen([program, *arguments], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        lock = threading.Lock()

        def send(kind, data):
            with lock:
                connection.sendall(struct.pack("<BI", kind, len(data)) + data)

        def out(kind, stream):
            try:
                while data := os.read(stream.fileno(), 1 << 16):
                    send(kind, data)
            except OSError:
                child.kill()

        def into():
            try:
                while data := message(connection)[1]:
                    try:
                        child.stdin.write(data)
                        child.stdin.flush()
                    except BrokenPipeError:
                        pass
                try:
                    child.stdin.close()
                except BrokenPipeError:
                    pass
                message(connection)
            except (EOFError, OSError):
                child.kill()  # The one that asked has ended.

        reader = threading.Thread(target=into, daemon=True)
        reader.start()
        readers = [threading.Thread(target=out, args=a) for a in ((1, child.stdout), (2, child.stderr))]
        [r.start() for r in readers]
        [r.join() for r in readers]
        code = child.wait()
        try:
            send(3, bytes([code & 255 or (1 if code else 0)]))
            # If it is closed while something is unread, the answer is thrown away on the way. The one that asked hangs up first.
            connection.shutdown(socket.SHUT_WR)
            reader.join(30)
        except OSError:
            pass


def main():
    secret = secrets.token_hex(16)
    listener = socket.create_server(("127.0.0.1", 0), backlog=100)

    def accept():
        while True:
            connection, _ = listener.accept()
            threading.Thread(target=serve, args=(connection, secret), daemon=True).start()

    threading.Thread(target=accept, daemon=True).start()
    os.environ["OMBUD"] = f"{listener.getsockname()[1]}:{secret}"
    sys.exit(subprocess.call(sys.argv[1:]))


main()
