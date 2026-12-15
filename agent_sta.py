from google.adk.agents.callback_context import CallbackContext
from google.adk.artifacts import InMemoryArtifactService
from mcp_server_sta import return_sse_mcp_tools_static
from google.adk.sessions import InMemorySessionService
from google.adk.models import LlmRequest, LlmResponse
from google.adk.tools import ToolContext, BaseTool
from google.adk.models.lite_llm import LiteLlm
from google.adk import Agent, Runner
from google.adk.events import Event
from config.claude_api_key import *
from google.genai import types
from termcolor import colored
from typing import Dict, Any
from utils_log import Logger
import litellm
import env_vars
import asyncio
import time
import os

# OpenRouter occasionally returns a body that litellm cannot parse as JSON,
# surfacing as `litellm.APIError: OpenrouterException - Unable to get json
# response - Expecting value: ...`. This is transient, so retry the request a
# bounded number of times before giving up.
OPENROUTER_MAX_RETRIES = 5
OPENROUTER_RETRY_BACKOFF = 5  # seconds, multiplied by the attempt number

# DeepSeek sometimes ends a run with one (or several) empty final turns
# (0-token responses with no report). When that happens we re-prompt for the
# report; this bounds how many such recovery attempts we make before giving up.
EMPTY_FINISH_MAX_RETRIES = 5

# The model occasionally hallucinates a tool name that isn't registered, which
# makes ADK raise a ValueError and abort the run. We re-prompt the agent to use
# a real tool; this bounds how many such recoveries we attempt before giving up.
HALLUCINATED_TOOL_MAX_RETRIES = 5

# Catch-all for any other per-step failure (e.g. the model streaming malformed
# function-call argument JSON, which surfaces as `json.JSONDecodeError:
# Unterminated string starting at: ...`, a ValueError subclass that none of the
# specific handlers match). Rather than let one bad step abort the whole run, we
# re-prompt the agent to retry; this bounds how many such recoveries we attempt.
STEP_ERROR_MAX_RETRIES = 5


def _is_openrouter_json_error(exc: Exception) -> bool:
    """True for the transient OpenRouter 'Unable to get json response' APIError."""
    if not isinstance(exc, litellm.APIError):
        return False
    msg = str(exc)
    return "Unable to get json response" in msg or "Expecting value" in msg


def _hallucinated_tool_name(exc: Exception) -> str | None:
    """Return the bad tool name if `exc` is ADK's missing-tool ValueError, else None.

    When the model hallucinates a tool that isn't registered, ADK raises
    `ValueError('Function <name> is not found in the tools_dict.')` from
    google.adk.flows.llm_flows.functions._get_tool_and_context, which otherwise
    aborts the whole run (e.g. com.mcdonalds.superapp calling get_callers_methods,
    which doesn't exist — the real tool is get_caller_methods). We catch it and
    re-prompt the agent so it can recover instead of dying mid-analysis.
    """
    if not isinstance(exc, ValueError):
        return None
    msg = str(exc)
    prefix, suffix = "Function ", " is not found in the tools_dict."
    if msg.startswith(prefix) and msg.endswith(suffix):
        return msg[len(prefix):-len(suffix)]
    return None

