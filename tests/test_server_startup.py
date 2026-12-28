"""启动体验：端口被占用时给人话提示，不抛 traceback（演示现场卡点）。"""

import socket
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ontology_os import server  # noqa: E402


class TestServePortInUse(unittest.TestCase):
    def test_port_in_use_friendly_exit(self):
        old_store = server.STORE
        self.addCleanup(setattr, server, "STORE", old_store)
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        sock.listen(1)
        port = sock.getsockname()[1]
        try:
            with self.assertRaises(SystemExit) as ctx:
                server.serve("127.0.0.1", port, db_path=":memory:")
            self.assertIn("端口已被占用", str(ctx.exception))
            self.assertIn(f"--port {port + 1}", str(ctx.exception))
        finally:
            sock.close()


if __name__ == "__main__":
    unittest.main()
