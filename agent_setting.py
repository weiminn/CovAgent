from google.adk.tools.mcp_tool import MCPToolset
from mcp_server_bin import mcp_connect_bin
from typing import List
from utils_bin import *
import env_vars
import os

# Cache: package_name -> {class_name -> {method_sig -> [lines]}}. Walking the
# disassembled Smali tree for every activity would re-scan thousands of .smali
# files, so we cache the per-package class->method map after the first load.
_smali_methods_cache: dict[str, dict[str, dict[str, list[str]]]] = {}

def _load_smali_methods(package_name: str) -> dict[str, dict[str, list[str]]]:
    """Load every Smali procedure of an APK into a `class_name -> {method_sig ->
    [lines]}` map.

    This mirrors the extraction procedure in `mcp_server_sta.StaAPI.load_apk`
    (walk `<project_path>/apks/<apk_name>` for `.smali` files, parse `.class`
    headers, and slice every `.method`..`.end method` range) so that
    `NaiveActConds` can retrieve the `onCreate` lifecycle hook of the target
    activity directly, without spawning the Static Analysis MCP server. The
    result is cached per package so concurrent activities in the same app share
    one pass.
    """
    if package_name in _smali_methods_cache:
        return _smali_methods_cache[package_name]

    apk_name = env_vars.apks[package_name]['apk_name']
    smali_path = f'{env_vars.project_path}apks/{apk_name}'
    methods: dict[str, dict[str, list[str]]] = {}

    for root, dirs, files in os.walk(smali_path):
        for f in files:
            if not f.endswith('.smali'):
                continue
            full_path = os.path.join(root, f)
            with open(full_path, 'r') as fp:
                lines = [line.strip() for line in fp]
                if not lines:
                    continue
                if not lines[0].startswith('.class '):
                    continue
                class_name_line = lines[0].strip()[:-1]
                class_name_last = class_name_line.split(' ')[-1][1:]
                class_name = class_name_last.replace('/', '.')
                methods[class_name] = {}
                start_method = None
                for i, l in enumerate(lines):
                    if l.startswith('.method '):
                        start_method = (i, l)
                    if l == '.end method' and start_method is not None:
                        methods[class_name][start_method[1].split()[-1]] = [
                            l for l in lines[start_method[0]:i + 1] if l != ""
                        ]
                        start_method = None

    _smali_methods_cache[package_name] = methods
    return methods

def _get_oncreate_body(package_name: str, activity_name: str) -> str | None:
    """Return the Smali method body of the `onCreate` lifecycle hook of the
    target activity, or `None` if the activity's class is absent from the
    disassembled APK or it does not override `onCreate`.

    The Smali method-signature key stored by `_load_smali_methods` is the last
    token of the `.method` line (e.g. `onCreate(Landroid/os/Bundle;)V`), so we
    match any signature beginning with `onCreate(` to also catch the
    `PersistableBundle` overload. The body is joined with newlines for inline
    pasting into the `NaiveActConds` prompt.
    """
    methods = _load_smali_methods(package_name)
    if activity_name not in methods:
        return None
    for sig in methods[activity_name]:
        if sig.startswith('onCreate('):
            return '\n'.join(methods[activity_name][sig])
    return None

class AgentSetting:

    setting_name: str = 'default'

    def __init__(self, package_name, activity_name, tools):

        self.package_deps = load_dep(package_name)
        self.tool_calls = self.package_deps[activity_name]['tool_calls']
        self.dependencies = self.package_deps[activity_name]['dependencies']

        self.instruction = None
        self.prompt = None
        self.tools: List[MCPToolset] = tools

