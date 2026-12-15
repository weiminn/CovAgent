"""Host-side lifecycle manager for the per-worker validation container.

Each ProcessPool worker owns one long-lived container (named `covagent-<pid>`)
created from `env_vars.covagent_image`. The container is a passive shell
(`tail -f /dev/null`); script validation is dispatched into it on demand via
`docker exec`, which runs `val_runner.py` against the container's own emulator
(AVD `Pixel_2_1`, port 5554). The host repo is bind-mounted at
`env_vars.container_project_path` (`/CovAgent`), so screenshots/logcat written
in-container land directly in the host `logs/` tree.

All `docker` CLI knowledge lives here; ValHelpers / callbacks never shell out to
docker themselves.
"""

import subprocess
import json
import re
import env_vars


def container_name(package_name: str, activity_name: str) -> str:
    """Derive a Docker-legal container name from the package + activity under test:
    `covagent-<package>-<activity>`.

    Docker names must match `[a-zA-Z0-9][a-zA-Z0-9_.-]*`. Dots are legal and kept
    (so the readable fully-qualified activity name survives); any other illegal
    char (notably '/' and ':') is replaced with '-', runs of '-' are collapsed,
    and the result is truncated to a safe length.
    """
    raw = f'covagent-{package_name}-{activity_name}'
    # Replace any char outside the legal set with '-'.
    safe = re.sub(r'[^a-zA-Z0-9_.-]', '-', raw)
    # Collapse runs of '-' and trim a leading/trailing '-' or '.'.
    safe = re.sub(r'-{2,}', '-', safe).strip('-.')
    # 'covagent' is alnum, so the first char is always valid. Truncate for safety
    # (Docker tolerates long names, but keep well under any limit).
    return safe[:200]


class DockerEmulator:

    # In-container path to the venv interpreter that has frida + uiautomator2.
    VENV_PYTHON = '/home/hostuser/venv/bin/python'
    # Generous: cold emulator boot (~35s) + app install + hook + screencap.
    EXEC_TIMEOUT = 240

    def __init__(self, name: str):
        self.name = name

    def start(self):
        """Create (idempotently) and start the long-lived idle container."""
        # Remove any stale container of the same name first.
        subprocess.run(
            ['docker', 'rm', '-f', self.name],
            capture_output=True, text=True,
        )
        res = subprocess.run(
            [
                'docker', 'run', '-d',
                '--name', self.name,
                '--device', '/dev/kvm',
                '--group-add', str(env_vars.docker_kvm_gid),
                '-e', 'COVAGENT_IN_CONTAINER=1',
                '-v', f'{env_vars.project_path}:{env_vars.container_project_path}',
                '-w', env_vars.container_project_path,
                env_vars.covagent_image,
                'tail', '-f', '/dev/null',
            ],
            capture_output=True, text=True,
        )
        if res.returncode != 0:
            raise RuntimeError(
                f'Failed to start container {self.name}: {res.stderr.strip()}'
            )
        return self

    def exec_val(self, scratch_rel: str) -> dict:
        """Run one validation inside the container.

        Args:
            scratch_rel: repo-relative path to the scratch JSON describing the
                         candidate script + target activity.

        Returns:
            {'success': bool, 'error_msgs': [...]} — never raises for a failed
            validation; emulator/exec problems are folded into a failure result
            so the owning worker keeps processing the queue.
        """
        try:
            res = subprocess.run(
                [
                    'docker', 'exec', self.name,
                    self.VENV_PYTHON,
                    f'{env_vars.container_project_path}val_runner.py',
                    f'{env_vars.container_project_path}{scratch_rel}',
                ],
                capture_output=True, text=True,
                timeout=self.EXEC_TIMEOUT,
            )
        except subprocess.TimeoutExpired:
            return {
                'success': False,
                'error_msgs': [
                    f'Validation timed out after {self.EXEC_TIMEOUT}s in '
                    f'container {self.name}.'
                ],
            }

        # val_runner.py prints the result as a JSON line `{"success": ...}`.
        # It is NOT necessarily the LAST stdout line: Frida's async on_message
        # callback (utils_val.ValHelpers ... print(message)) emits single-quoted
        # Python dict reprs like `{'type': 'send', 'payload': '...'}` that can
        # flush to stdout AFTER val_runner prints its result (the Frida session
        # outlives main()). So we scan from the end but (a) skip lines that are
        # not valid JSON instead of bailing out, and (b) require the parsed
        # object to carry the `success` key, so a stray dict repr can never be
        # mistaken for the result (which previously produced a false failure and
        # kept the refinement loop running after a successful launch).
        for line in reversed(res.stdout.strip().splitlines()):
            line = line.strip()
            if not (line.startswith('{') and line.endswith('}')):
                continue
            try:
                parsed = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(parsed, dict) and 'success' in parsed:
                return parsed

        return {
            'success': False,
            'error_msgs': [
                f'Could not parse validation result from container {self.name} '
                f'(exit {res.returncode}).',
                f'stdout: {res.stdout[-2000:]}',
                f'stderr: {res.stderr[-2000:]}',
            ],
        }

    def stop(self):
        """Tear the container down (called at worker exit)."""
        subprocess.run(
            ['docker', 'rm', '-f', self.name],
            capture_output=True, text=True,
        )
