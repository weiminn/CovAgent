from google.adk.tools.mcp_tool import StdioConnectionParams, MCPToolset
from mcp.server.fastmcp import FastMCP
from mcp import StdioServerParameters
import utils_bin
import env_vars
import argparse

class DynAPI:

    # Initialize FastMCP server
    # need to be class attribute; not instance
    mcp = FastMCP("binary_instrumentation")

    package_name = None
    activity_name = None
    apk_name = None
    apk_path = None
    smali_path = None
    dependencies = None

    def initialize(package_name, activity_name):

        DynAPI.package_name = package_name
        DynAPI.activity_name = activity_name
        DynAPI.apk_name = env_vars.apks[package_name]['apk_name']
        DynAPI.apk_path = f'{env_vars.project_path}apks/{DynAPI.apk_name}.apk'
        DynAPI.smali_path = f'{env_vars.project_path}apks/{DynAPI.apk_name}'
        DynAPI.dependencies = utils_bin.load_dep(package_name)

    @mcp.tool(description="Retrieve the result of tool call previously invoked by Static Analysis agent. The tool call results can be queried using strings that follow the syntax \"name: get_method_body, args: {'class_name': 'com.facebook.CustomTabActivity', 'method_sig': 'onCreate(Landroid/os/Bundle;)V'}\".")
    def retrieve_tool_call_result(tool_call_args: str):

        if tool_call_args not in DynAPI.dependencies[DynAPI.activity_name]['tool_calls']:
            return f"The tool call with the provided argument(s) was not made by the Static Analysis agent for analyzing dependencies of {DynAPI.activity_name}."
        return DynAPI.dependencies[DynAPI.activity_name]['tool_calls'][tool_call_args]

def run_test_cases(package_name, activity_name):
    print(package_name, activity_name)
    DynAPI.initialize(package_name, activity_name)
    res = DynAPI.retrieve_tool_call_result("name: get_methods_inside_class, args: {'class_name': 'org.wordpress.android.ui.qrcodeauth.QRCodeAuthActivity$Companion'}")
    print(res)

def run_server():

    # python mcp_server_bin.py com.pinterest com.facebook.CustomTabActivity
    parser = argparse.ArgumentParser(description="MCP Server")
    parser.add_argument('package_name', help='Array position of name of the package being analyzed.')
    parser.add_argument('activity_name', help='Array position of the activity name being analyzed.')
    args = parser.parse_args()
    package_name = args.package_name
    activity_name = args.activity_name
    print(package_name, activity_name)

    DynAPI.initialize(package_name, activity_name)

    DynAPI.mcp.run(transport='stdio')

if __name__ == "__main__":

    # run_test_cases('org.wordpress.android', 'org.wordpress.android.ui.qrcodeauth.QRCodeAuthActivity')

    run_server()

def mcp_connect_bin(package_name, activity_name):
    print("Attempting to connect to MCP Binary Instrumentation server...")
    tools = MCPToolset(
        connection_params=StdioConnectionParams(
            server_params=StdioServerParameters(
                command=f"{env_vars.project_path}venv/bin/python",
                args=[
                    f"{env_vars.project_path}mcp_server_bin.py",
                    package_name,
                    activity_name
                ],
            ),
            timeout=300,
        )
    )

    print("Binary Instrumentation MCP Toolset created successfully.")
    return tools  # , exit_stack