class FullSetting(AgentSetting):

    setting_name = 'full'

    def __init__(self, package_name, activity_name):

        self.mcp = mcp_connect_bin(package_name, activity_name)

        AgentSetting.__init__(
            self,
            package_name,
            activity_name,
            [self.mcp]
        )

        self.instruction = f"""
        You are an Android and software testing expert.
        Your task is to analyze the activity launch dependencies or preconditions of an activity that was not covered during an automated exploration. The dependencies were extracted by a Static Analysis agent for the purpose of aiding you in generating Frida binary instrumentation script for successfully launching the target activity.
        
        Always use the following chain-of-thought reasoning to analyze the extracted dependencies and preconditions, and to generate a Frida script for successfully launching the target activity.
        
        Step 1: Read state['phase'], and 1) if the value of state['phase'] is 'Generate', analyze extracted dependencies/preconditions and instrumentation strategy suggestions; 2) if the value of state['phase'] is 'Refine', evaluate the most recent generated code in state['current_code'] against the error messages (if any) in state['message'], and the initially provided extracted dependencies, preconditions and suggested instrumentation strategies.
        - For both cases, if need to, you can call the tool `retrieve_tool_call_result` to inspect the results of tool calls previously invoked by Static Analysis agent. The following is the list of functions that were available to the Static Analysis agent, and their descriptions:
            - get_activities(): Get the list of activities of the app.
            - check_activity_exists(activity_name: str): Check if an activity exists inside the app.
            - check_class_exists(class_name: str): Check if a class exists inside the app.
            - get_methods_inside_class(class_name: str): Get the list of methods inside a specified Smali class.
            - get_method_body(class_name: str, method_sig: str): Get the Smali method body for a given specified name and method signature.
            - get_methods_invoked(class_name: str, method_sig: str): Get invoked methods by a specified class and method signature.
            - get_caller_methods(class_name: str, method_sig: str): Get methods that calls the given method specified by class name and method signature. 
            - get_launching_activities_and_methods(target_activity: str): Get source activities that transitions to target activity. This can be used for investigating the example values of Intent messages prepared by the source method that the target activity is expecting. Return array format: ['Source activity -> Signature of invoked method that calls startActivity to launch target activity']"
        
        Step 2: Write down the logic of the instrumentation in pseudocode.
        - You may use the information from the previous step to prepare the required data such as ICC objects (Intent messages and bundles) or other variables, and directly launch the target activity using `startActivity`.
        - You may also instrument other methods such as those called by the onCreate method of the target activity, {activity_name}, to disable activation guards and ensure the successful launch of the target activity.
        
        Step 3: Translate the pseudocode into a valid Frida instrumentation JavaScript code.
        
        Output: Save the generated instrumentation code to state['current_code']. Make sure to wrap the JavaScript code like this: ```javascript <jscode> ```.
        """

        self.prompt = ""

        self.prompt += f"Tool Calls made by Static Analysis agent while analyzing dependencies of {activity_name}:\n\n"
        for i, call in enumerate(self.tool_calls):
            self.prompt += f'{i+1}: "' + call + '"\n'
        self.prompt += env_vars.delimiter_short + '\n'

        self.prompt += f'Final response of Static Analysis agent after analyzing dependencies to enable the coverage of {activity_name} in the next round of automated GUI-based app exploration:\n\n{self.dependencies}'

class NaiveActConds(AgentSetting):

    setting_name = 'naive_act_conds'

    def __init__(self, package_name, activity_name):

        AgentSetting.__init__(
            self,
            package_name,
            activity_name,
            [] # tools ablated
        )

        # NaiveActConds ignores the agentically explored activation conditions
        # that FullSetting consumes (self.dependencies / self.tool_calls from the
        # Static Analysis agent). Instead it naively considers only the method
        # body of the onCreate lifecycle hook of the target activity, retrieved
        # via the same Smali extraction procedure as mcp_server_sta.StaAPI.
        oncreate_body = _get_oncreate_body(package_name, activity_name)

        self.instruction = f"""
        You are an Android and software testing expert.
        Your task is to analyze the activity launch dependencies or preconditions of an activity that was not covered during an automated exploration, and to generate a Frida binary instrumentation script for successfully launching the target activity.

        Unlike the FullSetting ablation, you do NOT have access to agentically explored activation conditions extracted by a Static Analysis agent, nor to any MCP tools for inspecting the app's Smali at runtime. Instead, you must naively consider only the method body of the onCreate lifecycle hook of the target activity, {activity_name}, which is the sole source of truth about what preconditions the activity checks at launch time and what methods it invokes during initialization. The retrieved Smali method body (or an unavailability notice, when the hook could not be located) is provided in the prompt below.

        Always use the following chain-of-thought reasoning to analyze the onCreate method body and to generate a Frida script for successfully launching the target activity.

        Step 1: Read state['phase'], and 1) if the value of state['phase'] is 'Generate', analyze the onCreate method body provided in the prompt for activation guards, Intent extras, and methods invoked that may throw or short-circuit the launch; 2) if the value of state['phase'] is 'Refine', evaluate the most recent generated code in state['current_code'] against the error messages (if any) in state['message'], and the onCreate method body provided in the prompt. If the method body is unavailable, reason about plausible onCreate guards generically and instrument conservatively.

        Step 2: Write down the logic of the instrumentation in pseudocode.
        - You may use the information from the previous step to prepare the required data such as ICC objects (Intent messages and bundles) or other variables, and directly launch the target activity using `startActivity`.
        - You may also instrument other methods such as those called by the onCreate method of the target activity, {activity_name}, to disable activation guards and ensure the successful launch of the target activity.

        Step 3: Translate the pseudocode into a valid Frida instrumentation JavaScript code.

        Output: Save the generated instrumentation code to state['current_code']. Make sure to wrap the JavaScript code like this: ```javascript <jscode> ```.
        """

        self.prompt = ""

        if oncreate_body is not None:
            self.prompt += (
                f"Smali method body of the onCreate lifecycle hook of the target "
                f"activity {activity_name}, retrieved via the Smali extraction "
                f"procedure (mirroring mcp_server_sta.StaAPI.load_apk) from the "
                f"disassembled APK. This is the sole activity-specific signal you "
                f"have for inferring launch preconditions:\n\n"
            )
            self.prompt += oncreate_body
            self.prompt += "\n" + env_vars.delimiter_short + "\n"
        else:
            self.prompt += (
                f"The Smali method body of the onCreate lifecycle hook of the "
                f"target activity {activity_name} is NOT available: the activity's "
                f"class could not be located among the disassembled Smali classes, "
                f"or it does not override the onCreate lifecycle hook. You have no "
                f"activity-specific preconditions to work from; reason about "
                f"plausible onCreate guards generically and instrument "
                f"conservatively.\n\n"
            )
            self.prompt += env_vars.delimiter_short + "\n"