async def async_main(logger: Logger):

    session_service = InMemorySessionService()
    artifacts_service = InMemoryArtifactService()
    print(colored(text="Creating session...", color='blue'))
    session = await session_service.create_session(
        app_name=env_vars.APP_NAME,
        user_id="sta_agent",
        session_id="sta_agent_session",

        state={},
        # can explicity prompt the agent to retrieve the state value
        # or update using output_key attribute in Agent
        # or update by emitting event wrapping state change
        # or update from inside callback by accessing the state directly
        # or update session_service.get_session.state['key'] (not recommended)

    )
    print(colored(text="Session created!", color='blue'))

    content = types.Content(role='user', parts=[types.Part(text=logger.activity_name)])

    def a_cb1(callback_context: CallbackContext):

        agent_name = callback_context.agent_name
        invocation_id = callback_context.invocation_id
        current_state = callback_context.state.to_dict()

        # can check state of session inside session_service.create_session(state={})
        # can use as gatekeeper for validation or control flow
        # to skip the agent, return Content instead of None

        logger.write_log(f'[BEFORE AGENT]\n{agent_name}: {invocation_id}\n')
        logger.write_log(f'[BEFORE AGENT STATE]\n{current_state}\n')
        logger.write_log(env_vars.delimiter+'\n')

        return None

    def a_cb2(callback_context: CallbackContext):

        agent_name = callback_context.agent_name
        invocation_id = callback_context.invocation_id
        current_state = callback_context.state.to_dict()

        # can replace agent's output by returning Content object
        # to use agent's original output, return None

        logger.write_log(f'[AFTER AGENT]\n{agent_name}: {invocation_id}\n')
        logger.write_log(f'[AFTER AGENT STATE]\n{current_state}\n')
        logger.write_log(env_vars.delimiter+'\n')
        return None

    def m_cb1(callback_context: CallbackContext, llm_request: LlmRequest):

        agent_name = callback_context.agent_name
        if llm_request.contents and llm_request.contents[-1].role == 'user':
             if llm_request.contents[-1].parts:
                if llm_request.contents[-1].parts[0].text:
                    last_user_message = llm_request.contents[-1].parts[0].text
                    logger.write_log(f'[LLM PROMPT]\n{last_user_message}\n')
                    logger.write_log(env_vars.delimiter+'\n')

        # can modify system prompt or system config, inject few-shot examples, or request-level caching

        return None

    def m_cb2(callback_context: CallbackContext, llm_response: LlmResponse):

        agent_name = callback_context.agent_name
        if llm_response.content and llm_response.content.parts:
            # Assuming simple text response for this example

            if llm_response.content.parts[0].text:
                original_text = llm_response.content.parts[0].text
                logger.write_log(
                    f"[LLM RESPONSE] Text:\n{original_text}\n"
                )
            elif llm_response.content.parts[0].function_call:
                logger.write_log(
                    f"[LLM RESPONSE] Function call:\n{str(llm_response.content.parts[0].function_call)}\n"
                )
            logger.write_log(env_vars.delimiter+'\n')

        # can also censor sensitive information or do reformatting or saving to session state

        # time.sleep(.5)
        return None

    def t_cb1(tool: BaseTool, args: Dict[str, Any], tool_context: ToolContext):
        logger.write_log(f"[MCP TOOL CALL]\nname: {tool.name}\nargs: {args}\n")
        logger.write_log(env_vars.delimiter+'\n')
        return None

    def t_cb2(
            tool: BaseTool,
            args: Dict[str, Any],
            tool_context: ToolContext,
            tool_response: Dict):

        logger.write_log(f"[MCP TOOL RESPONSE]\n{tool_response.content[0].text}\n")
        logger.write_log(env_vars.delimiter+'\n')

        return None

    static_tools = return_sse_mcp_tools_static(logger.package_name)
    static_analysis_agent = Agent(
        name="static_analysis_agent",
        model=LiteLlm(model=env_vars.MODEL),
        description="Has access to decompiled Smali code of the Android app, and can analyze the decompiled Smali code of Android app and provide code-level control-flow and data-flow insights.",
        instruction=f"""
        You are a Smali language (Dalvik assembly) expert analyzing decompiled Android application. Your task is to analyze the dependencies and preconditions for successfully launching a given activity in the {logger.package_name} app that was not covered during the previous automated GUI-driven app exploration.

        IMPORTANT — BUDGET CONSTRAINT: You have at most {env_vars.STA_STEP_LIMIT} reasoning steps (LLM turns) to complete this analysis. Plan your tool calls carefully to stay within budget. Prioritise breadth over depth — retrieve only the methods most likely to reveal activation conditions, and stop recursing as soon as you have enough evidence to write the final report.

        Always use the following chain-of-thought reasoning to investigate the dependencies and preconditions for enabling the coverage of the activity during the next automated exploration.

        Step 1: Forward Analysis
        Inspect the body of onCreate, onStart or onResume lifecycle hooks of the target activity
        - Inspect control-flow of the lifecycle hook body implementations and derive conditions for the successful launching of the activity.
        - Inspect variables declared and used inside to the body and determine the required data to launch the activity successfully such as Intent objects and other variables such as global and environment variables.
        - If need to, recursively inspect the bodies of methods invoked by the onCreate method for a more complete set of control-flow and data dependencies.
        - Derive the desired logical flow of statements achievable via Frida instrumentation of one or more of the lifecycle hooks' body implementations that can launch the target activity successfully.

        Step 2: Backward Analysis
        Inspect the body of source methods that call the `startActivity` to launch the target activity.
        - If launching source method is available, analyze variables declared and used inside the source methods' bodies and determine the required data to launch the target activity successfully such as Intent objects and other variables such as global and environment variables.
        - If available and needed, recursively inspect the bodies of methods that calls the source method for a more complete information on data dependencies.

        Step 3: Launching the target activity
        Derive the desired logical flow of statements achievable via Frida instrumentation to directly launch the target activity successfully using `startActivity`.
        - Use the information from previous steps of forward and backward analyses to figure out the dependencies for a successful launch of the target activity.

        Finally, present in a list form the detailed results of forwards and backwards analysis of the app's code, and the dependencies and preconditions for successfully launching the target activity.
        - The details should be comprehensive enough for generating an effective Frida instrumentation script in Javascript which is supposed to launch the target activity successfully.
        """,
        tools=[static_tools],
        before_agent_callback=a_cb1,
        after_agent_callback=a_cb2,
        before_model_callback=m_cb1,
        after_model_callback=m_cb2,
        before_tool_callback=t_cb1,
        after_tool_callback=t_cb2,
        # output_key="launch_dependencies"
    )

    # inspect other lifecyle hooks in Forward analysis
    # Inspect the body of onCreate, onStart or onResume lifecycle hooks of the main activity, {env_vars.apk_packages[apk_no][2]}

    # try to invoke the launching method in Step 2
    # - If more than one launching source method is available, recommend the source method that is most likely to successfully launch the target activity with data dependencies that is the easiest to satisfy.

    # invoke the launching method in Step 3
    # Derive the desired logical flow of statements achievable via Frida instrumentation to invoke the recommended source method from Step 2 to launch the target activity.
    # - If Step 2 cannot find any source method that launches the target activity, solve for the direct launch of the activity by directly calling `startActivity`.
    # - If source method from Step 2 is available, DO NOT provide information or discuss about direct launch approach; only discuss the invocation of the source method for launching the target activity.

    runner = Runner(
        app_name=env_vars.APP_NAME,
        agent=static_analysis_agent,
        # agent=root_agent,
        artifact_service=artifacts_service,
        session_service=session_service,
    )

    print(colored(text="Running agent...", color='blue'))

    step_count = 0
    warn_injected = False
    force_injected = False

    def _final_report_text(event):
        """Return the non-empty final-response text of an event, else None.

        DeepSeek sometimes ends a run with a final turn whose text part is
        empty/whitespace (logged as a 0-token event). That is not a usable
        report, so treat it as 'no report produced'.
        """
        if not event.is_final_response():
            return None
        if not (event.content and event.content.parts):
            return None
        text = event.content.parts[0].text
        if text and text.strip():
            return text
        return None

    # The runner is re-invoked with a follow-up message when we need to nudge
    # the agent to wrap up.  We keep a reference to the active event stream so
    # we can cleanly exhaust or restart it.
    async def _stream_with_nudges(initial_content):
        nonlocal step_count, warn_injected, force_injected

        current_content = initial_content
        openrouter_attempt = 0
        empty_finish_attempt = 0  # how many empty-finish recoveries we have tried
        hallucinated_tool_attempt = 0  # recoveries from missing-tool ValueErrors
        step_error_attempt = 0  # recoveries from any other per-step exception
        report_ever_seen = False  # True once ANY run has yielded a real report

        async def _recover_from_step_error(exc):
            """Generic per-step recovery: re-prompt the agent to continue.

            Returns the corrective `Content` to restart the stream with, or None
            once the retry budget is exhausted (signalling the caller to re-raise
            and let the run fail). Used for any per-step exception that the
            specific handlers don't cover — most commonly the model streaming
            malformed function-call argument JSON, which surfaces as
            `json.JSONDecodeError: Unterminated string starting at: ...` and
            would otherwise abort the entire analysis.
            """
            nonlocal step_error_attempt
            if step_error_attempt >= STEP_ERROR_MAX_RETRIES:
                logger.write_gen_log(
                    f'[STEP ERROR GIVE UP] {type(exc).__name__}: {exc} '
                    f'(after {step_error_attempt} recovery attempt(s))'
                )
                print(colored(text=f"[STEP ERROR] {type(exc).__name__}: {exc}; giving up after {step_error_attempt} attempt(s).", color='red'))
                return None
            step_error_attempt += 1
            recover_msg = (
                f"SYSTEM NOTICE: Your previous step failed with an error "
                f"({type(exc).__name__}: {exc}) — most likely a malformed tool "
                f"call. This is recovery attempt {step_error_attempt}/"
                f"{STEP_ERROR_MAX_RETRIES}. Retry that step: issue a single, "
                "well-formed tool call, or, if you have gathered enough "
                "information, output the complete analysis report now."
            )
            logger.write_gen_log(
                f'[STEP ERROR RECOVERY {step_error_attempt}/'
                f'{STEP_ERROR_MAX_RETRIES}] {type(exc).__name__}: {exc}'
            )
            print(colored(text=f"[STEP ERROR] {type(exc).__name__}: {exc}; re-prompting ({step_error_attempt}/{STEP_ERROR_MAX_RETRIES}).", color='red'))
            return types.Content(role='user', parts=[types.Part(text=recover_msg)])

        while True:
            events_async = runner.run_async(
                session_id=session.id,
                user_id=session.user_id,
                new_message=current_content,
            )

            nudge_content = None  # set when we need to restart the stream
            # Track the model's most recent function-call event so that, if ADK
            # raises the missing-tool ValueError for it, we can append a matching
            # synthetic function_response to keep the session history valid (an
            # orphan function_call with no response can break the next request).
            last_function_call_event = None
            try:
                async for event in events_async:
                    yield event

                    if event.get_function_calls():
                        last_function_call_event = event

                    if _final_report_text(event) is not None:
                        report_ever_seen = True

                    # Count each LLM turn (model response carrying usage metadata).
                    if event.usage_metadata:
                        step_count += 1
                        remaining = env_vars.STA_STEP_LIMIT - step_count
                        logger.write_gen_log(
                            f'[STEP {step_count}/{env_vars.STA_STEP_LIMIT}] remaining={remaining}'
                        )

                        # Warn zone: inject a strategic planning nudge once. We
                        # interrupt the current stream and restart run_async with
                        # the notice as a fresh user prompt, so the model sees it
                        # as a [LLM PROMPT] and plans its remaining steps.
                        if (
                            not warn_injected
                            and not force_injected
                            and remaining <= env_vars.STA_STEP_WARN_AT
                            and remaining > 0
                        ):
                            warn_injected = True
                            warn_msg = (
                                f"SYSTEM NOTICE: You have {remaining} reasoning step(s) left "
                                f"(out of {env_vars.STA_STEP_LIMIT} total). "
                                "Plan the remaining steps strategically: prioritise the most "
                                "critical missing information, avoid redundant tool calls, and "
                                "prepare to deliver the final analysis report as soon as possible."
                            )
                            logger.write_gen_log(f'[WARN NUDGE] {warn_msg}')
                            print(colored(text=f"[STEP LIMIT] Warning nudge injected at step {step_count}.", color='yellow'))
                            nudge_content = types.Content(
                                role='user',
                                parts=[types.Part(text=warn_msg)],
                            )
                            break  # restart run_async with the nudge as the prompt

                        # Hard limit: force the final report. Restart run_async
                        # one last time with the notice as the prompt. We do NOT
                        # break on the subsequent final-response event: that would
                        # abandon the stream before ADK fires after_agent_callback
                        # (which writes [AFTER AGENT]). Instead we let the forced
                        # run drain naturally and rely on force_injected to block
                        # any further restart below.
                        #
                        # Skip forcing if a real report was already produced (the
                        # step limit can be crossed by a trailing empty turn even
                        # though the report landed a few steps earlier); forcing
                        # then would needlessly restart and risk an empty force run.
                        if (
                            not force_injected
                            and not report_ever_seen
                            and step_count >= env_vars.STA_STEP_LIMIT
                        ):
                            force_injected = True
                            # The [FORCE FINISH] notice alone does not guarantee
                            # the agent stops calling tools (it occasionally
                            # ignores it and keeps recursing past the limit, e.g.
                            # com.evancharlton.mileage ImportActivity overshooting
                            # to step 24). Strip the agent of all MCP tools so the
                            # next request carries no tool declarations and the
                            # model physically cannot make another tool call —
                            # canonical_tools()/tools_dict are rebuilt from
                            # agent.tools each turn, so this takes effect on the
                            # forced run that follows.
                            static_analysis_agent.tools = []
                            force_msg = (
                                "SYSTEM NOTICE: You have reached the maximum number of reasoning "
                                f"steps ({env_vars.STA_STEP_LIMIT}). "
                                "Stop all further tool calls immediately and output the complete "
                                "analysis report right now based on everything you have gathered so far."
                            )
                            logger.write_gen_log(f'[FORCE FINISH] {force_msg}')
                            print(colored(text=f"[STEP LIMIT] Force-finish injected at step {step_count}.", color='red'))
                            nudge_content = types.Content(
                                role='user',
                                parts=[types.Part(text=force_msg)],
                            )
                            break
            except ValueError as e:
                # The model called a tool that isn't registered; ADK raised
                # 'Function <name> is not found in the tools_dict.' and aborted
                # the stream. Re-prompt the agent (without advancing the nudge
                # state) so it can pick a real tool or write the report, instead
                # of letting the whole run die. The bad function call was already
                # appended to history, so the model sees what it tried.
                bad_tool = _hallucinated_tool_name(e)
                if bad_tool is None:
                    # A ValueError that isn't the missing-tool case — most often
                    # `json.JSONDecodeError` (a ValueError subclass) from the
                    # model streaming malformed function-call argument JSON. Hand
                    # it to the generic per-step recovery instead of re-raising.
                    recovered = await _recover_from_step_error(e)
                    if recovered is None:
                        raise
                    current_content = recovered
                    continue
                if hallucinated_tool_attempt >= HALLUCINATED_TOOL_MAX_RETRIES:
                    raise
                hallucinated_tool_attempt += 1

                # The orphaned function_call was already streamed and persisted
                # to the session; pair it with a synthetic error function_response
                # so the next request isn't a function_call with no response.
                if last_function_call_event is not None:
                    for fc in last_function_call_event.get_function_calls():
                        if fc.name != bad_tool:
                            continue
                        part = types.Part.from_function_response(
                            name=fc.name,
                            response={'error': f'Tool `{fc.name}` does not exist.'},
                        )
                        part.function_response.id = fc.id
                        await session_service.append_event(
                            session=session,
                            event=Event(
                                invocation_id=last_function_call_event.invocation_id,
                                author=static_analysis_agent.name,
                                content=types.Content(role='user', parts=[part]),
                                branch=last_function_call_event.branch,
                            ),
                        )

                valid_tools = ", ".join(
                    t.name for t in await static_analysis_agent.canonical_tools()
                )
                recover_msg = (
                    f"SYSTEM NOTICE: The tool `{bad_tool}` does not exist and your "
                    f"previous tool call failed (attempt {hallucinated_tool_attempt}/"
                    f"{HALLUCINATED_TOOL_MAX_RETRIES}). The only available tools are: "
                    f"{valid_tools}. Either call one of these exact tool names, or, if "
                    "you have gathered enough information, output the complete analysis "
                    "report now."
                )
                logger.write_gen_log(
                    f'[HALLUCINATED TOOL RECOVERY {hallucinated_tool_attempt}/'
                    f'{HALLUCINATED_TOOL_MAX_RETRIES}] {recover_msg}'
                )
                print(colored(text=f"[HALLUCINATED TOOL] Agent called missing tool `{bad_tool}`; re-prompting ({hallucinated_tool_attempt}/{HALLUCINATED_TOOL_MAX_RETRIES}).", color='red'))
                current_content = types.Content(
                    role='user',
                    parts=[types.Part(text=recover_msg)],
                )
                continue  # restart the while loop with the corrective prompt
            except litellm.APIError as e:
                # Transient OpenRouter JSON-parse failure: recreate the stream
                # and retry the same message without advancing the nudge state.
                if not _is_openrouter_json_error(e) or openrouter_attempt >= OPENROUTER_MAX_RETRIES:
                    raise
                openrouter_attempt += 1
                backoff = OPENROUTER_RETRY_BACKOFF * openrouter_attempt
                retry_msg = (
                    f"OpenRouter JSON parse error (attempt {openrouter_attempt}/"
                    f"{OPENROUTER_MAX_RETRIES}); retrying in {backoff}s: {e}"
                )
                logger.write_gen_log(f'[OPENROUTER RETRY] {retry_msg}')
                print(colored(text=f"[OPENROUTER RETRY] {retry_msg}", color='yellow'))
                await asyncio.sleep(backoff)
                continue  # restart the while loop with the same current_content
            except Exception as e:
                # Catch-all for any other per-step failure so a single bad step
                # never aborts the whole run. Re-prompt the agent to retry, up to
                # a bounded number of times, then give up and re-raise.
                recovered = await _recover_from_step_error(e)
                if recovered is None:
                    raise
                current_content = recovered
                continue  # restart the while loop with the corrective prompt

            # Stream advanced without a transport error; reset the retry budgets
            # so a later nudge restart gets a fresh set of attempts.
            openrouter_attempt = 0
            step_error_attempt = 0

            if nudge_content is None:
                # The run ended on its own. If a real report was produced (in this
                # or any earlier run), we are done. But DeepSeek sometimes ends
                # with an empty final turn and no report; in that case re-prompt
                # for the report. A single recovery turn can itself come back
                # empty, so retry a bounded number of times before giving up.
                if report_ever_seen:
                    break
                if empty_finish_attempt >= EMPTY_FINISH_MAX_RETRIES:
                    logger.write_gen_log(
                        f'[EMPTY FINISH GIVE UP] No report after '
                        f'{empty_finish_attempt} recovery attempt(s).'
                    )
                    print(colored(text=f"[EMPTY FINISH] No report after {empty_finish_attempt} attempt(s); giving up.", color='red'))
                    break
                empty_finish_attempt += 1
                recover_msg = (
                    "SYSTEM NOTICE: Your previous turn produced no analysis report. "
                    "Stop all further tool calls immediately and output the complete "
                    "analysis report right now based on everything you have gathered so far."
                )
                logger.write_gen_log(
                    f'[EMPTY FINISH RECOVERY {empty_finish_attempt}/'
                    f'{EMPTY_FINISH_MAX_RETRIES}] {recover_msg}'
                )
                print(colored(text=f"[EMPTY FINISH] Empty final turn; re-prompting for report ({empty_finish_attempt}/{EMPTY_FINISH_MAX_RETRIES}).", color='red'))
                current_content = types.Content(
                    role='user',
                    parts=[types.Part(text=recover_msg)],
                )
                continue

            current_content = nudge_content

    events_async = _stream_with_nudges(content)

    report_produced = False
    try:
        cumulative_cost = 0.0
        async for event in events_async:
            if _final_report_text(event) is not None:
                report_produced = True
            if event.usage_metadata:
                # LiteLLM populates usage_metadata per LLM call (not cumulative):
                # prompt_token_count = this call's input tokens, candidates =
                # this call's output tokens. The previous code subtracted the
                # prior event's running total, which is meaningless here — use
                # the per-call counts directly.
                prompt_tokens = event.usage_metadata.prompt_token_count or 0
                candidate_tokens = event.usage_metadata.candidates_token_count or 0
                step_cost = (
                    prompt_tokens * env_vars.INPUT_TOKEN_RATE
                    + candidate_tokens * env_vars.OUTPUT_TOKEN_RATE
                )
                cumulative_cost += step_cost
                logger.write_gen_log(
                    f'{event.author} | # tokens | Prompt: {prompt_tokens} | '
                    f'Candidate: {candidate_tokens} | '
                    f'Total: {event.usage_metadata.total_token_count} | '
                    f'Step cost: ${step_cost:.6f} | '
                    f'Cumulative cost: ${cumulative_cost:.6f}'
                )
            if event.is_final_response():
                if event.content and event.content.parts:
                    final_response_text = event.content.parts[0].text
                elif event.actions and event.actions.escalate:
                    final_response_text = f"Agent escalated: {event.error_message or 'No specific message.'}"
                else:
                    final_response_text = "(no final response content)"
                print(colored(text=f"############# Final Response #############\n\n{final_response_text}", color='green'))
            else:
                for part in event.content.parts:
                    if part.text:
                        print(part.text)
    finally:
        # Always close the per-run MCP stdio subprocess, even if the runner
        # loop raised, so concurrent jobs don't leak subprocesses.
        print("Closing MCP server connection...")
        await static_tools.close()
        print("Cleanup complete.")

    return report_produced

