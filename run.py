"""Start the planner on this computer and open it in the default browser."""
import socket
import sys
import threading
import webbrowser

import uvicorn

from backend.main import app


def free_port(preferred=8000):
    for port in (preferred, 0):  # 0 lets the system pick one
        with socket.socket() as s:
            try:
                s.bind(('127.0.0.1', port))
                return s.getsockname()[1]
            except OSError:
                continue
    raise OSError('no free port')


def main():
    port = free_port()
    url = f'http://127.0.0.1:{port}/'
    print(f'Walking Route Planner: {url}\nKeep this window open. Close it to stop the program.', flush=True)
    if '--no-browser' not in sys.argv:
        threading.Timer(1.5, webbrowser.open, [url]).start()
    uvicorn.run(app, host='127.0.0.1', port=port, log_level='warning')


if __name__ == '__main__':
    main()