if __name__ == "__main__":

    # Smoke test: for a curated subset of packages that have unreachable target
    # activities, load the Smali procedure map (mirroring
    # mcp_server_sta.StaAPI.load_apk) and report how many target activities are
    # missing the onCreate lifecycle hook, split by reason (class absent vs. no
    # onCreate override). This mirrors the data NaiveActConds relies on, so the
    # count is the number of activities for which the NaiveActConds prompt would
    # carry the "method body not available" notice. We do NOT load all 70 apks in
    # the dataset: the framework only loads the one package a NaiveActConds
    # instance is constructed with.
    packages = [
        'com.fsck.k9',
        'org.totschnig.myexpenses',
        'com.sec.android.easyMover',
        'org.wikipedia',
        'com.pinterest',
        'com.einnovation.temu',
        'tv.pluto.android',
        'com.loblaw.pchealth',
        'com.novanews.android.localnews.en',
        'org.wordpress.android',
        'com.mcdonalds.superapp',

        'com.evancharlton.mileage',
        'net.fercanet.LNM',
        'com.teleca.jamendo',
        'be.ppareit.swiftp_free',
        'de.freewarepoint.whohasmystuff',
        'com.google.android.photostream',
        'i4nc4mp.myLock',
        'com.morphoss.acal',
        'com.zoffcc.applications.aagtl',
        'com.nloko.android.syncmypix',
        'com.android.keepass',
        'hu.vsza.adsdroid',
        'org.liberty.android.fantastischmemo',
        'net.jaqpot.netcounter',
        'com.bwx.bequick',
        'com.angrydoughnuts.android.alarmclock',
        'a2dp.Vol',
        'aarddict.android',
        'com.addi',
        'de.homac.Mirrored',
        'es.senselesssolutions.gpl.weightchart',
        'org.jessies.dalvikexplorer',
        'org.smerty.zooborns',
    ]

    total_unreachable = 0
    total_missing_oncreate = 0
    packages_seen = 0

    for package_name in packages:
        if package_name not in env_vars.apks:
            print(f'Package `{package_name}` not in env_vars.apks; skipping.',
                  flush=True)
            continue

        unreachable = set(env_vars.apks[package_name]['ape']['unreachable']).union(
            set(env_vars.apks[package_name]['fastbot']['unreachable']))

        if not unreachable:
            continue

        packages_seen += 1
        print(f'[loading smali {packages_seen}/{len(packages)}] `{package_name}` ...',
              flush=True)
        methods = _load_smali_methods(package_name)
        missing_oncreate = []

        for activity in unreachable:
            if activity not in methods:
                missing_oncreate.append((activity, 'class not found in smali'))
            elif not any(sig.startswith('onCreate(') for sig in methods[activity]):
                missing_oncreate.append((activity, 'no onCreate override'))

        total_unreachable += len(unreachable)
        total_missing_oncreate += len(missing_oncreate)

        print(f'Package `{package_name}`: {len(unreachable)} unreachable target '
              f'activities, {len(missing_oncreate)} missing onCreate Smali body.',
              flush=True)
        for activity, reason in missing_oncreate:
            print(f'  - {activity}  ({reason})', flush=True)

    print()
    print(f'Summary: {total_unreachable} unreachable target activities across '
          f'{packages_seen} packages; {total_missing_oncreate} are missing the '
          f'Smali of the onCreate lifecycle hook.', flush=True)