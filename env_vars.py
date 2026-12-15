import json
import os

APP_NAME = "android_exploration_app"

# MODEL = 'anthropic/claude-3-5-sonnet-20240620'
# MODEL = 'anthropic/claude-opus-4-20250514'
# MODEL = 'anthropic/claude-sonnet-4-20250514'
# MODEL = 'anthropic/claude-3-7-sonnet-latest'
# MODEL = 'claude-3-7-sonnet-latest'

# Route via OpenRouter. LiteLlm dispatches to OpenRouter when the model id is
# prefixed with 'openrouter/' and OPENROUTER_API_KEY is set in the environment.
# MODEL = 'openrouter/anthropic/claude-sonnet-4.6'
# MODEL = 'openrouter/z-ai/glm-5.1'

MODEL = 'openrouter/deepseek/deepseek-v4-pro' 
# gives empty responses; handled with recovery attempts

# MODEL = 'openrouter/deepseek/deepseek-v4-flash'
# gives empty responses; handled with recovery attempts
# overshoots [FORCE FINISH] signal; handled with stripping mcp tools
# hallucinates name of tool call; handled  with mcp tool list check

# MODEL = 'gemini/gemini-3.1-flash-lite' 
# need to upgrade to latest Litellm for this
# fast, perfect 
# but can give ServiceUnavailableError due to high demand

def _resolve_token_rates(model: str) -> tuple[float, float]:
    """Per-token (input, output) USD rates for the configured model, pulled from
    LiteLLM's pricing table so it tracks whatever env_vars.MODEL is set to.

    OpenRouter reports cached input inside `prompt_tokens`, so pricing the full
    prompt_token_count slightly over-charges cache hits; LiteLLM does not surface
    a separate cached count here, so we accept that as a conservative estimate.
    Falls back to Claude 3.7 Sonnet list rates ($3/1M in, $15/1M out) if the
    model is unknown to LiteLLM.
    """
    # try:
    #     info = litellm.get_model_info(model)
    #     in_rate = info.get('input_cost_per_token')
    #     out_rate = info.get('output_cost_per_token')
    #     if in_rate and out_rate:
    #         return float(in_rate), float(out_rate)
    # except Exception:
    #     pass
    
    cost_dict = {
        'openrouter/deepseek/deepseek-v4-pro': {
            'input': 4.35e-07,
            'output': 8.7e-07,
        },
        'openrouter/deepseek/deepseek-v4-flash': {
            'input': 9.83e-08,
            'output': 1.966e-07,
        },
        'openrouter/anthropic/claude-sonnet-4.6': {
            'input': 3e-06,
            'output': 15e-06,
        },
        
        'gemini/gemini-3.1-flash-lite': {
            'input': 2.5e-07,
            'output': 1.5e-06,
        },
    }
    return cost_dict[model]['input'], cost_dict[model]['output']

# Resolved once at import; reused by every concurrent job.
INPUT_TOKEN_RATE, OUTPUT_TOKEN_RATE = _resolve_token_rates(MODEL)

# Root of this repository (the directory containing this file).
project_path = os.path.dirname(os.path.abspath(__file__)) + '/'
icc_path = f'{project_path}ICCBot/'

# --- Dockerized validation ---------------------------------------------------
# Each ProcessPool worker owns one long-lived container of this image; script
# validation (the emulator + frida + uiautomator2) runs inside it.
covagent_image = 'covagent:latest'
# Host /dev/kvm group id, passed to `docker run --group-add` so the emulator can
# open /dev/kvm (matches the kvm group baked into the image).
docker_kvm_gid = 108
# Master switch: when '0', fall back to the legacy host-emulator validation path
# and the old app-level (per-AVD) workflow.
# use_docker = os.environ.get('COVAGENT_USE_DOCKER', '1') == '1'
use_docker = True

# Path the host repo is bind-mounted to inside every container (validation and
# instrumented exploration alike). Single source of truth: both docker flows
# mount the project here and set COVAGENT_IN_CONTAINER=1.
container_project_path = '/CovAgent/'

# When this process IS running inside a container (set by `docker run -e`),
# rebase paths to the bind-mounted repo and the container's Android SDK so the
# exact same code resolves correctly inside the container.
if os.environ.get('COVAGENT_IN_CONTAINER') == '1':
    project_path = container_project_path
    icc_path = f'{project_path}ICCBot/'

# Maximum LLM turns for the static analysis agent before forcing wrap-up.
STA_STEP_LIMIT = 15
# When this many steps remain, inject a strategic planning nudge.
STA_STEP_WARN_AT = 5

# Maximum LLM turns for the binary instrumentation agent before forcing wrap-up.
BIN_STEP_LIMIT = 5

delimiter = '------------------------------------------------------------'
delimiter_short = '------------------------------'

# Host Android SDK emulator directory; set ANDROID_HOME (or ANDROID_SDK_ROOT) to your SDK.
_android_sdk = os.environ.get('ANDROID_HOME') or os.environ.get('ANDROID_SDK_ROOT') or os.path.expanduser('~/Android/Sdk')
emulator_dir = os.path.join(_android_sdk, 'emulator') + '/'
emulator_bin = 'emulator'
# Inside the validation container the SDK lives at a fixed path.
if os.environ.get('COVAGENT_IN_CONTAINER') == '1':
    emulator_dir = '/android-sdk/emulator/'
avds = [
    # temu app doesn't work for API >= 29
    ('Pixel_2_1', 5554),
    ('Pixel_2_2', 5565),
    ('Pixel_2_3', 5575),
    ('Pixel_2_4', 5585),
]# -list-avds option to find name

frida_binary_name = 'frida-server-16.7.3-android-x86'

apks = {}

# Need to comment out below when preprocessing for the first time because there's no json files to load
# But no need to comment out the below when preprocessing, as they all load the json files manually

# load baseline stats
if os.path.exists(f'{project_path}mappings_aliases_initialexp.json'):
    # won't exist before the initial exploration, and only be able to run anything other than preprocessing related files
    
    with open(f'{project_path}mappings_aliases_initialexp.json', 'r') as res:
        apks = json.load(res)

    # 4. iterate through transitive mains
    for package_name in apks:
        info_path = f'{project_path}apks/{apks[package_name]['apk_name']}_info.json'
        if os.path.exists(info_path): # checks only the apks with unreachable activities
            with open(info_path, 'r') as f:
                res = json.load(f)
                apks[package_name]['mains'] = res['mains']
                for m in res['mains']:
                    if res['mains'][m] != '':
                        # LHS is to be launched
                        # RHS is to be instrumented
                        apks[package_name]['main'] = (m, res['mains'][m])
                        break
                # apks[package_name] = res

                
                
def model_slug(model: str = None) -> str:
    """Return a filesystem-safe slug from a model identifier.

    Strips routing prefixes ('openrouter/', 'anthropic/') and replaces
    slashes and colons with dashes.
    """
    m = model if model != None else MODEL
    # for prefix in ('openrouter/', 'anthropic/'):
    #     if m.startswith(prefix):
    #         m = m[len(prefix):]
    #         break
    return m.replace('/', '-').replace(':', '-')

print()