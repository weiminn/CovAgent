from manifest_parser import Parser
import env_vars
import json
import os

if __name__ == '__main__':

    mappings_and_aliases = {}

    with open(f'{env_vars.project_path}mappings_and_aliases.json') as f:
        mappings_and_aliases = json.load(f)

    for package_name in mappings_and_aliases:

        mappings_and_aliases[package_name]['ape'] = {
            'reachable': [],
            'unreachable': [],
        }

        mappings_and_aliases[package_name]['fastbot'] = {
            'reachable': [],
            'unreachable': [],
        }
        
        # mappings_and_aliases[package_name]['llmdroid'] = {
        #     'reachable': [],
        #     'unreachable': [],
        # }

        m_parser = Parser(f'{env_vars.project_path}apks/{mappings_and_aliases[package_name]['apk_name']}.apk')
        manifest = json.loads(m_parser.parse())
        _activities = set([c['name'] for c in manifest['components'][0] if c['type'] == 'Activity'])
        activities = set()
        for a in _activities:
            a = a.split('/')[-1]
            if a.startswith('.'):
                a = package_name + a
            elif '.' not in a:
                a = package_name + '.' + a
            if 'EmmaInstrument' not in a:
                if 'aliases' in mappings_and_aliases[package_name] and a in mappings_and_aliases[package_name]['aliases']:
                    activities.add(mappings_and_aliases[package_name]['aliases'][a])
                else:
                    activities.add(a)

        if 'activities' not in mappings_and_aliases[package_name]:
            mappings_and_aliases[package_name]['activities'] = list(activities)
        
        # start the traversal of the exploration output directory here
        apk_name = mappings_and_aliases[package_name]['apk_name']

        for tool in ['ape', 'fastbot', 'llmdroid']:

            tool_res_dir = os.path.join(env_vars.project_path, 'AndroidAppExplorationBaselines', 'res', tool)

            if not os.path.isdir(tool_res_dir):
                continue

            run_dirs = sorted([
                d for d in os.listdir(tool_res_dir)
                if os.path.isdir(os.path.join(tool_res_dir, d)) and d.isdigit()
            ])

            for run_dir in run_dirs:

                apk_res_dir = os.path.join(tool_res_dir, run_dir, apk_name)

                if not os.path.isdir(apk_res_dir):
                    continue

                # Find sub-run directories whose names contain the tool/result pattern
                sub_run_dirs = []
                for item in os.listdir(apk_res_dir):
                    item_path = os.path.join(apk_res_dir, item)
                    if os.path.isdir(item_path) and f'.apk.{tool}.result.' in item:
                        sub_run_dirs.append(item_path)

                for sub_run_dir in sub_run_dirs:

                    logcat_path = os.path.join(sub_run_dir, 'logcat.log')

                    if not os.path.isfile(logcat_path):
                        continue

                    with open(logcat_path, 'r', encoding='utf-8', errors='ignore') as lf:
                        lines = lf.readlines()

                    for line in lines:
                        line = line.strip()

                        if ' ActivityManager: Displayed ' not in line:
                            continue

                        parts = line.split()
                        if len(parts) < 8:
                            continue

                        activity_name_full = parts[7][:-1]  # strip trailing colon

                        if '/' not in activity_name_full:
                            continue

                        activity_name = activity_name_full.split('/')[-1]

                        if activity_name.startswith('.'):
                            activity_name = package_name + activity_name
                        elif '.' not in activity_name:
                            activity_name = package_name + '.' + activity_name

                        # Resolve alias if applicable
                        if ('aliases' in mappings_and_aliases[package_name]
                                and activity_name in mappings_and_aliases[package_name]['aliases']):
                            real_activity = mappings_and_aliases[package_name]['aliases'][activity_name]
                            if (real_activity not in mappings_and_aliases[package_name][tool]['reachable']
                                    and real_activity in activities):
                                mappings_and_aliases[package_name][tool]['reachable'].append(real_activity)
                        else:
                            if (activity_name not in mappings_and_aliases[package_name][tool]['reachable']
                                    and activity_name in activities):
                                mappings_and_aliases[package_name][tool]['reachable'].append(activity_name)

        # Compute unreachable activities for each tool
        # for tool in ['ape', 'fastbot', 'llmdroid']:
        for tool in ['ape', 'fastbot']:
            reachable_set = set(mappings_and_aliases[package_name][tool]['reachable'])
            mappings_and_aliases[package_name][tool]['unreachable'] = sorted(
                [a for a in activities if a not in reachable_set]
            )

    with open(f'{env_vars.project_path}mappings_aliases_initialexp.json', 'w') as f:
        json.dump(mappings_and_aliases, f, indent=4)
