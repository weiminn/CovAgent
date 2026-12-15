from google.adk.tools.mcp_tool import MCPToolset, StdioConnectionParams
from mcp.server.fastmcp import FastMCP
from mcp import StdioServerParameters
from manifest_parser import Parser
import xmltodict
import env_vars
import argparse
import json
import os

class StaAPI:

    # Initialize FastMCP server
    # need to be class attribute; not instance
    mcp = FastMCP("static_analysis")
    package_name = None
    apk_name = None
    apk_path = None
    smali_path = None
    methods = None
    callers = None
    ctg_path = None
    ctg = None
    transition_sources = None
    activities = None

    @staticmethod
    def initialize(package_name):

        StaAPI.package_name = package_name
        StaAPI.apk_name = env_vars.apks[package_name]['apk_name']
        StaAPI.apk_path = f'{env_vars.project_path}apks/{StaAPI.apk_name}.apk'
        StaAPI.smali_path = f'{env_vars.project_path}apks/{StaAPI.apk_name}'

        StaAPI.methods = {}
        StaAPI.callers = {}

        StaAPI.ctg_path = f'{env_vars.icc_path}results/output/{StaAPI.apk_name}/CTGResult/CTG.xml'
        StaAPI.ctg = {}
        StaAPI.transition_sources = {}

        m_parser = Parser(StaAPI.apk_path)
        manifest = json.loads(m_parser.parse())

        # need to handle aliases
        # StaAPI.activities = [c['name'] for c in manifest['components'][0] if c['type'] == 'Activity']

        # aliases processed!
        StaAPI.activities = env_vars.apks[package_name]['activities']

        # for target_activity in env_vars.apks[StaAPI.package_name]['activities']:
        #     if ' NOT found inside the app' in StaAPI.check_activity_exists(target_activity):
        #         print(f'Target activity `{target_activity}` NOT found inside the app.')

        print("")
        StaAPI.load_apk()

    @staticmethod
    def load_apk():

        found_cnt = 0
        for root, dirs, files in os.walk(StaAPI.smali_path):
            for f in files:
                if not f.endswith('.smali'):
                    continue
                full_path = os.path.join(root, f)
                with open(full_path, 'r') as fp:
                    lines = [line.strip() for line in fp]
                    # if lines[0].startswith('.class public '):
                    if lines[0].startswith('.class '):
                        class_name_line = lines[0].strip()[:-1]
                        class_name_last = class_name_line.split(' ')[-1][1:]
                        class_name = class_name_last.replace('/', '.')

                        # debug break
                        # if 'CompletedActivity$2' in class_name:
                        #     print(class_name_line)

                        found_cnt += 1
                        # print(f'{found_cnt}: Found {class_name}')
                        # print(f'in {full_path[len(env_vars.project_path):]}')

                        StaAPI.methods[class_name] = {}

                        start_method = None

                        for i, l in enumerate(lines):
                            # if l.startswith('.method public onCreate('):
                            #     print(f'Found onCreate: {l}')
                            #     break

                            if l.startswith('.method '):
                                start_method = (i, l)
                            if l == '.end method':
                                StaAPI.methods[class_name][start_method[1].split()[-1]] = [l for l in lines[start_method[0]:i+1] if l != ""]
                                start_method = None

        print(f"Found {len(StaAPI.methods)} methods")

        for caller_class in StaAPI.methods:
            for caller_sig in StaAPI.methods[caller_class]:

                try:
                    invoke_lines = [m for m in StaAPI.methods[caller_class][caller_sig] if m.startswith('invoke-')]
                    for il in invoke_lines:
                        terms = il.split()
                        invoked_method = [t for t in terms if ';->' in t][0]
                        callee_class = invoked_method.split(';->')[0][1:].replace('/', '.')
                        callee_sig = invoked_method.split(';->')[1]

                        if callee_class not in StaAPI.callers:
                            StaAPI.callers[callee_class] = {}
                        if callee_sig not in StaAPI.callers[callee_class]:
                            StaAPI.callers[callee_class][callee_sig] = set()
                        StaAPI.callers[callee_class][callee_sig].add(caller_class + '->' + caller_sig)

                except Exception as e:
                    print(f'Error processing {caller_class}->{caller_sig}:', e)

        with open(StaAPI.ctg_path, 'r') as f:
            ctg = xmltodict.parse(f.read())

            for activity in env_vars.apks[StaAPI.package_name]['ape']['unreachable']:
                for component in ctg['root']['source']:
                    src_name = component['@name']

                    if 'destination' not in component or not component['@type'] == "Activity":
                        continue

                    if isinstance(component['destination'], dict):
                        component['destination'] = [component['destination']]

                    for destination in component['destination']:

                        des_name = destination['@name']
                        if activity == des_name:

                            # debug break
                            # if des_name == 'com.sec.android.easyMover.ui.AndroidOtgSenderActivity':
                            #     print()

                            # need to find the method that invoked the transition

                            if des_name not in StaAPI.transition_sources:
                                StaAPI.transition_sources[des_name] = []
                            StaAPI.transition_sources[des_name].append({
                                'src_activity': src_name,
                                'invoked_class': destination['@method'][1:-1].split(': ')[0],
                                'invoked_method': destination['@method'][1:-1].split(': ')[1],
                            })

                if activity not in StaAPI.transition_sources:
                    print(f'Cannot find source activity for {activity}')
                else:
                    print(f'Found source activit(ies) for {activity}')

        print(f"Found source activities for {len(StaAPI.transition_sources)} activities")

    @staticmethod
    @mcp.tool(description="Get the list of activities of the app.")
    def get_activities() -> str:
        return "\n".join(StaAPI.activities)

    @staticmethod
    @mcp.tool(description="Check if an activity exists inside the app.")
    def check_activity_exists(activity_name: str) -> str:
        if activity_name not in StaAPI.activities:
            return f'Activity `{activity_name}` NOT found inside the app.'
        return f'Activity `{activity_name}` found inside the app.'

    @staticmethod
    @mcp.tool(description="Check if a class exists inside the app. Use period, not slash for class path seperator in class_name argument.")
    def check_class_exists(class_name: str) -> str:
        if class_name not in StaAPI.methods:
            return f'Class `{class_name}` NOT found inside the app.'
        return f'Class `{class_name}` found inside the app.'

    @staticmethod
    @mcp.tool(description="Get the list of methods inside a specified Smali class. Use period, not slash for class path seperator in class_name argument.")
    def get_methods_inside_class(class_name: str) -> str:
        if class_name not in StaAPI.methods:
            return f'Class `{class_name}` not found inside the app.'
        return "\n".join(StaAPI.methods[class_name])

    @staticmethod
    @mcp.tool(description="Get the Smali method body for a given specified name and method signature. Use period, not slash for class path seperator in class_name argument.")
    def get_method_body(class_name: str, method_sig: str) -> str:
        if class_name not in StaAPI.methods:
            return f'Class `{class_name}` not found inside the app.'
        if method_sig not in StaAPI.methods[class_name]:
            return f'Method `{method_sig}` not found inside Class `{class_name}`.'
        return "\n".join(StaAPI.methods[class_name][method_sig])

    @staticmethod
    @mcp.tool(description="Get invoked methods by a specified class and method signature. Use period, not slash for class path seperator in class_name argument.")
    def get_methods_invoked(class_name: str, method_sig: str) -> str:
        if class_name not in StaAPI.methods:
            return f'Class `{class_name}` not found inside the app.'
        if method_sig not in StaAPI.methods[class_name]:
            return f'Method `{method_sig}` not found inside Class `{class_name}`.'

        invoke_lines = [m for m in StaAPI.methods[class_name][method_sig] if m.startswith('invoke-')]
        invoked_methods = []
        for il in invoke_lines:
            terms = il.split()
            invoked_method = [t for t in terms if ';->' in t][0]
            class_name = invoked_method.split(';->')[0][1:].replace('/', '.')
            method_signature = invoked_method.split(';->')[1]

            invoked_methods.append(f'{class_name}->{method_signature}')

        return "\n".join(invoked_methods)

    @staticmethod
    @mcp.tool(description="Get methods that calls the given method specified by class name and method signature. Use period, not slash for class path seperator in class_name argument.")
    def get_caller_methods(class_name: str, method_sig: str) -> str:
        if class_name not in StaAPI.methods:
            return f'Class `{class_name}` not found inside the app.'
        if method_sig not in StaAPI.methods[class_name]:
            return f'Method `{method_sig}` not found inside Class `{class_name}`.'
        if class_name not in StaAPI.callers:
            return f'Class `{class_name}` does not have any method that is called by other methods.'
        if method_sig not in StaAPI.callers[class_name]:
            return f'No caller can be found for method `{method_sig}`.'

        return "\n".join(StaAPI.callers[class_name][method_sig])

    @staticmethod
    @mcp.tool(description="Get source activities that transitions to target activity. This can be used for investigating the example values of Intent messages prepared by the source method that the target activity is expecting. Return array format: ['Source activity -> Signature of invoked method that calls startActivity to launch target activity']")
    def get_launching_activities_and_methods(target_activity: str):
        if target_activity not in StaAPI.transition_sources:
            return f"There are no methods that calls `startActivity` to launch the target activity `{target_activity}`."
        to_join = []
        for source in StaAPI.transition_sources[target_activity]:
            to_join.append(f"{source['src_activity']} -> <{source['invoked_class']}: {source['invoked_method']}>")
        return "\n".join(to_join)

