import env_vars
import os
import re

# Per-activity log filenames are `{current_ts}_{activity_name}[_{iter_ts}].log`
# (see utils_log.Logger), where current_ts is `{time.time()}-{seq}` (no '_') and
# iter_ts is a bare float written by the validation loop for each refinement
# attempt. The canonical/summary log for an activity is the one WITHOUT a
# trailing `_{iter_ts}`; it is where `[Script Validated Successfully!]` and the
# final extracted script land. This regex matches the iteration suffix so we can
# exclude those files.
_ITER_SUFFIX = re.compile(r'_\d+\.\d+$')


def load_instrumentations(
    package_name: str,
    model: str = None,
    ablation: str = 'full',
):
    """Load validated Frida instrumentation scripts for a package.

    Logs live at:
        logs/{model_slug}/binary_instrumentations/{ablation}/{package_name}/

    Args:
        package_name: Android package name (e.g. 'com.sec.android.easyMover').
        model:        Model identifier or slug. Defaults to env_vars.MODEL.
            Routing prefixes / slashes / colons are normalized via
            env_vars.model_slug, so either 'openrouter/deepseek/deepseek-v4-pro'
            or the already-slugged 'openrouter-deepseek-deepseek-v4-pro' works.
        ablation:     Ablation setting name ('full', 'ablated', ...). Matches
            AgentSetting.setting_name and the dir written by agent_bin.

    Returns:
        {activity_name: validated_frida_script} for every activity whose summary
        log contains '[Script Validated Successfully!]'.
    """
    model_slug = env_vars.model_slug(model)
    instr_dir = (
        f"{env_vars.project_path}logs/{model_slug}"
        f"/binary_instrumentations/{ablation}/{package_name}"
    )

    if not os.path.isdir(instr_dir):
        return {}

    # Group the canonical (non-iteration) summary log per activity, keeping the
    # latest by its current_ts prefix in case an activity was re-attempted.
    summary_logs = {}  # activity_name -> (ts_prefix, filename)
    for fname in os.listdir(instr_dir):
        if not fname.endswith('.log'):
            continue

        ts_prefix, sep, remainder = fname.partition('_')
        if not sep:
            continue  # malformed; no activity segment

        activity_name = remainder[:-len('.log')]  # strip trailing '.log'
        if activity_name == 'general':
            continue
        # Skip per-iteration refinement logs (`..._{iter_ts}.log`).
        if _ITER_SUFFIX.search(activity_name):
            continue

        prev = summary_logs.get(activity_name)
        if prev is None or ts_prefix > prev[0]:
            summary_logs[activity_name] = (ts_prefix, fname)

    to_return = {}
    for activity_name, (_, fname) in summary_logs.items():
        print("Reading log file:", f'{instr_dir}/{fname}')

        with open(f'{instr_dir}/{fname}', 'r') as file:
            file_str = file.read()

        if '[Script Validated Successfully!]' not in file_str:
            continue
        
        # Split only on delimiter LINES. `env_vars.delimiter` is a run of 60
        # dashes, which also appears verbatim inside Frida script comments
        # (e.g. `        // -----...-----`). A plain `.split(delimiter)` would
        # therefore shatter the script body itself, truncating the extracted
        # script at its first comment separator. Anchoring to a full line
        # (optional leading/trailing whitespace, nothing else) avoids that.
        delim_line = re.compile(
            rf'^[ \t]*{re.escape(env_vars.delimiter)}[ \t]*$', re.MULTILINE
        )
        segments = delim_line.split(file_str.strip())

        last_llm_res = None
        for i, seg in enumerate(segments):
            splitted = seg.strip().split('\n')
            if splitted[0].startswith(
                '[Validation LLM ENTRY] Extracted Frida Instrumentation Script:'
            ):
                last_llm_res = i

        if last_llm_res is None:
            continue

        dep_seg = segments[last_llm_res].strip()
        print("Found instrumentation for ", activity_name)
        to_return[activity_name] = '\n'.join(dep_seg.split('\n')[1:])

    return to_return