def already_processed(package_name: str) -> set[str]:
    """Scan all of an app's general logs for activities already marked Done.

    Each parallel job writes its own `<ts>-<seq>_general.log`, so there can be
    many general logs per app; the processed set is the union across all of them.
    """
    dir = f"{env_vars.project_path}logs/{env_vars.model_slug()}/extracted_dependencies/{package_name}"
    activities_processed = set()
    if os.path.isdir(dir):
        for f in os.listdir(dir):
            activity_name = f.split('_')[1][:-len('.log')]
            if activity_name == 'general':
                with open(f"{dir}/{f}", 'r') as log:
                    for l in log.readlines():
                        if "'Done ', " in l:
                            activity_name = l.strip().split()[-1][1:-2]
                            activities_processed.add(activity_name)
    return activities_processed

def collect_tasks(package_names: list[str]) -> list[tuple[str, str]]:
    """Build the flat work list of (package_name, activity) pairs across all
    requested apps, excluding activities already analyzed in a previous run."""
    tasks: list[tuple[str, str]] = []
    for package_name in package_names:
        unreachable = (
            set(env_vars.apks[package_name]['ape']['unreachable'])
            .union(set(env_vars.apks[package_name]['fastbot']['unreachable']))
        )
        remaining = unreachable.difference(already_processed(package_name))
        print(package_name, len(remaining))
        for activity_name in remaining:
            tasks.append((package_name, activity_name))
    return tasks

