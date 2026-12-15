from template_multiple import TemplateMultiple
from datetime import datetime
import subprocess
import traceback
import argparse
import env_vars
import frida
import time
import sys
import os

def kill_app(avd, package_name):
    print(f"Killing app {package_name}")
    subprocess.run(f'adb -s emulator-{avd} shell am force-stop {package_name}', shell=True, capture_output=True, text=True)
    time.sleep(1)

def push_frida(avd):
    root_res = subprocess.run(
        f"adb -s emulator-{avd} push "
        f"{env_vars.project_path}bins/{env_vars.frida_binary_name} /data/local/tmp/frida-server",
        shell=True, capture_output=True, text=True)
    if root_res.returncode == 1:
        print(str(root_res))
        os._exit(1)
    else:
        print("Pushed Frida server!.")
    return root_res

def start_frida(avd):
    res = subprocess.run([f"adb -s emulator-{avd} shell ps -Af | grep frida-server"], shell=True,
                         capture_output=True, text=True)
    if res.stdout:
        split = res.stdout.split('\n')
        for s in split:
            print(s)
            if s.endswith(' frida-server'):
                print(f"Frida server already running on emulator-{avd}")
                return
    print(f"Starting Frida server on {avd}...")
    chmod_res = subprocess.run([f"adb -s emulator-{avd} shell chmod +x /data/local/tmp/frida-server"],
                               shell=True, capture_output=True, text=True)
    if chmod_res.returncode == 1:
        print(str(chmod_res))
        os._exit(1)
    else:
        frida_res = subprocess.Popen(
            ['adb', '-s', f'emulator-{avd}', 'shell', '/data/local/tmp/frida-server', '&'])
        print("Frida server started successfully.")

# $ANDROID_HOME/emulator/emulator -avd Pixel_XL -no-snapshot-save
# adb shell chmod +x /data/local/tmp/frida-server && adb shell /data/local/tmp/frida-server &

def on_message(message, data):
    if message['type'] == 'send':
        print("[*] {0}".format(message['payload']))
    else:
        print(message)

def find_app_process(device, package_name):
    pid = 0
    for a in device.enumerate_applications():
        if a.identifier == package_name:
            return a.pid
    return pid

def attach(device, package_name):
    session = None
    while session is None:
        try:
            process = find_app_process(device, package_name)
            session = dev.attach(process)
            return session
        except Exception as e:
            print("Session ERROR: " + str(e))
            session = None
        time.sleep(1)

def instrument(session, to_instrument):
    try:
        print("Instrumenting...")
        instrumentation = session.create_script(to_instrument)
        instrumentation.on('message', on_message)
        instrumentation.load()
    except Exception as e:
        print("Instrumentation ERROR: " + str(e))

# def log(pkg, msg):
#     with open(f'{env_vars}/results/our_results_{pkg}.log', 'a') as f:
#         f.write(msg)

fast = True
if __name__ == '__main__':

    # Concurrent whole-app instrumentation, launched from run_<tool>_covagent.sh
    # alongside a GUI fuzzer. The .sh owns emulator boot + app install; this
    # process only pushes/starts frida-server, loads the dynamic-edge
    # instrumentation for `tool`, and keeps re-attaching as the app restarts.
    parser = argparse.ArgumentParser(description='Whole-app instrumentation')
    parser.add_argument('package_name', metavar='package_name', type=str)
    parser.add_argument(
        'tool', metavar='tool', type=str,
        help="explorer whose instrumentation set to load (e.g. 'fastbot', 'ape')",
    )
    parser.add_argument(
        '--ready-file', metavar='path', type=str, default=None,
        help='file written once instrumentation has successfully loaded; the '
             'caller blocks on it and aborts the run if this process dies first',
    )
    parser.add_argument(
        '--model', metavar='slug', type=str, default=None,
        help="model whose instrumentation set to load (slug or routed id; "
             "defaults to env_vars.MODEL). Selects the logs/<model> directory.",
    )
    parser.add_argument(
        '--ablation', metavar='name', type=str, default='full',
        help="ablation setting whose instrumentation set to load "
             "('full', 'ablated', ...); selects the binary_instrumentations/<ablation> dir",
    )
    parsed = parser.parse_args()
    package_name = parsed.package_name
    tool = parsed.tool
    ready_file = parsed.ready_file
    model = parsed.model
    ablation = parsed.ablation

    # Legacy multi-emulator parallelism is replaced by parallel Docker
    # containers (one emulator each), so the serial is fixed at emulator-5554.
    avd = '5554'

    # Initialization is hard-fail: if frida can't start or the instrumentation
    # for this package/tool can't be loaded (e.g. missing preprocessing
    # artifacts), exit non-zero WITHOUT writing the ready file so the launching
    # .sh aborts the run instead of fuzzing without instrumentation.
    # The .sh (run_<tool>_covagent.sh) owns emulator boot, `adb root`, and app
    # install; this process only manages frida-server and instrumentation.
    try:
        kill_app(avd, package_name)
        push_frida(avd)
        start_frida(avd)

        dev = frida.get_device(f'emulator-{avd}')
        sesh = attach(dev, package_name)

        prev_pid = find_app_process(dev, package_name)
        time.sleep(1)
        TemplateMultiple.initialize(package_name, tool, model=model, ablation=ablation)
        print('[instrument_whole_app.py]: finished loading instrumentation scripts and mapping outgoing edges.')
        to_instrument = TemplateMultiple.generate_instrumentation()

        # Perform the first instrumentation up front so a failure here is caught
        # during init rather than silently inside the loop.
        if prev_pid != 0:
            instrument(sesh, to_instrument)
    except Exception as e:
        print(f"[instrument_whole_app] Initialization FAILED for "
              f"{package_name} ({tool}): {e}")
        # Print the full traceback so the actual crash site (not just the
        # message) is recorded, then flush stdio. os._exit() skips Python's
        # atexit/buffer-flush, so without these the buffered output (the
        # traceback and any preceding prints) is discarded and the log looks
        # like it froze mid-init.
        traceback.print_exc()
        sys.stdout.flush()
        sys.stderr.flush()
        os._exit(1)

    if ready_file:
        with open(ready_file, 'w') as f:
            f.write('ready\n')
        print(f"[instrument_whole_app] Ready: wrote {ready_file}")

    while True:

        current_pid = find_app_process(dev, package_name)
        if current_pid == 0:
            fast = True
        else:
            fast = False

        dt = datetime.now().strftime("%H:%M:%S")
        print(f"{dt} | Current PID: {current_pid}")
        if current_pid != prev_pid:
            print(f'{dt} | Current PID: {current_pid} different from previous PID: {prev_pid}')
            prev_pid = current_pid
            if current_pid != 0:
                sesh = attach(dev, package_name)
                instrument(sesh, to_instrument)
        if not fast:
            time.sleep(.5)