def run_test_cases():
    # package_name = 'com.sec.android.easyMover'
    # print(env_vars.delimiter)
    # StaAPI.initialize(package_name)
    # print(env_vars.delimiter)
    #
    # for a in env_vars.apks[package_name]['activities']:
    #     res3 = StaAPI.get_launching_activities_and_methods(a)
    #     if 'No caller can be found' not in res3:
    #         print(a, len(res3.split('\n')))
    #         print(res3)
    #         print(env_vars.delimiter)
    #
    # res0 = StaAPI.get_launching_activities_and_methods('com.sec.android.easyMover.ui.BlackBerryOtgContentsListActivity')
    # print(res0)
    # print(env_vars.delimiter)
    #
    # res1 = StaAPI.check_activity_exists('com.sec.android.easyMover.ui.CompletedActivity')
    # print(res1)
    # print(env_vars.delimiter)
    #
    # res2 = StaAPI.check_class_exists('com.sec.android.easyMover.ui.CompletedActivity$2')
    # print(res2)
    # print(env_vars.delimiter)
    #
    # res3 = StaAPI.get_launching_activities_and_methods('com.sec.android.easyMover.ui.RecvTransPortActivity')
    # print(res3)
    # print(env_vars.delimiter)
    #
    # res4 = StaAPI.get_caller_methods(
    #     'com.sec.android.easyMover.host.ActivityUtil',
    #     'changeToRecvAcvitity(Landroid/content/Context;Z)V'
    # )
    # print(res4)
    # print(env_vars.delimiter)
    #
    # StaAPI.initialize('com.fsck.k9')
    # print(env_vars.delimiter)
    #
    # res5 = StaAPI.check_class_exists('androidx.room.MultiInstanceInvalidationService')
    # print(res5)
    #
    # res6 = StaAPI.get_activities()
    # print(res6)
    # print(env_vars.delimiter)

    StaAPI.initialize('tv.pluto.android')

def run_server():

    parser = argparse.ArgumentParser(description="Static Analysis MCP Server")
    parser.add_argument('package_name', help='Package name of the APK file being analyzed.')
    args = parser.parse_args()

    StaAPI.initialize(args.package_name)
    StaAPI.mcp.run(transport='stdio')

if __name__ == "__main__":

    # run_test_cases()

    run_server()

def return_sse_mcp_tools_static(package_name):
    print("Attempting to connect to MCP Static Analysis server...")
    tools = MCPToolset(
              connection_params=StdioConnectionParams(
                  server_params = StdioServerParameters(
                      command=f"{env_vars.project_path}venv/bin/python",
                      args=[f"{env_vars.project_path}mcp_server_sta.py", package_name],
                  ),
                  timeout=300,
              )
        )

    print("Static Analysis MCP Toolset created successfully.")
    return tools