async def _run_one(package_name: str, activity_name: str, sem: asyncio.Semaphore):
    """Analyze a single activity under the global concurrency cap. Each job owns
    its own Logger (hence its own general + activity log files) and isolates its
    own failures so a single error never aborts the rest of the pool."""
    async with sem:
        logger = Logger(package_name, 'extracted_dependencies', env_vars.model_slug())
        logger.set_activity(activity_name)
        logger.write_gen_log(["Analyzing App:", package_name])
        logger.write_gen_log(["Analyzing Activity", activity_name])
        try:
            report_produced = await async_main(logger)
        except Exception as e:
            logger.write_gen_log(e)
            return
        if not report_produced:
            # No final analysis report was produced (e.g. the model only ever
            # returned empty turns). Do NOT mark Done, so collect_tasks() will
            # re-attempt this activity on the next run.
            logger.write_gen_log(["Failed (no report) ", activity_name])
            print(colored(text=f"[NO REPORT] {package_name} / {activity_name} produced no report; will be re-attempted.", color='red'))
            return
        logger.write_gen_log(["Done ", activity_name])

async def async_orchestrate(tasks: list[tuple[str, str]], max_parallel: int):
    """Run the flat pool of (app, activity) tasks concurrently, capped by a
    single global semaphore shared across all apps."""
    sem = asyncio.Semaphore(max_parallel)
    print(colored(text=f"Analyzing {len(tasks)} activities, max {max_parallel} in parallel...", color='blue'))
    await asyncio.gather(*[
        _run_one(package_name, activity_name, sem)
        for package_name, activity_name in tasks
    ])

