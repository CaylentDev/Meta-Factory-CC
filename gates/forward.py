"""Inside the agent's empty network: pass connections on 127.0.0.1:PORT to the gateway's unix socket.

    python3 -I forward.py PORT SOCKET UID GID
    python3 -I forward.py --loopback-only

Started as root by run_confined.sh, because only root can bring the loopback interface up. It then becomes the agent's
user. Writes one line when it is ready.
"""
import fcntl
import os
import socket
import struct
import sys
import threading


def loopback_up():
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        fcntl.ioctl(s, 0x8914, struct.pack("16sH14x", b"lo", 0x1 | 0x40))  # SIOCSIFFLAGS, IFF_UP | IFF_RUNNING


def pump(source, sink):
    try:
        while data := source.recv(65536):
            sink.sendall(data)
        sink.shutdown(socket.SHUT_WR)
    except OSError:
        for s in (source, sink):
            try:
                s.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass


def serve(client, path):
    with client, socket.socket(socket.AF_UNIX) as upstream:
        try:
            upstream.connect(path)
        except OSError:
            return
        back = threading.Thread(target=pump, args=(upstream, client), daemon=True)
        back.start()
        pump(client, upstream)
        back.join()


def main():
    if sys.argv[1:] == ["--loopback-only"]:
        return loopback_up()
    port, path, uid, gid = int(sys.argv[1]), sys.argv[2], int(sys.argv[3]), int(sys.argv[4])
    loopback_up()
    listener = socket.create_server(("127.0.0.1", port))
    os.setgroups([])
    os.setgid(gid)
    os.setuid(uid)
    print("ready", flush=True)
    while True:
        client, _ = listener.accept()
        threading.Thread(target=serve, args=(client, path), daemon=True).start()


if __name__ == "__main__":
    main()
