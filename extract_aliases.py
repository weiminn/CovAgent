from manifest_parser import Parser
import subprocess
import env_vars
import json
import os
import re

def extract_aliases(package_name):
    apk_path = f'{env_vars.project_path}apks/{packages[package_name]['apk_name']}.apk'
    m_parser = Parser(apk_path)
    manifest = json.loads(m_parser.parse())

    activities = [c['name'] for c in manifest['components'][0]]

    result = subprocess.run([f'aapt dump xmltree {apk_path} AndroidManifest.xml'], shell=True, capture_output=True, text=True)
    manifest_raw = None
    if result.returncode == 0:
        manifest_raw = result.stdout

    aliases = {}
    alias_mode = False
    current_alias = {}
    lines = manifest_raw.splitlines()
    for i, line in enumerate(lines):
        line = line.strip()
        if 'E: activity-alias' in line:
            alias_mode = True
            continue
        else:

            if alias_mode:
                if 'A: android:name' in line:
                    name = re.findall(r'="(\S+)"', line)[0]

                    if name.startswith('.'):
                        name = package_name + name
                    elif '.' not in name:
                        name = package_name + '.' + name

                    current_alias['name'] = name
                elif 'A: android:targetActivity' in line:
                    target = re.findall(r'="(\S+)"', line)[0]

                    if target.startswith('.'):
                        target = package_name + target
                    elif '.' not in target:
                        target = package_name + '.' + target

                    current_alias['target'] = target

            if i == len(lines) - 1:
                break
            if "E: activity" in lines[i+1] or "E: receiver" in lines[i+1] or "E: service" in lines[i+1] or "E: uses-permission" in lines[i+1] or 'E: intent-filter' in lines[i+1] or 'E: provider' in lines[i+1]:
                alias_mode = False
                if current_alias:
                    aliases[current_alias['name']] = current_alias['target']
                continue
    return aliases

if __name__ == "__main__":
    packages = None
    with open(f'{env_vars.project_path}mappings.json') as f:
        packages = json.load(f)

    for package in packages:
        aliases = extract_aliases(package)
        if aliases:
            packages[package]['aliases'] = aliases

    with open(f'{env_vars.project_path}mappings_and_aliases.json', 'w') as f:
        json.dump(packages, f, indent=4)