async def analyze_single(package_name: str, activity_name: str):
    """Analyze exactly one activity, regardless of reachability or whether it was
    already processed. For testing/debugging a specific activity in isolation."""
    sem = asyncio.Semaphore(1)
    print(colored(text=f"[SINGLE] Analyzing {package_name} / {activity_name}", color='blue'))
    await _run_one(package_name, activity_name, sem)

if __name__ == '__main__':

    # Export whichever provider keys are configured in config/claude_api_key.py;
    # LiteLLM picks the one matching env_vars.MODEL (openrouter/, gemini/, anthropic/).
    os.environ["OPENROUTER_API_KEY"] = OPENROUTER_API_KEY[0]
    os.environ["GEMINI_API_KEY"] = GEMINI_API_KEY[0]
    os.environ["ANTHROPIC_API_KEY"] = ANTHROPIC_API_KEY[0]

    # --- Single-activity test mode -------------------------------------------
    # Set TEST_SINGLE to analyze one specific activity in isolation, bypassing
    # collect_tasks()/already_processed(). Leave it None for the normal batch run.
    # TEST_SINGLE = ('com.evancharlton.mileage', 'com.evancharlton.mileage.ServiceIntervalActivity')
    
    # Overshotting past [FORCE FINISH SIGNAL]
    # TEST_SINGLE = ('com.evancharlton.mileage', 'com.evancharlton.mileage.ImportActivity')
    # TEST_SINGLE = ('com.evancharlton.mileage', 'com.evancharlton.mileage.charts.MinimumDistanceChart')
    # TEST_SINGLE = ('com.evancharlton.mileage', 'om.evancharlton.mileage.ServiceIntervalsListActivity')
    # TEST_SINGLE = ('com.mcdonalds.superapp', 'com.mcdonalds.oneappdelivery.activity.OneAppDeliveryActivity')

    # if TEST_SINGLE is not None:
    #     asyncio.run(analyze_single(*TEST_SINGLE))
    #     import sys
    #     sys.exit(0)
    # -------------------------------------------------------------------------

    # Maximum number of activities analyzed concurrently across ALL apps below.
    # Each job opens an OpenRouter LLM stream and a Smali-parsing MCP subprocess
    # that loads the whole app into memory, so keep this conservative.
    MAX_PARALLEL = 5

    package_names = [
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

    tasks = collect_tasks(package_names)
    print(tasks)
    
    asyncio.run(async_orchestrate(tasks, max_parallel=MAX_PARALLEL))
    
    
    
    