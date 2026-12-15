from datetime import datetime
from itertools import count
from zoneinfo import ZoneInfo
import env_vars
import time
import os

# Pin gen-log timestamps to a fixed wall clock so lines written by the host
# process and lines written inside the Docker validation container (which
# defaults to UTC) read consistently in the same `_general.log` file. Without
# this, datetime.now() picks up each process's ambient TZ and the timestamps
# jump (e.g. host +0800 `01:03:09` vs container UTC `17:05:59`).
GEN_LOG_TZ = ZoneInfo("Asia/Singapore")

class Logger:

    # Process-wide monotonic counter so concurrent loggers created within the
    # same float tick still get unique filenames. itertools.count() is atomic
    # under the GIL, so next() is safe to call from multiple asyncio tasks.
    _seq = count()

    def __init__(self, package_name: str, phase: str, model: str, ablation: str = None):
        """
        Args:
            package_name: Android package name being analyzed.
            phase:        Sub-directory name for the analysis type
                          ('extracted_dependencies' or 'binary_instrumentations').
            model:        Model identifier slug used as the top-level directory
                          (e.g. 'claude-sonnet-4-6', 'deepseek-v4-pro').
            ablation:     Optional ablation setting name inserted between the
                          phase directory and the package directory
                          (e.g. 'full', 'ablated').  Omit for phases that have
                          no ablation variants (extracted_dependencies).
        """
        # Append a sequence suffix so two activities analyzed concurrently never
        # collide on `<ts>_general.log` / `<ts>_<activity>.log`. The `_general`
        # final token is preserved for analyze_app's filename parser.
        self.current_ts = f'{time.time()}-{next(Logger._seq)}'
        self.package_name = package_name
        self.activity_name = None
        self.phase = phase
        self.model = model
        self.ablation = ablation

        log_dir = self._log_dir()
        self.gen_log_path = f'{log_dir}/{self.current_ts}_general.log'
        self.log_path = None

        os.makedirs(log_dir, exist_ok=True)

    def _log_dir(self) -> str:
        base = f'{env_vars.project_path}logs/{self.model}/{self.phase}'
        if self.ablation:
            return f'{base}/{self.ablation}/{self.package_name}'
        return f'{base}/{self.package_name}'

    def set_activity(self, activity_name):
        self.activity_name = activity_name
        self.log_path = f'{self._log_dir()}/{self.current_ts}_{activity_name}.log'

    def write_log(self, s):
        with open(self.log_path, 'a') as log:
            log.write(f'{s}\n')

    def write_gen_log(self, s):
        dt = datetime.now(GEN_LOG_TZ).strftime("%Y-%m-%d-%H-%M-%S")
        # print("Writing to:", self.gen_log_path)
        with open(self.gen_log_path, 'a') as log:
            log.write(f'{dt} | {s}\n')