"""常駐プログラムとの連絡。1 行ずつの JSON で、依頼に返事をする。

"watch" を送った接続 (Omarchy シェルのプラグイン) は、そのままつなぎ続ける。
"""
import json
import os
import socket
import threading

from .desktop import RUNTIME

PATH = RUNTIME / "dji-vibe-mic/control"


def ask(command, timeout=2.0, **arguments):
    """常駐プログラムが動いていなければ OSError になる。"""
    with socket.socket(socket.AF_UNIX) as s:
        s.settimeout(timeout)
        s.connect(str(PATH))
        s.sendall(json.dumps({"command": command} | arguments).encode() + b"\n")
        with s.makefile() as reply:
            line = reply.readline()
    if not line:
        raise OSError("返事がありません")
    return json.loads(line)


def listen(handle, watch=None):
    """待ち受けを始める。すでに動いているときは None。"""
    PATH.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        ask("status", timeout=1)
        return None
    except (OSError, ValueError):
        PATH.unlink(missing_ok=True)
    server = socket.socket(socket.AF_UNIX)
    server.bind(str(PATH))
    os.chmod(PATH, 0o600)
    server.listen()

    def answer(client):
        with client, client.makefile() as lines:
            try:
                client.settimeout(2)
                request = json.loads(lines.readline())
                if watch and request["command"] == "watch":
                    client.settimeout(None)
                    watch(client, lines)
                    return
                reply = handle(request)
            except (OSError, ValueError, TypeError, KeyError) as error:
                reply = {"error": str(error)}
            try:
                client.sendall(json.dumps(reply, ensure_ascii=False).encode() + b"\n")
            except OSError:
                pass

    def accept():
        while True:
            try:
                client, _ = server.accept()
            except OSError:
                return
            threading.Thread(target=answer, args=(client,), daemon=True).start()

    threading.Thread(target=accept, daemon=True).start()
    return server
