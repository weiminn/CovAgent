import subprocess
import env_vars
import json
import os

def extract_smali():

    os.chdir(f'{env_vars.project_path}apks')
    apks = [f for f in os.listdir(f'{env_vars.project_path}apks') if f.endswith('.apk')]
    failed = []

    for i, apk in enumerate(apks):
        print(f'Extracting {i}/{len(apks)}: {apk}')
        try:
            res = subprocess.run(
                f"apktool -f d {env_vars.project_path}apks/{apk}",
                shell=True, check=True,
            )
        except subprocess.CalledProcessError as e:
            print("Cannot Extract",e)
            failed.append(apk)

    print("Failed", str(failed))
# extract_smali()

def extract_pkg_name():

    print(os.getcwd())
    apks = [f for f in os.listdir(f'{env_vars.project_path}apks') if os.path.isfile(f'{env_vars.project_path}apks/{f}')]
    to_print = {}
    found_cnt = 0

    print(f"Finding ICCs for {len(apks)} apks")
    for i, apk in enumerate(apks):

        apk_name = apk[:-len('.apk')]
        if apk_name not in os.listdir(f'{env_vars.project_path}ICCBot/results/output'):
            print(f'Extracted ICC not found for {apk_name}')
            continue

        manifest_dir = f'{env_vars.project_path}ICCBot/results/output/{apk_name}/ManifestInfo/'
        print("Processing", i+1, apk)

        if os.path.exists(manifest_dir):

            files = os.listdir(f'{env_vars.project_path}ICCBot/results/output/{apk_name}/ManifestInfo')
            manifest_file = manifest_dir + files[0]
            if os.path.exists(manifest_file):
                with open(manifest_file, 'r') as f:
                    lines = f.readlines()
                    for l in lines:
                        l = l.strip()
                        if l.startswith('- package: '):
                            package_name = l.split()[-1]
                            found_cnt += 1
                            # print(f"{found_cnt}: Package name found in '{apk_name}'")
                            if package_name in to_print:
                                print(f"Package name already in '{apk_name}' extracted from '{to_print[package_name]}'")

                            to_print[package_name] = {'apk_name': apk_name}
                            # print(f"{len(to_print)}: Package name found in '{apk_name}'")
                            break
                    if package_name not in to_print:
                        print("Package Name not found in Manifest of", apk_name)

    print(to_print)
    print(len(to_print))

    with open(f'{env_vars.project_path}mappings.json', 'w') as f:
        json.dump(to_print, f, indent=4)

    icc_apks = [f for f in os.listdir(f'{env_vars.project_path}ICCBot/results/output') if os.path.isdir(f'{env_vars.project_path}ICCBot/results/output/{f}')]
    for icc in icc_apks:
        if not os.path.exists(f'{env_vars.project_path}apks/{icc}.apk'):
            print(f'APK file not found for {icc}')

# extract_pkg_name()