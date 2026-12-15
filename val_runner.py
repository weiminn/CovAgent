"""In-container entrypoint for script validation.

Runs INSIDE the validation container (via `docker exec`), under the venv that
has frida + uiautomator2. It boots a fresh emulator (AVD Pixel_2_1, port 5554),
validates one candidate Frida script against the target activity, and prints a
single JSON line `{"success": bool, "error_msgs": [...]}` as its final stdout
line.

The host (docker_emulator.DockerEmulator.exec_val) writes the scratch JSON, runs
this, and parses that JSON line. All write_gen_log / screenshot / logcat output
goes to /repo/logs (the bind-mounted host repo), so it is visible on the host.

Invocation: python val_runner.py /repo/logs/_scratch/<file>.json
"""

import os

# Make sure the container path/identity switches in env_vars trigger even if the
# `-e` flag were ever missing.
os.environ['COVAGENT_IN_CONTAINER'] = '1'

import sys
import json

from utils_log import Logger
from callbacks import Callbacks
from utils_val import ValHelpers


class _Ctx:
    """Minimal stand-in for the ADK CallbackContext that validate_script reads."""
    def __init__(self, package_name, target_activity):
        self.state = {
            'package_name': package_name,
            'target_activity': target_activity,
        }


def main(scratch_path: str) -> int:
    with open(scratch_path, 'r') as f:
        scratch = json.load(f)

    package_name = scratch['package_name']
    target_activity = scratch['target_activity']

    # Rebuild a logger matching the host's identity so the in-container
    # screenshot / logcat filenames correlate with the host general log and land
    # in the same per-package log directory (shared via the /repo bind mount).
    logger = Logger(
        package_name,
        scratch.get('phase', 'binary_instrumentations'),
        scratch.get('model', 'unknown'),
        scratch.get('ablation', 'full'),
    )
    # Force the host's timestamp so all paths match the host activity's logger.
    # The constructor already created a (now-stale) general log under its own ts;
    # recompute gen_log_path + log_path so the in-container emulator/frida status
    # messages append to the SAME per-activity general log the host wrote to.
    logger.current_ts = scratch['current_ts']
    logger.gen_log_path = f'{logger._log_dir()}/{logger.current_ts}_general.log'
    logger.set_activity(target_activity)
    Callbacks.logger = logger

    # Inside the container everything targets the local emulator on port 5554.
    ValHelpers.avd = ('Pixel_2_1', 5554)
    # Ensure we take the in-process path, not a (nonexistent) nested container.
    ValHelpers.container = None

    success, error_msgs = ValHelpers._validate_script_local(
        scratch['script'], _Ctx(package_name, target_activity)
    )

    # Final stdout line MUST be the JSON result.
    print(json.dumps({
        'success': bool(success),
        'error_msgs': [str(m) for m in (error_msgs or [])],
    }))
    return 0


if __name__ == '__main__':
    if len(sys.argv) != 2:
        print(json.dumps({'success': False,
                          'error_msgs': ['val_runner.py: missing scratch path arg']}))
        sys.exit(2)
    try:
        sys.exit(main(sys.argv[1]))
    except Exception as e:
        import traceback
        # Still emit a parseable result so the host doesn't treat it as a crash.
        print(json.dumps({
            'success': False,
            'error_msgs': [f'val_runner fatal: {e}', traceback.format_exc()],
        }))
        sys.exit(1)
