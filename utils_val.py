from callbacks import Callbacks
from threading import Thread
import uiautomator2 as u2
from utils_log import *
import template_single
from env_vars import *
import env_vars
import subprocess
import signal
import frida
import time
import os

class EmulatorFatal(Exception):
    """Raised instead of os._exit() when the emulator/adb is unrecoverable, so a
    long-lived worker process (host) or the in-container validator can unwind
    cleanly and report a failed validation rather than hard-killing the process.
    """
    pass

class ValHelpers(Callbacks):

    avd = None

    # Set per worker process (in agent_bin.worker_init) to the name of the
    # container this process dispatches validations into. None => legacy
    # in-process host-emulator path.
    container = None

    @staticmethod
    def kill_emulator():
        ValHelpers.logger.write_gen_log("Killing emulator...")
        # subprocess.run('adb devices | grep emulator | cut -f1 | while read line; do adb -s $line emu kill; done', shell=True, capture_output=True, text=True)
        subprocess.run(f'adb -s emulator-{ValHelpers.avd[1]} emu kill', shell=True, capture_output=True, text=True)
        time.sleep(3)
        ValHelpers.logger.write_gen_log(f"Killed emulator.")
        ValHelpers.avd_port = None

    @staticmethod
    def exit():
        ValHelpers.kill_emulator()
        raise EmulatorFatal("Emulator/adb is unrecoverable; aborting this validation.")
    
    @staticmethod
    def adb_root():
        root_res = subprocess.run([f"adb -s emulator-{ValHelpers.avd[1]} root"], shell=True, capture_output=True, text=True)
        return root_res

    @staticmethod
    def install_app(package_name):
        root_res = None
        attempt = 0
        while not root_res or root_res.returncode != 0:
            if attempt > 5:
                ValHelpers.exit()

            if root_res:
                ValHelpers.logger.write_gen_log(f"Output from install command: {root_res.stdout} | {root_res.stderr}")

            attempt += 1
            try:
                ValHelpers.logger.write_gen_log(f"Installing {package_name}")
                root_res = subprocess.run(
                    f"adb -s emulator-{ValHelpers.avd[1]} install "
                    f"{env_vars.project_path}apks/{env_vars.apks[package_name]['apk_name']}.apk",
                    shell=True, capture_output=True, text=True,
                    timeout=180
                )

                if root_res.returncode != 0:
                    ValHelpers.logger.write_gen_log(f"Cannot install app; uninstalling existing app: {package_name}")
                    uninstall_res = subprocess.run(
                        f"adb -s emulator-{ValHelpers.avd[1]} uninstall {package_name}",
                        shell=True, capture_output=True, text=True,
                        timeout=60
                    )

            except Exception as e:
                root_res = None
                ValHelpers.logger.write_gen_log("Cannot install app; restarting AVD")
                ValHelpers.logger.write_gen_log(str(e))
                ValHelpers.restart_avd()
        ValHelpers.logger.write_gen_log(f"Successfully installed {package_name}.")
        return root_res

    @staticmethod
    def push_frida():
        root_res = subprocess.run(
            f"adb -s emulator-{ValHelpers.avd[1]} push "
            f"{env_vars.project_path}bins/{env_vars.frida_binary_name} /data/local/tmp/frida-server",
            shell=True, capture_output=True, text=True)
        if root_res.returncode != 0:
            ValHelpers.exit()
        else:
            ValHelpers.logger.write_gen_log("Pushed Frida server!.")
        return root_res

    @staticmethod
    def start_frida():
        res = subprocess.run([f"adb -s emulator-{ValHelpers.avd[1]} shell ps -Af | grep frida-server"], shell=True, capture_output=True, text=True)
        if res.stdout:
            split = res.stdout.split('\n')
            for s in split:
                print(s)
                if s.endswith(' frida-server'):
                    ValHelpers.logger.write_gen_log(f"Frida server already running on {ValHelpers.avd}")
                    return
        ValHelpers.logger.write_gen_log(f"Starting Frida server on {ValHelpers.avd}...")
        chmod_res = subprocess.run([f"adb -s emulator-{ValHelpers.avd[1]} shell chmod +x /data/local/tmp/frida-server"], shell=True, capture_output=True, text=True)
        if chmod_res.returncode != 0:
            ValHelpers.logger.write_gen_log(str(chmod_res))
            ValHelpers.exit()
        else:
            frida_res = subprocess.Popen(['adb', '-s', f'emulator-{ValHelpers.avd[1]}', 'shell', '/data/local/tmp/frida-server', '&'])
            ValHelpers.logger.write_gen_log("Frida server started successfully.")
    
    @staticmethod
    def restart_avd():
    
        attempts = 1
        max_attempts = 3
    
        while attempts < max_attempts:

            ValHelpers.kill_emulator()
    
            # run `./emulator -avd Pixel_XL -no-snapshot-load` once
            # to do a fresh start and then save state on exit
    
            ValHelpers.logger.write_gen_log(f"Starting emulator attempt #{attempts}")
            emu_cmd = [
                env_vars.emulator_dir + env_vars.emulator_bin,
                '-port', str(ValHelpers.avd[1]),
                '-avd', ValHelpers.avd[0],

                # load state at start but do not save state on exit; buggy with multiple parallel emulators!
                # '-no-snapshot-save',

                # slow but fresh start, takes around 30 seconds for 9.0 and 15 seconds for 10.0
                '-no-snapshot',
                '-wipe-data'
            ]
            # Inside the validation container there is no display/audio and we
            # rely on software GPU; add headless flags.
            if os.environ.get('COVAGENT_IN_CONTAINER') == '1':
                emu_cmd += ['-no-window', '-no-audio', '-no-boot-anim',
                            '-gpu', 'swiftshader_indirect']
            process = subprocess.Popen(emu_cmd) # non-blocking
    
            waited = 0
            while True:
                boot_res = subprocess.run([f"adb -s emulator-{ValHelpers.avd[1]} shell getprop sys.boot_completed | tr -d '\r'"], shell=True, capture_output=True, text=True) # blocking
                time.sleep(1)
    
                if boot_res.stdout.startswith('1'):
                    ValHelpers.logger.write_gen_log(f"Done booting emulator-{ValHelpers.avd}.")
                    ValHelpers.adb_root()
                    time.sleep(3)
                    ValHelpers.push_frida()
                    ValHelpers.start_frida()
                    return
                # Headless cold boot with swiftshader inside a container is
                # slower than a host emulator; allow more time there.
                boot_limit = 90 if os.environ.get('COVAGENT_IN_CONTAINER') == '1' else 35
                if waited > boot_limit:
                    ValHelpers.logger.write_gen_log(f"Failed to boot emulator-{ValHelpers.avd[1]}.")
                    ValHelpers.kill_emulator()
                    break
    
                waited += 1
    
            attempts += 1
    
        ValHelpers.logger.write_gen_log(f"Failed to start emulator in {max_attempts} attempts.")
        ValHelpers.exit()
    
    @staticmethod
    def kill_app(package_name):
        ValHelpers.logger.write_log(f"Killing app {package_name}")
        subprocess.run(f'adb -s emulator-{ValHelpers.avd[1]} shell am force-stop {package_name}', shell=True, capture_output=True, text=True)
        time.sleep(1)
    
    @staticmethod
    def start_app(package_name):
        main_activity = env_vars.apks[package_name]['main'][0]
        ValHelpers.logger.write_gen_log(f"Starting app {package_name} with main activity: {main_activity}")
        subprocess.run(['adb',  '-s', f'emulator-{ValHelpers.avd[1]}', 'shell', 'am', 'start', '-n', f'{package_name}/{main_activity}'])
        time.sleep(2)
    
    @staticmethod
    def test_frida_script(package_name, script, error_msgs):

        ValHelpers.logger.write_gen_log(f"Hooking {package_name}")
    
        device = None
        pid = None
        session = None
        while device is None or pid is None or session is None:
            try:
                # NEED TO SPECIFY WHICH EMULATOR INSTANCE!
                device = frida.get_device(f'emulator-{ValHelpers.avd[1]}')
                pid = device.spawn([package_name])
                session = device.attach(pid)
            except Exception as e:
                ValHelpers.logger.write_gen_log(f"Failed to attach app {package_name} on emulator-{ValHelpers.avd[1]}: {str(e)}")
                ValHelpers.exit()
    
        def trigger_button():
            d = u2.connect(f'emulator-{ValHelpers.avd[1]}')
            btn = d(description="btnTestTransition")
    
            attempt = 0
            while attempt <= 3:
                attempt += 1
                try:
                    if btn.exists:
                        ValHelpers.logger.write_gen_log("Clicking button.")
                        btn.click()
                        return True
                    else:
                        ValHelpers.logger.write_gen_log("Button not found. Trying again. Attempt #" + str(attempt))
                except Exception as e:
                    ValHelpers.logger.write_gen_log("Button not found. Trying again. Attempt #" + str(attempt))
                time.sleep(1)
            return False
    
        # global error_msgs
        def on_message(message, data):
            ValHelpers.logger.write_gen_log(f"Received message: {message}")
            print(message)
            if message['type'] == 'error':
                error_msgs.append(message['stack'])
                # cannot capture console.log messages inside this hook readily
                # need to instrument console.log = function(message) { send(message); };
    
            elif message['type'] == 'send':
    
                if 'Custom dialog with multiple buttons shown successfully.' in message['payload']:

                    # close version dialog box first!
                    d = u2.connect(f'emulator-{ValHelpers.avd[1]}')
                    if d(textContains="This app was built for an older version of Android and may not work properly.").exists:
                        ValHelpers.logger.write_gen_log("SDK Deprecation Dialog detected.")

                        # Click "OK" button
                        if d(text="OK").exists:
                            d(text="OK").click()
                            ValHelpers.logger.write_gen_log("Clicked SDK Depreciation Dialog's OK.")
                        else:
                            ValHelpers.logger.write_gen_log("SDK Deprecation Dialog OK button not found.")
                    # else:
                    #     print("Dialog not detected.")

                    trigger_res = trigger_button()
    
                if message['payload'].startswith('[-]') or message['payload'].startswith('[!]'):
                    if message['payload'] not in error_msgs:
                        error_msgs.append(message['payload'])
    
        instrumentation = None
        try:
            to_instrument = template_single.instrument_test_dialog_activity(
                env_vars.apks[package_name]['main'][1],
                script
            )
            # ValHelpers.logger.write_gen_log(f"{to_instrument}")
            instrumentation = session.create_script(to_instrument)
            # ValHelpers.logger.write_gen_log(f"To instrument: \n{to_instrument}")
            instrumentation.on('message', on_message)
            instrumentation.load()
    
            # how to make sure the app starts at the main activity?
            device.resume(pid)
    
            # wait for error messages to come
            time.sleep(10)
    
        except Exception as e:
            error_msgs.append("Instrumentation Error: " + str(e))
            ValHelpers.logger.write_gen_log("Instrumentation Error: " + str(e))
    
        finally:
            if instrumentation and not instrumentation.is_destroyed:
                ValHelpers.logger.write_gen_log("Unloading instrumentation...")
                instrumentation.unload()
            ValHelpers.logger.write_gen_log("Detaching session...")
            session.detach()
    
    @staticmethod
    def dismiss_permission_dialog(package_name):
        """A runtime-permission dialog (ALLOW/DENY) is hosted by the system
        PackageInstaller, not by the app, so `get_current_activity` reports it
        as `None` / non-target even though the target activity is alive right
        behind it. Detect such a dialog and grant it so the target activity is
        revealed and can be evaluated correctly.

        Returns True if a permission dialog was found and dismissed (so the
        caller can re-read the current activity), False otherwise.
        """
        try:
            d = u2.connect(f'emulator-{ValHelpers.avd[1]}')
        except Exception as e:
            ValHelpers.logger.write_gen_log(f"Could not connect uiautomator2 to dismiss permission dialog: {e}")
            return False

        # The permission dialog is owned by the system permission controller,
        # whichever package implements it on this image.
        permission_packages = (
            'com.google.android.permissioncontroller',
            'com.android.permissioncontroller',
            'com.android.packageinstaller',
        )

        dismissed = False
        # A single grant flow can chain multiple permission dialogs; loop until
        # no more are present (bounded so we never spin forever).
        for _ in range(5):
            try:
                current_pkg = d.app_current().get('package')
            except Exception:
                current_pkg = None

            # The resource-id of the allow button is stable across the
            # PackageInstaller / permissioncontroller variants.
            allow_btn = d(resourceId='com.android.permissioncontroller:id/permission_allow_button')
            if not allow_btn.exists:
                allow_btn = d(resourceId='com.android.packageinstaller:id/permission_allow_button')

            is_permission_dialog = current_pkg in permission_packages or allow_btn.exists
            if not is_permission_dialog:
                break

            ValHelpers.logger.write_gen_log(
                f"Permission dialog detected (owner: {current_pkg}); granting it.")

            if allow_btn.exists:
                allow_btn.click()
            else:
                # Fall back to matching the visible button text. Different
                # Android images label it ALLOW / "Allow only while using the
                # app" / "While using the app".
                clicked = False
                for label in ('ALLOW', 'Allow', 'While using the app',
                              'Allow only while using the app', 'Only this time'):
                    btn = d(textMatches=f'(?i){label}')
                    if btn.exists:
                        btn.click()
                        clicked = True
                        break
                if not clicked:
                    ValHelpers.logger.write_gen_log("Permission dialog Allow button not found; giving up.")
                    break

            dismissed = True
            time.sleep(1.5)

        return dismissed

    @staticmethod
    def get_current_activity(package_name):
        res = subprocess.run(

            # does not work for Android API 29
            # f'adb -s emulator-{ValHelpers.avd[1]} shell dumpsys window displays | grep -E "mCurrentFocus"',

            # for API 28
            f'adb -s emulator-{ValHelpers.avd[1]} shell "dumpsys window windows | grep -E \'mCurrentFocus|mFocusedApp\'"',

            shell=True, capture_output=True, text=True)

        if res.returncode == 0:

            # out = res.stdout.strip()
            # if package_name in out:
            #     current_activity = out[out.find('/') + 1:-1]
            #     return current_activity, out
            # return None, out

            out = res.stdout.strip()
            split = out.splitlines()
            line = split[0].strip()

            to_return = None

            if package_name in line:
                current_activity = line[out.find('/') + 1:-1]
                if current_activity.startswith('.'):
                    current_activity = package_name + current_activity
                to_return = current_activity

            # obscured by dialog
            elif '/' not in line:
            # elif 'DeprecatedTargetSdkVersion' in line:
                line2 = split[1].strip()
                terms = line2.split()
                for t in terms:
                    if package_name in t:
                        if '/' in t:
                            activity_name = t.split('/')[-1]
                            if activity_name.startswith('.'):
                                activity_name = package_name + activity_name
                            elif '.' not in activity_name:
                                activity_name = package_name + '.' + activity_name
                            to_return = activity_name
                            break
            if to_return:
                if 'aliases' in apks[package_name] and to_return in apks[package_name]['aliases']:
                    return apks[package_name]['aliases'][to_return], res.stdout
                return to_return, res.stdout

            # old; only checks the first line
            # if package_name in line:
            #     current_activity = line[out.find('/') + 1:-1]
            #     return current_activity, line

        return None, res.stdout
    
    @staticmethod
    def screen_cap(package_name, target_activity, activity_name):
        ts = time.time()
        # Use the logger's resolved directory (logs/<model>/<phase>/<ablation>/<pkg>)
        # so the file lands alongside the other per-activity logs and the dir exists.
        out_dir = ValHelpers.logger._log_dir()
        subprocess.run(f'adb -s emulator-{ValHelpers.avd[1]} shell screencap -p /sdcard/{activity_name}_{ts}.png', shell=True, capture_output=True, text=True)
        subprocess.run(f'adb -s emulator-{ValHelpers.avd[1]} pull /sdcard/{activity_name}_{ts}.png {out_dir}/{ValHelpers.logger.current_ts}_{target_activity}_{ts}_{activity_name}.png', shell=True, capture_output=True, text=True)
        subprocess.run(f'adb -s emulator-{ValHelpers.avd[1]} shell rm /sdcard/{activity_name}_{ts}.png', shell=True, capture_output=True, text=True)

    @staticmethod
    def start_logcat(package_name, activity_name):
        subprocess.run([f'adb -s emulator-{ValHelpers.avd[1]} logcat -c;'], shell=True, capture_output=True, text=True, timeout=5)

        out_dir = ValHelpers.logger._log_dir()
        output_file = open(
            f'{out_dir}/{ValHelpers.logger.current_ts}_{activity_name}_{time.time()}.log', 'a')
        process = subprocess.Popen(
            [
                'adb',  '-s', f'emulator-{ValHelpers.avd[1]}', 
                'logcat', '-v', 'raw', '-e', package_name,
            ],
            stdout=output_file, preexec_fn=os.setsid
        )
    
        return process, output_file
    
    @staticmethod
    def stop_logcat(process, output_file, target_activity):
        os.killpg(os.getpgid(process.pid), signal.SIGTERM)
        output_file.close()
    
        with open(output_file.name, 'r') as f:
            lines = f.readlines()
    
            onCreate_line = None
            stack_top = None
            for i in range(len(lines)-1, -1, -1):
                if onCreate_line:
                    if not lines[i].startswith('\t'):
                        if 'WindowLeaked' in lines[i]:
                            onCreate_line = None
                            continue
                        print("Found top of stack: " + lines[i])
                        stack_top = i
                        break
                else:
                    if '\tat ' in lines[i] and '.onCreate(' in lines[i]:
                        print("Found onCreate at: " + lines[i])
                        onCreate_line = i
    
            if onCreate_line and stack_top:
                return "Stack trace of exception found inside Logcat:\n" +  "".join(lines[stack_top: onCreate_line+1])
    
            for line in lines:
                if "Exception" in line and target_activity in line:
                    return "Exception found inside Logcat:\n" +  line
    
            return "Cannot find relevant exception stack trace inside Logcat output."
    
    @staticmethod
    def validate_script(script, callback_context):
        """Dispatcher: when Docker mode is on (and we are not already running
        inside a validation container), spin up a fresh container for THIS single
        validation and run the emulator inside it; otherwise fall back to the
        legacy in-process host-emulator path. The in-container validator itself
        calls `_validate_script_local`.
        """
        if env_vars.use_docker and \
                os.environ.get('COVAGENT_IN_CONTAINER') != '1':
            return ValHelpers._validate_script_docker(script, callback_context)
        return ValHelpers._validate_script_local(script, callback_context)

    @staticmethod
    def _validate_script_docker(script, callback_context):
        """Host-side, fully isolated per-validation dispatch.

        Every call starts a BRAND-NEW container (with its own emulator inside),
        runs exactly one launch attempt against the target activity via
        `val_runner.py`, then kills the container. This guarantees each validation
        is perfectly isolated from every other.

        The container is named `covagent-<package>-<activity>` (sanitized to a
        Docker-legal name). Because the work pool is a flat list of DISTINCT
        (package, activity) pairs processed by a single worker each, and one
        activity's refinement loop runs sequentially, the same name is never
        started concurrently — so the `docker rm -f` inside `start()` cannot tear
        down a sibling's live container.

        Imported lazily to avoid a Docker dependency on the legacy/host path.
        """
        import json
        from docker_emulator import DockerEmulator, container_name

        logger = ValHelpers.logger
        package_name = callback_context.state['package_name']
        target_activity = callback_context.state['target_activity']
        scratch = {
            'package_name': package_name,
            'target_activity': target_activity,
            'script': script,
            # Propagate the host logger identity so in-container screenshot /
            # logcat filenames correlate with the host general log, and land in
            # the same per-package log directory via the bind mount.
            'current_ts': logger.current_ts,
            'phase': logger.phase,
            'model': logger.model,
            'ablation': logger.ablation,
        }

        scratch_dir = f'{env_vars.project_path}logs/_scratch'
        os.makedirs(scratch_dir, exist_ok=True)
        scratch_rel = f'logs/_scratch/{os.getpid()}_{time.time()}.json'
        scratch_abs = f'{env_vars.project_path}{scratch_rel}'
        with open(scratch_abs, 'w') as f:
            json.dump(scratch, f)

        name = container_name(package_name, target_activity)
        dm = DockerEmulator(name)

        logger.write_gen_log(
            f"Starting fresh container {name} for validation of "
            f"{target_activity} via {scratch_rel}")
        try:
            dm.start()
            result = dm.exec_val(scratch_rel)
        finally:
            # Always kill the container and clean up the scratch file so each
            # launch attempt leaves nothing behind.
            dm.stop()
            logger.write_gen_log(f"Killed container {name}.")
            try:
                os.remove(scratch_abs)
            except OSError:
                pass

        return bool(result.get('success')), list(result.get('error_msgs', []))

    @staticmethod
    def _validate_script_local(script, callback_context):

        package_name = callback_context.state['package_name']
        target_activity = callback_context.state['target_activity']

        try:
            ValHelpers.restart_avd()
            ValHelpers.install_app(package_name)
            ValHelpers.kill_app(package_name)

            process, output_file = ValHelpers.start_logcat(package_name, target_activity)

            error_msgs = []
            t = Thread(target=ValHelpers.test_frida_script, args=(package_name, script, error_msgs))
            t.start()

            # wait for error messages to come
            ValHelpers.logger.write_gen_log("Waiting for messages...")
            time.sleep(11) # 11 for irl, 50 for debug
            exception = ValHelpers.stop_logcat(process, output_file, target_activity)

            # A runtime-permission dialog (ALLOW/DENY) can sit in front of the
            # freshly-launched target activity. It is owned by the system
            # permission controller, so the current activity reads as None/non-
            # target until we grant it. Dismiss it, then re-read.
            if ValHelpers.dismiss_permission_dialog(package_name):
                ValHelpers.logger.write_gen_log("Dismissed permission dialog; re-reading current activity.")
                time.sleep(1)

            current_activity, res = ValHelpers.get_current_activity(package_name)
            ValHelpers.logger.write_gen_log(f"Current activity: {current_activity}")
            ValHelpers.screen_cap(package_name, target_activity, current_activity)
            ValHelpers.kill_app(package_name)
            ValHelpers.kill_emulator()

            if current_activity == target_activity:
                ValHelpers.logger.write_gen_log(f"SUCCESSFULLY LAUNCHED {target_activity}")
                return True, error_msgs

            ValHelpers.logger.write_gen_log(f"The transition to {target_activity} did not happen.")
            error_msgs.append(f"The transition to {target_activity} did not happen.")
            ValHelpers.logger.write_gen_log(f"Get current activity result: {str(res)}")
            if res:
                if "Application Error" in res:
                    error_msgs.append("App crashed!")
            error_msgs.append(exception)

            ValHelpers.logger.write_gen_log("Unabridged Logcat File at: " + str(output_file.name))
            ValHelpers.logger.write_gen_log("Validation Feedback: ")
            if len(error_msgs) > 0:
                for m in error_msgs:
                    ValHelpers.logger.write_gen_log(str(m))
            else:
                ValHelpers.logger.write_gen_log('No errors found.')

            return False, error_msgs

        except EmulatorFatal as e:
            # Don't hard-kill the process (as the old os._exit did); report a
            # failed validation so the caller/worker can continue.
            ValHelpers.logger.write_gen_log(f"EmulatorFatal during validation: {e}")
            return False, [f"Emulator/adb fatal error: {e}"]

