"""In-sandbox forwarder: 127.0.0.1 TCP -> Unix socket proxy.

Runs inside the bubblewrap sandbox, started by the wrapper in
shell.py before the user's command. git/curl speak HTTP proxy
to 127.0.0.1:3128 (https_proxy env); each connection is piped
to the Unix socket bound in from outside, where netproxy.py
enforces the GitHub allowlist. This script itself decides
nothing about where traffic may go.

Usage: proxy_forwarder.py <unix-socket> <tcp-port> <ready-file>
"""
import os
import selectors
import socket
import sys
import threading


def relay(left, right):
    selector = selectors.DefaultSelector()
    for sock in (left, right):
        sock.setblocking(False)
        selector.register(sock, selectors.EVENT_READ)
    peers = {left: right, right: left}
    try:
        while selector.get_map():
            events = selector.select(timeout=300)
            if not events:
                break
            for key, _ in events:
                try:
                    data = key.fileobj.recv(65536)
                except (BlockingIOError, InterruptedError):
                    continue
                except OSError:
                    return
                if not data:
                    return
                try:
                    peers[key.fileobj].sendall(data)
                except OSError:
                    return
    finally:
        selector.close()
        for sock in (left, right):
            try:
                sock.close()
            except OSError:
                pass


def handle(client, unix_path):
    try:
        upstream = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        upstream.connect(unix_path)
    except OSError:
        client.close()
        return
    relay(client, upstream)


def main():
    unix_path, port, ready_file = sys.argv[1], int(sys.argv[2]), sys.argv[3]
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    listener.bind(("127.0.0.1", port))
    listener.listen(16)
    with open(ready_file, "w", encoding="utf-8") as f:
        f.write("ready\n")
    while True:
        client, _ = listener.accept()
        threading.Thread(target=handle, args=(client, unix_path),
                         daemon=True).start()


if __name__ == "__main__":
    main()
