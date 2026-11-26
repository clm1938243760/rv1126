"""Expose board HTTPS through the explicitly bound SSH connection on localhost only."""
import select
import socketserver
import paramiko
import threading
from deploy_board import connect

client = connect()
transport = client.get_transport()
transport.set_keepalive(15)


class Handler(socketserver.BaseRequestHandler):
    remote_port = 443
    def handle(self):
        if not transport.is_active(): return
        try:
            channel = transport.open_channel('direct-tcpip', ('127.0.0.1', self.remote_port), self.client_address)
        except (paramiko.SSHException, OSError): return
        try:
            while True:
                ready, _, _ = select.select([self.request, channel], [], [], 5)
                for source in ready:
                    data = source.recv(65536)
                    if not data: return
                    (channel if source is self.request else self.request).sendall(data)
        except (OSError, EOFError): pass
        finally: channel.close()


class Server(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


class VideoHandler(Handler):
    remote_port = 8191


try:
    with Server(('127.0.0.1', 18443), Handler) as server, Server(('127.0.0.1', 8191), VideoHandler) as video:
        threading.Thread(target=video.serve_forever, daemon=True).start()
        print('FORWARD_READY HTTPS 18443 and WebRTC TCP 8191 -> board', flush=True)
        try: server.serve_forever()
        finally: video.shutdown()
finally: client.close()