if __name__ == '__main__':

    buggy_script ="""
    try {
        console.log("[*] Attempting to launch GutenbergEmbedWebViewActivity");
        
        // Get application context
        var currentApplication = Java.use("android.app.ActivityThread").currentApplication();
        var context = currentApplication.getApplicationContext();
        
        // Create an Intent for the target activity
        var Intent = Java.use("android.content.Intentito");
        var targetActivity = Java.use("org.wordpress.mobile.ReactNativeGutenbergBridge.GutenbergEmbedWebViewActivity").class;
        var intent = Intent.$new(context, targetActivity);
        
        // Add required extras
        var htmlContent = "<html><body><h1>Test Content</h1><p>This is a test preview for Gutenberg embedded content.</p></body></html>";
        intent.putExtra("content", htmlContent);
        intent.putExtra("title", "Embed Preview");
        
        // Add FLAG_ACTIVITY_NEW_TASK flag since we're launching from a non-activity context
        intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK.value);
        
        // Launch the activity
        console.log("[*] Starting activity with required intent extras");
        context.startActivity(intent);
        
        console.log("[+] Successfully launched GutenbergEmbedWebViewActivity");
    } catch (error) {
        console.error("[!] Error launching activity: " + error);
    }
"""

    wp_script = """
    try {
        console.log("[*] Attempting to launch GutenbergEmbedWebViewActivity");
        
        // Get application context
        var currentApplication = Java.use("android.app.ActivityThread").currentApplication();
        var context = currentApplication.getApplicationContext();
        
        // Create an Intent for the target activity
        var Intent = Java.use("android.content.Intent");
        var targetActivity = Java.use("org.wordpress.mobile.ReactNativeGutenbergBridge.GutenbergEmbedWebViewActivity").class;
        var intent = Intent.$new(context, targetActivity);
        
        // Add required extras
        var htmlContent = "<html><body><h1>Test Content</h1><p>This is a test preview for Gutenberg embedded content.</p></body></html>";
        intent.putExtra("content", htmlContent);
        intent.putExtra("title", "Embed Preview");
        
        // Add FLAG_ACTIVITY_NEW_TASK flag since we're launching from a non-activity context
        intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK.value);
        
        // Launch the activity
        console.log("[*] Starting activity with required intent extras");
        context.startActivity(intent);
        
        console.log("[+] Successfully launched GutenbergEmbedWebViewActivity");
    } catch (error) {
        console.error("[!] Error launching activity: " + error);
    }
"""

    class DummyContext4:
        state = {
            'package_name': 'com.mcdonalds.superapp',
            'target_activity': 'com.mcdonalds.account.activity.TermsAndConditionsActivity',
        }
        script = """
    try {
        console.log("[+] Starting instrumentation script to launch TermsAndConditionsActivity");
        
        // Get application context
        var ActivityThread = Java.use('android.app.ActivityThread');
        var currentApplication = ActivityThread.currentApplication();
        var context = currentApplication.getApplicationContext();
        
        console.log("[+] Got application context");
        
        // Create intent targeting the TermsAndConditionsActivity class
        var Intent = Java.use("android.content.Intent");
        var intentClass = Java.use("java.lang.Class");
        var targetActivityClass = intentClass.forName("com.mcdonalds.account.activity.TermsAndConditionsActivity");
        var intent = Intent.$new(context, targetActivityClass);
        
        // Add FLAG_ACTIVITY_NEW_TASK flag since we're launching from application context
        intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK.value);
        
        console.log("[+] Created intent for TermsAndConditionsActivity");
        
        // Create a bundle for the extras
        var Bundle = Java.use("android.os.Bundle");
        var bundle = Bundle.$new();
        
        // Get the LoginType enum
        var AppCoreConstants = Java.use("com.mcdonalds.mcdcoreapp.common.AppCoreConstants$LoginType");
        var loginTypeNone = AppCoreConstants.NONE.value;
        
        // Add the loginType to the bundle
        bundle.putSerializable("loginType", loginTypeNone);
        console.log("[+] Added loginType to bundle");
        
        // Set the extras on the intent
        intent.putExtras(bundle);
        
        // Launch the activity using the application context
        console.log("[+] Launching TermsAndConditionsActivity...");
        context.startActivity(intent);
        console.log("[+] TermsAndConditionsActivity launched successfully");
        
    } catch (e) {
        console.error("[!] Error: " + e.message);
        console.error(e.stack);
    }
"""

    class DummyContext2:
        state = {
            'package_name': 'org.wordpress.android',
            'target_activity': 'org.wordpress.mobile.ReactNativeGutenbergBridge.GutenbergWebViewActivity'
        }

    class DummyContext3:
        state = {
            'package_name': 'com.sec.android.easyMover',
            'target_activity': 'com.sec.android.easyMover.ui.AdAppsActivity',
        }
        script = """
            try {
        console.log("[*] Starting minimalist instrumentation to launch AdAppsActivity");
        
        // Hook onCreate method to bypass dependency checks
        var AdAppsActivity = Java.use("com.sec.android.easyMover.ui.AdAppsActivity");
        AdAppsActivity.onCreate.implementation = function(savedInstanceState) {
            console.log("[+] Intercepted AdAppsActivity.onCreate()");
            
            // Call original onCreate
            this.onCreate(savedInstanceState);
            
            // Force call initView() and loadAdRecommendedApps() directly
            try {
                console.log("[+] Forcing call to initView()");
                this.initView();
            } catch (e) {
                console.log("[!] Error calling initView(): " + e);
            }
            
            return;
        };
        
        // Make private methods accessible
        AdAppsActivity.initView.implementation = function() {
            console.log("[+] Inside initView() implementation");
            try {
                this.setContentView(0x7f04001c); // Layout ID from the original code
                console.log("[+] Set content view successfully");
            } catch (e) {
                console.log("[!] Error in setting content view: " + e);
            }
            return;
        };
        
        // Create and launch intent
        var Intent = Java.use("android.content.Intent");
        var ActivityThread = Java.use("android.app.ActivityThread");
        var app = ActivityThread.currentApplication();
        var context = app.getApplicationContext();
        
        var intent = Intent.$new(context, AdAppsActivity.class);
        intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK.value);
        
        // Launch the activity
        context.startActivity(intent);
        console.log("[+] Launched AdAppsActivity");
        
    } catch (e) {
        console.error("[!] Main error: " + e);
    }"""

    class DummyContext5:
        state = {
            'package_name': 'com.novanews.android.localnews.en',
            'target_activity': 'com.android.billingclient.api.ProxyBillingActivity',
        }
        script = """
    console.log("[*] Instrumenting ProxyBillingActivity to enable coverage");
    
    // Hook to create a dummy PendingIntent
    function createDummyPendingIntent() {
        var Context = Java.use('android.content.Context');
        var Intent = Java.use('android.content.Intent');
        var PendingIntent = Java.use('android.app.PendingIntent');
        
        var intent = Intent.$new();
        intent.setAction("com.android.billingclient.DUMMY_ACTION");
        
        // Get current application context
        var currentApp = Java.use('android.app.ActivityThread').currentApplication();
        var context = currentApp.getApplicationContext();
        
        // Create a broadcast PendingIntent (simpler than IntentSender that would require IPC)
        try {
            return PendingIntent.getBroadcast(context, 0, intent, 0x8000000); // FLAG_IMMUTABLE = 0x8000000 for newer APIs
        } catch (e) {
            // Fall back to older API if FLAG_IMMUTABLE is not available
            return PendingIntent.getBroadcast(context, 0, intent, 0);
        }
    }
    
    // Hook the ProxyBillingActivity class
    var ProxyBillingActivity = Java.use('com.android.billingclient.api.ProxyBillingActivity');
    
    // Override onCreate to bypass the need for a valid PendingIntent
    ProxyBillingActivity.onCreate.implementation = function(savedInstanceState) {
        console.log("[+] Intercepted ProxyBillingActivity.onCreate");
        
        // Call original method to ensure proper initialization
        this.onCreate(savedInstanceState);
        
        // Set the 'b' field to false to indicate billing flow is not in progress (prevents hanging)
        this.b.value = false;
        
        // Log success
        console.log("[+] Successfully overrode ProxyBillingActivity.onCreate");
        
        // Don't finish the activity here - let it continue to be explored
    };
    
    // Override onActivityResult to handle any result callback
    ProxyBillingActivity.onActivityResult.implementation = function(requestCode, resultCode, data) {
        console.log("[+] Intercepted ProxyBillingActivity.onActivityResult: " + requestCode + ", " + resultCode);
        
        // Create a result intent if none was provided
        if (data == null) {
            var Intent = Java.use('android.content.Intent');
            data = Intent.$new();
            data.putExtra("RESPONSE_CODE", 0); // Success code
            data.putExtra("DEBUG_MESSAGE", "Instrumentation success");
        }
        
        // Call the original method with our modified data
        this.onActivityResult(requestCode, resultCode, data);
        
        console.log("[+] Successfully handled ProxyBillingActivity.onActivityResult");
    };
    
    // Function to launch the ProxyBillingActivity
    function launchProxyBillingActivity() {
        var Intent = Java.use('android.content.Intent');
        var ComponentName = Java.use('android.content.ComponentName');
        
        // Get current activity
        var currentActivity = Java.use('android.app.ActivityThread').currentApplication().getCurrentActivity();
        
        if (currentActivity != null) {
            console.log("[+] Current activity: " + currentActivity.getClass().getName());
            
            // Create intent for ProxyBillingActivity
            var intent = Intent.$new();
            intent.setComponent(ComponentName.$new("com.android.billingclient.api", "com.android.billingclient.api.ProxyBillingActivity"));
            
            // Add the required PendingIntent as an extra
            intent.putExtra("BUY_INTENT", createDummyPendingIntent());
            
            // Launch activity
            console.log("[*] Launching ProxyBillingActivity...");
            currentActivity.startActivity(intent);
            console.log("[+] Launch request sent for ProxyBillingActivity");
        } else {
            console.log("[-] No active activity found to launch ProxyBillingActivity");
        }
    }
    
    // Hook BillingClientImpl.g() to always return true (indicating billing client is connected)
    var BillingClientImpl = Java.use('com.android.billingclient.api.BillingClientImpl');
    if (BillingClientImpl) {
        BillingClientImpl.g.implementation = function() {
            console.log("[+] Hooked BillingClientImpl.g() to return true");
            return true;
        };
        
        // Also hook the c method that launches the activity
        BillingClientImpl.c.implementation = function(activity, billingParams) {
            console.log("[+] Intercepted BillingClientImpl.c(), launching ProxyBillingActivity directly");
            
            // Launch ProxyBillingActivity with our custom intent instead of going through the normal flow
            var Intent = Java.use('android.content.Intent');
            var intent = Intent.$new(activity, Java.use('com.android.billingclient.api.ProxyBillingActivity').class);
            intent.putExtra("BUY_INTENT", createDummyPendingIntent());
            
            activity.startActivity(intent);
            
            // Return a success result
            var BillingResult = Java.use('com.android.billingclient.api.f');
            var result = BillingResult.$new();
            result.a.value = 0; // Success code
            
            return result;
        };
    }
    
    // Launch ProxyBillingActivity after a short delay to ensure hooks are in place
    setTimeout(function() {
        try {
            launchProxyBillingActivity();
        } catch (e) {
            console.log("[-] Error launching activity: " + e);
        }
    }, 1000);
"""

    class DummyContext6:
        state = {
            'package_name': 'com.addi',
            'target_activity': 'com.addi.AddiIntent',
        }
        script = """
            try {
        // Get application context
        var currentApplication = Java.use('android.app.ActivityThread').currentApplication();
        var context = currentApplication.getApplicationContext();
        
        // Create a file URI with a valid path
        var Uri = Java.use('android.net.Uri');
        var filePath = "file:///data/data/com.addi/files/example.txt";
        var uri = Uri.parse(filePath);
        
        // Create an Intent targeting AddiIntent activity
        var Intent = Java.use('android.content.Intent');
        var intent = Intent.$new();
        intent.setClassName(context.getPackageName(), "com.addi.AddiIntent");
        intent.setData(uri);
        intent.setFlags(Intent.FLAG_ACTIVITY_NEW_TASK.value);
        
        // Launch the activity
        console.log("[+] Launching com.addi.AddiIntent with URI: " + filePath);
        context.startActivity(intent);
        console.log("[+] Activity launched successfully");
        
    } catch (e) {
        console.error("[!] Error launching activity: " + e);
    }
"""

    class DummyContext:
        state = {
            'package_name': 'com.evancharlton.mileage',
            'target_activity': 'com.evancharlton.mileage.VehicleTypeListActivity',
        }
        script = """
 try {
        console.log("[*] Preparing to launch VehicleTypeListActivity...");
        
        // Get application context
        var currentApplication = Java.use("android.app.ActivityThread").currentApplication();
        var context = currentApplication.getApplicationContext();
        
        // Create intent with explicit component name
        var Intent = Java.use("android.content.Intent");
        var ComponentName = Java.use("android.content.ComponentName");
        
        var intent = Intent.$new();
        intent.setComponent(ComponentName.$new(
            "com.evancharlton.mileage", 
            "com.evancharlton.mileage.VehicleTypeListActivity"
        ));
        
        // Add FLAG_ACTIVITY_NEW_TASK flag since we're starting from application context
        intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK.value);
        
        // Post to UI thread for execution
        var Handler = Java.use("android.os.Handler");
        var Looper = Java.use("android.os.Looper");
        
        var handler = Handler.$new(Looper.getMainLooper());
        
        var Runnable = Java.registerClass({
            name: 'uk.ac.cam.acr31.Runnable',
            implements: [Java.use('java.lang.Runnable')],
            methods: {
                run: function() {
                    try {
                        // Launch the activity
                        context.startActivity(intent);
                        console.log("[+] VehicleTypeListActivity launched successfully");
                    } catch (err) {
                        console.error("[-] Error in runnable: " + err);
                    }
                }
            }
        });
        
        handler.post(Runnable.$new());
        console.log("[*] Activity launch posted to UI thread");
        
    } catch (error) {
        console.error("[-] Error setting up activity launch: " + error);
        console.error("[-] Error stack: " + error.stack);
    }
"""


    # --- Dockerized test harness ---------------------------------------------
    # Spin up a one-off container, run one DummyContext script through the same
    # in-container validation path the workers use, print the result, tear down.
    # Pick the fixture to exercise here:
    import json
    from docker_emulator import DockerEmulator

    ctx = DummyContext  # e.g. DummyContext / DummyContext4 / DummyContext6
    model_slug = env_vars.model_slug()

    # Host-side logger only supplies the identity (current_ts / paths) that the
    # in-container validator reuses so screenshots/logcat land under logs/.
    Callbacks.logger = Logger(ctx.state['package_name'], 'binary_instrumentations', model_slug, 'full')
    Callbacks.logger.set_activity(ctx.state['target_activity'])

    scratch = {
        'package_name': ctx.state['package_name'],
        'target_activity': ctx.state['target_activity'],
        'script': ctx.script,
        'current_ts': Callbacks.logger.current_ts,
        'phase': Callbacks.logger.phase,
        'model': Callbacks.logger.model,
        'ablation': Callbacks.logger.ablation,
    }
    scratch_dir = f'{env_vars.project_path}logs/_scratch'
    os.makedirs(scratch_dir, exist_ok=True)
    scratch_rel = 'logs/_scratch/test.json'
    with open(f'{env_vars.project_path}{scratch_rel}', 'w') as f:
        json.dump(scratch, f)

    dm = DockerEmulator('covagent-test')
    try:
        dm.start()
        result = dm.exec_val(scratch_rel)
        print('=== Validation result ===')
        print(json.dumps(result, indent=2))
    finally:
        dm.stop()
