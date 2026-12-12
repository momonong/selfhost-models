"""SSH forced command for HP's dedicated, loopback-only inference connection."""

import os
import socket
import subprocess
import sys
import time


def main():
    if sys.argv[1:] != ["spark"] or os.getenv("SSH_ORIGINAL_COMMAND") != "selfhost-video":
        raise SystemExit("Expected the private video connection")
    port = 18605
    unit = "selfhost-h3.service"
    subprocess.run(["/usr/bin/systemctl", "--user", "start", unit],
                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, check=True, timeout=10)
    until = time.monotonic() + 5
    while time.monotonic() < until:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.5):
                break
        except OSError:
            pass
        time.sleep(0.1)
    else:
        raise SystemExit("Spark video worker is unavailable")
    os.execl("/usr/bin/nc", "nc", "127.0.0.1", str(port))


if __name__ == "__main__":
    main()
