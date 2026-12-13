import os
import subprocess
import sys
import tempfile
import time
import unittest

import pytest


@pytest.mark.smoke
class TestSmoke(unittest.TestCase):
    def test_app_startup(self):
        """Packaged app or main.py must initialize MainWindow and enter the Qt event loop."""
        env = os.environ.copy()
        env["VOSE_STARTUP_SMOKE_TEST"] = "1"
        env["QT_QPA_PLATFORM"] = "offscreen"
        env["QT_MEDIA_BACKEND"] = "ffmpeg"
        env["PYTHONUTF8"] = "1"

        if sys.platform == "win32":
            app_path = "dist/VO-SE_vocal_Win.exe"
        elif sys.platform == "darwin":
            app_path = "dist/VO-SE_vocal_Mac.app/Contents/MacOS/VO-SE_vocal_Mac"
        else:
            app_path = "dist/VO-SE_vocal_Linux"

        if not os.path.isfile(app_path):
            self.skipTest(
                "Packaged startup is validated by the release workflow; "
                "this pytest job does not contain the packaged executable."
            )

        cmd = [app_path]

        with tempfile.TemporaryDirectory(prefix="vose-pytest-smoke-") as temp_dir:
            marker_path = os.path.join(temp_dir, "qt-event-loop-ready")
            log_path = os.path.join(temp_dir, "application.log")
            env["VOSE_STARTUP_SMOKE_MARKER"] = marker_path

            popen_options = {}
            if sys.platform == "win32":
                popen_options["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
            else:
                popen_options["start_new_session"] = True

            with open(log_path, "w", encoding="utf-8", errors="replace") as log_handle:
                proc = subprocess.Popen(
                    cmd,
                    env=env,
                    stdin=subprocess.DEVNULL,
                    stdout=log_handle,
                    stderr=subprocess.STDOUT,
                    **popen_options,
                )

                deadline = time.monotonic() + 90.0
                try:
                    while time.monotonic() < deadline and not os.path.isfile(marker_path):
                        returncode = proc.poll()
                        if returncode is not None:
                            log_handle.flush()
                            with open(log_path, "r", encoding="utf-8", errors="replace") as reader:
                                output = reader.read()
                            self.fail(
                                f"Application exited before Qt startup marker "
                                f"(code {returncode}).\\n{output}"
                            )
                        time.sleep(0.25)

                    if not os.path.isfile(marker_path):
                        log_handle.flush()
                        with open(log_path, "r", encoding="utf-8", errors="replace") as reader:
                            output = reader.read()
                        self.fail(
                            "Application did not initialize the Qt event loop within 90 seconds.\\n"
                            f"{output[-12000:]}"
                        )
                    time.sleep(1.0)
                    self.assertIn(proc.poll(), (None, 0))
                finally:
                    _stop_process_tree(proc)


def _stop_process_tree(proc, timeout=5):
    """Stop the smoke-test app without waiting for inherited pipe handles."""
    if proc.poll() is not None:
        return

    if sys.platform == "win32":
        # The packaged Windows app may create child processes. Stop the whole
        # tree so the smoke test does not leave background processes behind.
        try:
            subprocess.run(
                ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=timeout,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            pass

    if proc.poll() is None:
        try:
            proc.terminate()
        except OSError:
            pass

    try:
        proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        try:
            proc.kill()
        except OSError:
            pass
        proc.wait(timeout=timeout)


if __name__ == "__main__":
    unittest.main()
