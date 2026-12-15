# CovAgent: Overcoming the 30% Curse of Mobile Application Coverage with Agentic AI and Dynamic Instrumentation

[![arXiv](https://img.shields.io/badge/arXiv-2601.21253-B31B1B?logo=arxiv)](https://arxiv.org/abs/2601.21253)
[![Python](https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![License](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

<!-- 📄 Paper: <https://arxiv.org/abs/2601.21253>.  -->

If you use CovAgent in your research, please cite our paper:

```bibtex
@misc{minn2026covagent,
  title         = {CovAgent: Overcoming the 30\% Curse of Mobile Application Coverage with Agentic AI and Dynamic Instrumentation},
  author        = {Minn, Wei and Demissie, Biniam Fisseha and Tun, Yan Naing and Liu, Jiakun and Ceccato, Mariano and Shar, Lwin Khin and Lo, David},
  year          = {2026},
  eprint        = {2601.21253},
  archivePrefix = {arXiv},
  url           = {https://arxiv.org/abs/2601.21253}
}
```

CovAgent raises activity coverage in Android GUI testing in four stages:

1. **Initial exploration.** An off-the-shelf GUI fuzzer (Ape or Fastbot) explores the app to find which activities it cannot reach.
2. **Activation condition inference.** A *static analysis agent* inspects the decompiled Smali and the component transition graph (CTG). It infers why each unreachable activity is unreachable and what is needed to launch it.
3. **Dynamic edge instrumentation.** An *instrumentation agent* writes a Frida script that satisfies those conditions. A *validation agent* runs the script on an emulator and checks that the target activity launches. If it does not, the error is fed back so the script can be refined.
4. **Instrumented exploration.** The validated scripts are injected together into the app, and the fuzzer explores again, now able to reach the previously unreachable activities.

## Repository layout

| Path | Purpose |
| --- | --- |
| `env_vars.py` | Global configuration: LLM model, step limits, paths, emulator/Docker settings, loading of per-app metadata |
| `config/` | `requirements.txt` and `claude_api_key.py.template` (API keys) |
| `docker/dockerfile` | `covagent:latest` image: Android SDK, API 28 emulator (`Pixel_2_1`) and Frida, used for validation and instrumented exploration |
| `bins/frida-server-16.7.3-android-{x86,arm64}` | Frida server pushed into the emulator. Archived here so the pinned version stays available (`x86` is used by default; see `frida_binary_name` in `env_vars.py`) |
| **Preprocessing** | |
| `extract_smali_and_package_name.py` | Decompiles APKs with `apktool` and maps package names to APK names (`mappings.json`) |
| `extract_aliases.py`, `manifest_parser.py` | Extract activity aliases from manifests (`mappings_and_aliases.json`) |
| `extract_initial_exploration.py` | Parses the initial fuzzer runs into reachable/unreachable activities (`mappings_aliases_initialexp.json`) |
| `extract_transitive_mains.py` | Launches each main activity and records where the app actually lands (`apks/<apk>_info.json`) |
| **Activation condition inference** | |
| `agent_sta.py` | Static analysis agent |
| `mcp_server_sta.py` | MCP tools for the agent (activities, classes, Smali method bodies, callers/callees, launching activities from the CTG) |
| **Dynamic edge instrumentation** | |
| `agent_bin.py` | Instrumentation agent, validation agent and their feedback loop |
| `agent_setting.py` | Prompt settings: `FullSetting` and the `NaiveActConds` ablation |
| `mcp_server_bin.py` | MCP tools that expose the static analysis agent's tool-call history |
| `callbacks*.py`, `utils_log.py` | Agent callbacks and logging |
| `utils_val.py`, `template_single.py`, `docker_emulator.py`, `val_runner.py` | Script validation in a fresh emulator container |
| `utils_bin.py` | Bookkeeping for already-attempted activities |
| `ablate_refinement.py` | Builds the "no refinement" ablation from full-setting logs |
| **Instrumented exploration** | |
| `instrument_whole_app.py`, `template_multiple.py` | Inject all validated scripts into the running app |
| `utils_instrumentations.py`, `utils_icc.py` | Load validated scripts and the CTG |
| **Data** | |
| `mappings*.json`, `apks/*_info.json` | Per-app metadata for the studied apps |
| `AndroidAppExplorationBaselines/` (submodule) | Docker harness for the GUI fuzzers (Ape, Fastbot, …), with and without CovAgent instrumentation |
| `ICCBot/` (submodule) | ICCBot, used to build component transition graphs |

## Setup

### Requirements

- Linux x86-64 with KVM enabled (`/dev/kvm`) and Docker
- Python 3.12
- Android SDK platform tools and build tools (`adb`, `aapt`), and `apktool`

### 1. Clone the repository and its submodules

```bash
git clone --recursive https://github.com/weiminn/CovAgent
cd CovAgent
```

If you cloned without `--recursive`, fetch the submodules, including ICCBot's nested `soot-dev`, with:

```bash
git submodule update --init --recursive
```

### 2. Python environment and API keys

```bash
python3 -m venv venv
./venv/bin/pip install -r config/requirements.txt

cp config/claude_api_key.py.template config/claude_api_key.py   # then add your keys
```

Edit `env_vars.py` as needed:

- `MODEL`: the LiteLLM model id. The paper's runs use `openrouter/deepseek/deepseek-v4-pro` and `gemini/gemini-3.1-flash-lite`. Add a price entry to `_resolve_token_rates` for any other model.
- `docker_kvm_gid`: the group id of `/dev/kvm` on your host (`getent group kvm | cut -d: -f3`).
- `STA_STEP_LIMIT` / `BIN_STEP_LIMIT`: per-activity step budgets of the two agents.

### 3. Build the Docker images

**CovAgent** (`covagent:latest`). It is used for script validation and for the instrumented Ape/Fastbot runs:

```bash
docker build -f docker/dockerfile -t covagent:latest \
    --build-arg USER_ID=$(id -u) --build-arg GROUP_ID=$(id -g) \
    --build-arg KVM_GID=$(getent group kvm | cut -d: -f3) \
    docker/
```

**Ape and Fastbot** (`my-android28`). Both fuzzers share one image, which is only needed for the initial, uninstrumented exploration:

```bash
cd AndroidAppExplorationBaselines/tools/ape
docker build --build-arg USER_ID=$(id -u) --build-arg GROUP_ID=$(id -g) -t my-android28 docker/
cd ../../..
```

**ICCBot build environment** (`iccbot-env`). It is used once to compile the ICCBot JAR:

```bash
docker build --build-arg USER_ID=$(id -u) --build-arg GROUP_ID=$(id -g) -t iccbot-env ICCBot/docker/

docker run --rm -v "$PWD":/CovAgent -w /CovAgent/ICCBot iccbot-env \
    mvn -f pom.xml clean package -DskipTests
cp ICCBot/target/ICCBot-jar-with-dependencies.jar ICCBot/ICCBot.jar
```

### 4. Get the APKs

The APKs are not distributed with this repository; obtain them yourself. Put them in `apks/`, named `<apk_name>.apk` as given in `mappings.json`, which also lists the package names of the studied apps. Both CovAgent and the fuzzer containers read the APKs from this directory.

### 5. Extract component transition graphs with ICCBot

ICCBot needs JDK 8 at runtime, so run it in a Java 8 container. It must be launched from inside `ICCBot/`, because it reads `config/config.json` there. The results go to `ICCBot/results/output/<apk_name>/`. CovAgent reads the CTG from `CTGResult/` and the manifest from `ManifestInfo/`.

```bash
for apk in apks/*.apk; do
  docker run --rm -v "$PWD":/CovAgent -w /CovAgent/ICCBot eclipse-temurin:8-jre-alpine \
      java -jar ICCBot.jar -path ../apks/ -name "$(basename "$apk")" \
          -androidJar lib/platforms -time 30 -maxPathNumber 100 \
          -client CTGClient -outputDir results/output
done
```

## Running the pipeline

The scripts are configured by editing the app lists in their `__main__` blocks. All paths are resolved relative to the repository root.

1. **Preprocess**
   ```bash
   ./venv/bin/python -c "import extract_smali_and_package_name as m; m.extract_smali()"  # apktool decompile into apks/<apk_name>/
   ./venv/bin/python extract_smali_and_package_name.py   # -> mappings.json (needs the ICCBot output)
   ./venv/bin/python extract_aliases.py                  # -> mappings_and_aliases.json
   ```
2. **Initial exploration.** From `AndroidAppExplorationBaselines/`, run the fuzzers (`python run_ape.py`, `python run_fastbot.py`). Then, from the repository root:
   ```bash
   ./venv/bin/python extract_initial_exploration.py      # -> mappings_aliases_initialexp.json
   ./venv/bin/python extract_transitive_mains.py         # -> apks/<apk>_info.json (needs a running emulator)
   ```
   The resulting JSON files for the studied apps are already included, so you can skip steps 1–2 if you only want to rerun the agents. You still need the decompiled Smali and the ICCBot output.
3. **Activation condition inference**
   ```bash
   ./venv/bin/python agent_sta.py      # -> logs/<model>/...
   ```
4. **Dynamic edge instrumentation and validation.** Each validation starts its own `covagent:latest` container.
   ```bash
   ./venv/bin/python agent_bin.py      # -> logs/<model>/binary_instrumentations/full/<package>/
   ```
   To run the ablations, change the `__main__` block of `agent_bin.py` (naive activation conditions) or run `ablate_refinement.py` (no refinement).
5. **Instrumented exploration.** From `AndroidAppExplorationBaselines/`, run `python run_ape_covagent.py` or `python run_fastbot_covagent.py`. These start the fuzzer and `instrument_whole_app.py` side by side inside `covagent:latest`.

Successfully validated scripts are marked `[Script Validated Successfully!]` in the per-activity logs under `logs/<model>/binary_instrumentations/`. `utils_instrumentations.py` loads these marked scripts for step 5.

## License

This project is released under the [MIT License](LICENSE). The submodules (`AndroidAppExplorationBaselines`, `ICCBot`) and the bundled Frida server binaries are covered by their own licenses.
