"""SSH forced command for HP's dedicated, loopback-only inference connection."""

import fcntl
import os
from pathlib import Path
import socket
import subprocess
import sys
import time
from urllib.error import URLError
from urllib.request import ProxyHandler, build_opener


def main():
    ports = {"selfhost-inference": 18602, "selfhost-video": 18605}
    command = os.getenv("SSH_ORIGINAL_COMMAND")
    if sys.argv[1:] != ["spark"] or command not in ports:
        raise SystemExit("Unexpected worker connection")
    port = ports[command]
    video = command == "selfhost-video"
    if not video:
        lock = os.open(Path.home() / ".config/momonong-selfhost/accelerator.lock", os.O_CREAT | os.O_RDWR, 0o600)
        try:
            fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            raise SystemExit("Spark is rendering a video") from None
        os.set_inheritable(lock, True)
    # sshd opens a logind session. This also works after a Spark reboot when
    # its user manager starts on first login and lingering is disabled.
    unit = "selfhost-h3.service" if video else "selfhost-spark.service"
    subprocess.run(["/usr/bin/systemctl", "--user", "start", unit],
                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, check=True, timeout=10)
    local = build_opener(ProxyHandler({}))
    until = time.monotonic() + 5
    while time.monotonic() < until:
        try:
            if video:
                # Probe the listener without reading or forwarding its bearer.
                with socket.create_connection(("127.0.0.1", port), timeout=0.5):
                    break
            else:
                with local.open(f"http://127.0.0.1:{port}/health", timeout=0.5) as reply:
                    if reply.status == 200:
                        break
        except (OSError, URLError):
            pass
        time.sleep(0.1)
    else:
        raise SystemExit("Spark router is unavailable")
    os.execl("/usr/bin/nc", "nc", "127.0.0.1", str(port))


if __name__ == "__main__":
    main()
