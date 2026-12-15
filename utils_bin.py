import env_vars
import os

def _dep_dir(package_name: str, model: str = None) -> str:
    """Directory holding the static-analysis dependency logs for a package.

    These are written under the model-slug tree (logs/<model>/extracted_dependencies/
    <pkg>). A legacy flat layout (logs/extracted_dependencies/<pkg>) is used as a
    fallback for older runs.
    """
    model_slug = env_vars.model_slug(model)
    slugged = f"{env_vars.project_path}logs/{model_slug}/extracted_dependencies/{package_name}"
    if os.path.isdir(slugged):
        return slugged
    return f"{env_vars.project_path}logs/extracted_dependencies/{package_name}"

def load_dep(package_name: str, model: str = None):

    dep_dir = _dep_dir(package_name, model)
    activities_processed_logs = os.listdir(dep_dir)
    activities_processed = {}
    for a in activities_processed_logs:
        # The ts token may carry a `-<seq>` suffix (from Logger.current_ts);
        # keep it verbatim for filename reconstruction but sort by its numeric
        # prefix.
        ts = a.split('_')[0]
        activity_name = "_".join(a.split('_')[1:])[:-len('.log')]
        if activity_name == 'general':
            continue
        if activity_name not in activities_processed:
            activities_processed[activity_name] = {'timestamps': [ts]}
        else:
            activities_processed[activity_name]['timestamps'].append(ts)

    for activity_name in activities_processed:

        # debug break
        # if 'CloudContentsListActivity' in activity_name:
        #     print()

        activities_processed[activity_name]['timestamps'] = sorted(
            activities_processed[activity_name]['timestamps'],
            key=lambda t: float(t.split('-')[0])
        )

        with open(f'{dep_dir}/{activities_processed[activity_name]['timestamps'][-1]}_{activity_name}.log', 'r') as file:
            file_str = file.read()

            if '[AFTER AGENT STATE]' not in file_str:
                continue # skip unfinished activities

            segments = file_str.strip().split(env_vars.delimiter)
            activities_processed[activity_name]['tool_calls'] = {}

            last_llm_res = 0
            for i, seg in enumerate(segments):
                splitted = seg.strip().split('\n')

                if splitted[0].startswith('[LLM RESPONSE]'):
                    last_llm_res = i

                if splitted[0].startswith('[MCP TOOL CALL]'):
                    response_seg = segments[i+1].strip().split('\n')
                    activities_processed[activity_name]['tool_calls'][', '.join(splitted[1:])] = '\n'.join(response_seg[1:])

            dep_seg = segments[last_llm_res].strip()
            activities_processed[activity_name]['dependencies'] =  '\n'.join(dep_seg.split('\n')[1:])

    return activities_processed

