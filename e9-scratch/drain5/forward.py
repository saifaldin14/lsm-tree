import os, signal, socket, sys, threading
a, b, a_pid = sys.argv[1], sys.argv[2], int(sys.argv[3])
target = [a]
returned = [0]
lock = threading.Lock()
def address(endpoint):
    host, port = endpoint.split("://", 1)[1].rsplit(":", 1)
    return host, int(port)
def pipe(source, sink, from_a):
    try:
        while data := source.recv(1 << 16):
            sink.sendall(data)
            if from_a:
                with lock:
                    returned[0] += len(data)
                    # Large replies are merge results, not the connection handshake.
                    if target[0] == a and returned[0] > (1 << 16):
                        target[0] = b
                        os.kill(a_pid, signal.SIGTERM)
    except OSError:
        pass
    for s in (source, sink):
        try:
            s.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
listener = socket.create_server(("127.0.0.1", 0))
print(f"listening tcp://127.0.0.1:{listener.getsockname()[1]}", flush=True)
while True:
    client, _ = listener.accept()
    with lock:
        chosen = target[0]
    server = socket.create_connection(address(chosen))
    for s in (client, server):
        s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    threading.Thread(target=pipe, args=(client, server, False), daemon=True).start()
    threading.Thread(target=pipe, args=(server, client, chosen == a), daemon=True).start()
