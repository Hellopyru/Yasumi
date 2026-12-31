import logging
import os
import subprocess
import sys
import tempfile
from typing import Tuple

logger = logging.getLogger(__name__)


class CodeSandbox:
    """Execute Python code in an isolated subprocess with a hard timeout."""

    def __init__(self, timeout_sec: int = 15):
        self.timeout_sec = timeout_sec

    def execute(self, code: str) -> Tuple[bool, str, str]:
        """Run code in a subprocess and return (success, stdout, stderr)."""
        fd, temp_path = tempfile.mkstemp(suffix=".py")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(code)

            process = subprocess.Popen(
                [sys.executable, temp_path],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )

            try:
                stdout, stderr = process.communicate(timeout=self.timeout_sec)
                return process.returncode == 0, stdout, stderr
            except subprocess.TimeoutExpired:
                process.kill()
                stdout, stderr = process.communicate()
                return False, stdout, f"Execution timed out after {self.timeout_sec} seconds."
        except Exception as exc:
            logger.error("Sandbox execution error: %s", exc)
            return False, "", str(exc)
        finally:
            if os.path.exists(temp_path):
                os.remove(temp_path)
