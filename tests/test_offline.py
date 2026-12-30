import subprocess
import sys
import unittest
from pathlib import Path


class OfflineGuardTests(unittest.TestCase):
    def test_python_child_blocks_network(self):
        guard = Path(__file__).resolve().parents[1] / "scripts" / "offline"
        for expression in ("socket.socket()", "socket.getaddrinfo('localhost', 80)"):
            with self.subTest(expression=expression):
                result = subprocess.run(
                    [sys.executable, "-c", f"import socket; {expression}"],
                    env={"PYTHONPATH": str(guard), "PYTHONNOUSERSITE": "1"},
                    capture_output=True,
                    text=True,
                    timeout=5,
                )
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("Network access blocked in offline verification", result.stderr)
