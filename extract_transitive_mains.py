from manifest_parser import Parser
import subprocess
import env_vars
import json
import time

apks = {}

# don't load results, because need to decouple results extraction from transitive main extraction
with open(f'{env_vars.project_path}mappings_and_aliases.json', 'r') as f:
    apks = json.load(f)

def kill_app(package_name):
    print(f"Killing app {package_name}")
    subprocess.run(f'adb shell am force-stop {package_name}', shell=True, capture_output=True, text=True)
    time.sleep(1)

def install_app(package_name):
    res = subprocess.run(['adb', 'install', f'{env_vars.project_path}apks/{apks[package_name]['apk_name']}.apk'])
    time.sleep(2)
    if res.returncode == 0:
        return True
    return False

def start_app(package_name, activity_name):
    kill_app(package_name)
    res = subprocess.run(['adb', 'shell', 'am', 'start', '-n', f'{package_name}/{activity_name}'])
    time.sleep(5)
    if res.returncode == 0:
        return True
    return False

def get_current_activity(package_name):
    res = subprocess.run(
        f'adb shell "dumpsys window windows | grep -E \'mCurrentFocus|mFocusedApp\'"',
        shell=True, capture_output=True, text=True)
    if res.returncode == 0:
        out = res.stdout.strip()
        print(out)
        split = out.splitlines()
        line = split[0].strip()
        to_return = None

        # crash
        if 'Application Error:' in line:
            return None
            kill_app(package_name)

        # no crash
        elif package_name in line:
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
                return apks[package_name]['aliases'][to_return]
            return to_return
        return None
    return None

def analyze_apk(package_name):
    apks[package_name]['mains'] = {}

    try:
        app = apks[package_name]
        apk_name = app['apk_name']
        install_app(package_name)

        m_parser = Parser(f'{env_vars.project_path}apks/{apk_name}.apk')
        manifest = json.loads(m_parser.parse())
        activities = set([c['name'] for c in manifest['components'][0] if c['type'] == 'Activity'])

        for c in manifest['components'][0]:
            if c['type'] == 'Activity':

                # debug break
                # if 'wordpress' in package_name and 'org.wordpress.android.ui.accounts.LoginActivity' in c['name']:
                #     print()

                activities.add(c['name'])
                found_main = False
                for filter in c['intent-filters']:
                    if found_main == True: break
                    for attr in filter:
                        if 'action' not in attr: continue
                        if 'MAIN' in attr['action']:

                            # what if only alias is the main activity?
                            # still retrieve E: activity-alias as activity by manifest parser
                            # and see if it's an alias

                            to_launch = None
                            if c['name'].startswith('.'):
                                to_launch = package_name + c['name']
                            elif '.' not in c['name']:
                                to_launch = package_name + '.' + c['name']
                            else:
                                to_launch = c['name']

                            # resolve real activity name if main activity is an alias
                            if 'aliases' in apks[package_name] and to_launch in apks[package_name]['aliases']:
                                to_launch = apks[package_name]['aliases'][to_launch]

                            app['mains'][to_launch] = ''

                            res = start_app(package_name, to_launch)
                            if res:
                                current_activity = get_current_activity(package_name)
                                if current_activity:
                                    print(to_launch, '->', current_activity)
                                    app['mains'][to_launch] = current_activity
                                else:
                                    print("Error!", c['name'])
                            kill_app(package_name)
                            time.sleep(2)
                            print()

                            found_main = True
                            break

        with open(f'{env_vars.project_path}apks/{apk_name}_info.json', 'w') as f:
            json.dump(app, f, indent=4)

        time.sleep(2)

    except Exception as e:
        print(e)

if __name__ == '__main__':

    # 11 manually-labelled apps
    analyze_apk('com.mcdonalds.superapp')
    analyze_apk('tv.pluto.android')
    analyze_apk('com.einnovation.temu')
    analyze_apk('com.fsck.k9')
    analyze_apk('com.pinterest')
    # analyze_apk('com.sec.android.easyMover')
    analyze_apk('org.totschnig.myexpenses')
    analyze_apk('org.wikipedia')
    analyze_apk('org.wordpress.android')
    analyze_apk('com.novanews.android.localnews.en')
    analyze_apk('com.loblaw.pchealth')

    # 59 supplementary apps
    analyze_apk('com.evancharlton.mileage')
    analyze_apk('net.fercanet.LNM')
    analyze_apk('es.senselesssolutions.gpl.weightchart')
    analyze_apk('com.teleca.jamendo')
    analyze_apk('com.google.android.photostream')
    analyze_apk('i4nc4mp.myLock')
    analyze_apk('com.morphoss.acal')
    analyze_apk('com.zoffcc.applications.aagtl')
    analyze_apk('com.nloko.android.syncmypix')
    analyze_apk('com.android.keepass')
    analyze_apk('com.addi')
    analyze_apk('aarddict.android')
    analyze_apk('org.liberty.android.fantastischmemo')
    analyze_apk('net.jaqpot.netcounter')

    # single unreachable activity
    # analyze_apk('com.bwx.bequick')
    # analyze_apk('com.angrydoughnuts.android.alarmclock')
    # analyze_apk('a2dp.Vol')
    # analyze_apk('de.homac.Mirrored')
    # analyze_apk('org.jessies.dalvikexplorer')
    # analyze_apk('be.ppareit.swiftp_free')
    # analyze_apk('de.freewarepoint.whohasmystuff')
    # analyze_apk('org.smerty.zooborns')
    # analyze_apk('hu.vsza.adsdroid')

    # 100% activity coverage already
    # analyze_apk('com.everysoft.autoanswer')
    # analyze_apk('hiof.enigma.android.soundboard')
    # analyze_apk('com.google.android.divideandconquer')
    # analyze_apk('com.kvance.Nectroid')
    # analyze_apk('ch.blinkenlights.battery')
    # analyze_apk('org.jtb.alogcat')
    # analyze_apk('com.android.lolcat')
    # analyze_apk('com.android.spritemethodtest')
    # analyze_apk('com.templaro.opsiz.aka')
    # analyze_apk('org.scoutant.blokish')
    # analyze_apk('info.bpace.munchlife')
    # analyze_apk('com.google.android.opengles.spritetext')
    # analyze_apk('jp.gr.java_conf.hatalab.mnv')
    # analyze_apk('com.example.android.musicplayer')
    # analyze_apk('net.sf.andbatdog.batterydog')
    # analyze_apk('com.example.anycut')
    # analyze_apk('in.shick.lockpatterngenerator')
    # analyze_apk('org.tomdroid')
    # analyze_apk('com.beust.android.translate')
    # analyze_apk('caldwell.ben.bites')
    # analyze_apk('net.mandaria.tippytipper')
    # analyze_apk('org.jfedor.frozenbubble')
    # analyze_apk('com.irahul.worldclock')
    # analyze_apk('com.google.android.opengles.triangle')
    # analyze_apk('demo.killerud.gestures')
    # analyze_apk('com.example.amazed')
    # analyze_apk('com.hectorone.multismssender')
    # analyze_apk('com.chmod0.manpages')
    # analyze_apk('com.smorgasbork.hotdeath')
    # analyze_apk('org.waxworlds.edam.importcontacts')

    # no reachable activities by Ape
    # analyze_apk('net.everythingandroid.timer')
    # analyze_apk('com.tum.yahtzee')
    # analyze_apk('cri.sanity')

    # crashed on launch!
    # analyze_apk('edu.killerud.fileexplorer')
