from google.adk.agents.invocation_context import InvocationContext
from google.adk.artifacts import InMemoryArtifactService
from google.adk.sessions import InMemorySessionService
from google.adk.agents import LoopAgent, BaseAgent
from google.adk.events import Event, EventActions
from google.adk.models.lite_llm import LiteLlm
from callbacks_bin import BinCallbacks
from callbacks_val import ValCallbacks
from google.adk import Agent, Runner
from config.claude_api_key import *
from typing import AsyncGenerator
from google.genai import types
from termcolor import colored
from agent_setting import *
from utils_val import *
from utils_log import *
import utils_bin
import env_vars
import asyncio
import litellm
import os
import signal
import subprocess
import sys

# OpenRouter occasionally returns a body that litellm cannot parse as JSON,
# surfacing as `litellm.APIError: OpenrouterException - Unable to get json
# response - Expecting value: ...`. This is transient, so retry the request a
# bounded number of times before giving up.
OPENROUTER_MAX_RETRIES = 5
OPENROUTER_RETRY_BACKOFF = 5  # seconds, multiplied by the attempt number

# DeepSeek sometimes ends the forced final turn with an empty (0-token) response
# and no script. When that happens we re-prompt the bin agent for the script;
# this bounds how many such recovery attempts we make before giving up and
# letting the refinement loop fall through to validation. Mirrors the same
# constant in agent_sta.py.
EMPTY_FINISH_MAX_RETRIES = 5

# The model occasionally hallucinates a tool name that isn't registered, which
# makes ADK raise a ValueError and abort the run. We re-prompt the agent to use
# a real tool; this bounds how many such recoveries we attempt before giving up.
HALLUCINATED_TOOL_MAX_RETRIES = 5

# Catch-all for any other per-step failure (e.g. the model streaming malformed
# function-call argument JSON, which surfaces as `json.JSONDecodeError:
# Unterminated string starting at: ...`, a ValueError subclass that none of the
# specific handlers match, or transient Gemini 503 ServiceUnavailableErrors).
# Rather than let one bad step abort the whole run, we re-prompt the agent to
# retry; this bounds how many such recoveries we attempt.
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
    `ValueError('Function <name> is not found in the tools_dict.')`, which
    otherwise aborts the whole run. We catch it and re-prompt the agent so it
    can recover instead of dying mid-generation.
    """
    if not isinstance(exc, ValueError):
        return None
    msg = str(exc)
    prefix, suffix = "Function ", " is not found in the tools_dict."
    if msg.startswith(prefix) and msg.endswith(suffix):
        return msg[len(prefix):-len(suffix)]
    return None

async def async_main(logger, setting_cls: type[AgentSetting] = FullSetting):

    package_name = logger.package_name
    activity_name = logger.activity_name

    session_service = InMemorySessionService()
    artifacts_service = InMemoryArtifactService()
    print(colored(text="Creating session...", color='blue'))
    session = await session_service.create_session(
        app_name=env_vars.APP_NAME,
        user_id="covagent",
        session_id="covagent_session",
        state={
            'phase': 'Generate',
            'loop': False,
            'package_name': package_name,
            'target_activity': activity_name,
        },
    )
    print(colored(text="Session created!", color='blue'))

    logger.write_gen_log(f"Generating instrumentation for activity {activity_name} in app {package_name}.")

    setting: AgentSetting = setting_cls(package_name, activity_name)

    BinCallbacks.step_count = 0
    BinCallbacks.force_injected = False
    BinCallbacks.loop_count = 0
    BinCallbacks.recovering = False
    BinCallbacks.step_error_attempt = 0
    BinCallbacks.hallucinated_tool_attempt = 0
    BinCallbacks.empty_finish_attempt = 0
    BinCallbacks.openrouter_attempt = 0
    BinCallbacks.forcing = False
    BinCallbacks.script_this_force = False

    content = types.Content(role='user', parts=[types.Part(text=setting.prompt)])

    bin_instruction = (
        f"IMPORTANT — BUDGET CONSTRAINT: You have at most {env_vars.BIN_STEP_LIMIT} "
        "reasoning steps (LLM turns) to complete this task. Plan your work carefully "
        "to stay within budget and output the final Frida script as soon as you have "
        "enough information.\n\n"
    ) + setting.instruction

    binary_instrumentation_agent = Agent(
        name="binary_instrumentation_agent",
        model=LiteLlm(model=env_vars.MODEL),
        description="Binary Instrumentation Agent",
        instruction=bin_instruction,
        tools=setting.tools,
        before_agent_callback=BinCallbacks.b_a_cb1,
        after_agent_callback=BinCallbacks.b_a_cb2,
        before_model_callback=BinCallbacks.b_m_cb1,
        after_model_callback=BinCallbacks.b_m_cb2,
        before_tool_callback=BinCallbacks.b_t_cb1,
        after_tool_callback=BinCallbacks.b_t_cb2,
        output_key="current_code"
    )

    # Snapshot the agent's toolset so we can strip it on force-finish (to stop
    # the model exploring once the step budget is spent) and reinstate it at the
    # start of each genuine refinement iteration. `setting.tools` is `[self.mcp]`
    # for FullSetting and `[]` for AblatedSetting — restoring `[]` is a no-op.
    # b_a_cb1 reinstates these at the start of every genuine new loop iteration
    # (which can begin within an ongoing forced run_async stream, not just on a
    # fresh one), so the callback owns reinstatement.
    original_tools = list(binary_instrumentation_agent.tools)
    BinCallbacks.agent = binary_instrumentation_agent
    BinCallbacks.original_tools = original_tools

    script_validation_agent = Agent(
        name="script_validation_agent",
        description="Script Validation Agent",
        model=LiteLlm(model=env_vars.MODEL),
        before_agent_callback=ValCallbacks.v_a_cb1,
        after_agent_callback=ValCallbacks.v_a_cb2,
        before_model_callback=ValCallbacks.v_m_cb1,

        # skipped as before_model callback is hooked
        # after_model_callback=v_m_cb2,

        # no tools needed
        # before_tool_callback=v_t_cb1,
        # after_tool_callback=v_t_cb2,

        # output_key="message" # set via callback
    )

    MAX_LOOP_ITERATIONS = 5

    class CheckStatusAndEscalate(BaseAgent):
        async def _run_async_impl(self, ctx: InvocationContext) -> AsyncGenerator[Event, None]:
            loop = ctx.session.state["loop"]
            if not loop or BinCallbacks.loop_count >= MAX_LOOP_ITERATIONS:
                yield Event(author=self.name, actions=EventActions(escalate=True))

    root_agent = LoopAgent(
        name="refinement_loop",
        sub_agents=[
            binary_instrumentation_agent,
            script_validation_agent,
            CheckStatusAndEscalate(name="loop_escape_agent")
        ],
        max_iterations=MAX_LOOP_ITERATIONS
    )

    runner = Runner(
        app_name=env_vars.APP_NAME,
        agent=root_agent,
        artifact_service=artifacts_service,
        session_service=session_service,
    )

    print(colored(text="Running agent...", color='blue'))

    def _final_script_text(event):
        """Return the non-empty final-response text of a bin-agent event, else None.

        DeepSeek sometimes ends the forced turn with a final response whose text
        part is empty/whitespace (logged as a 0-token event). That is not a usable
        script, so treat it as 'no script produced'. Only the binary
        instrumentation agent's output counts — the validation agent also emits
        final responses (its feedback text), which we must not mistake for a
        script.
        """
        if event.author != binary_instrumentation_agent.name:
            return None
        if not event.is_final_response():
            return None
        if not (event.content and event.content.parts):
            return None
        text = event.content.parts[0].text
        if text and text.strip():
            return text
        return None

    async def _settle_orphan_function_call(fc_event):
        """Append a synthetic function_response for an unanswered function_call.

        The force-finish / empty-recovery break interrupts the stream on the very
        event that carries the model's function_call, BEFORE ADK runs the tool and
        appends its function_response. That leaves an orphan `assistant: tool_calls`
        message in the session with no matching `tool` reply, which DeepSeek (and
        most providers) answer with an empty 0-token turn — and the orphan persists
        across every later loop iteration, so the whole run dies producing nothing.
        Pair the orphan with a synthetic response to keep the history valid, exactly
        as agent_sta.py does for its hallucinated-tool recovery.
        """
        if fc_event is None:
            return
        for fc in fc_event.get_function_calls():
            part = types.Part.from_function_response(
                name=fc.name,
                response={
                    'note': 'Tool call skipped: step budget reached, finish now.'
                },
            )
            part.function_response.id = fc.id
            await session_service.append_event(
                session=session,
                event=Event(
                    invocation_id=fc_event.invocation_id,
                    author=binary_instrumentation_agent.name,
                    content=types.Content(role='user', parts=[part]),
                    branch=fc_event.branch,
                ),
            )
            logger.write_gen_log(
                f'[ORPHAN TOOL SETTLED] Synthetic response appended for `{fc.name}`.'
            )

    async def _stream_with_nudges(initial_content):
        current_content = initial_content
        # Force-finish / empty-recovery state for the CURRENT loop iteration.
        # `BinCallbacks.forcing` stays True from the first force injection until
        # the forced turn yields a real script (or we give up); while it is True,
        # tools are kept stripped and the empty-recovery branch is armed.
        # These live on BinCallbacks so they can be reset at the start of each
        # genuine loop iteration by b_a_cb1.
        # Action to take after the inner stream ends: 'recover' to re-prompt the
        # bin agent for a script (empty forced turn), else None (run finished).
        post_action = None

        async def _recover_from_step_error(exc):
            """Generic per-step recovery: re-prompt the agent to continue.

            Returns the corrective `Content` to restart the stream with, or None
            once the retry budget is exhausted (signalling the caller to re-raise
            and let the run fail). Used for any per-step exception that the
            specific handlers don't cover — most commonly transient Gemini 503
            ServiceUnavailableErrors and the model streaming malformed
            function-call argument JSON (`json.JSONDecodeError`), both of which
            would otherwise abort the entire generation.
            """
            if BinCallbacks.step_error_attempt >= STEP_ERROR_MAX_RETRIES:
                logger.write_gen_log(
                    f'[STEP ERROR GIVE UP] {type(exc).__name__}: {exc} '
                    f'(after {BinCallbacks.step_error_attempt} recovery attempt(s))'
                )
                print(colored(text=f"[STEP ERROR] {type(exc).__name__}: {exc}; giving up after {BinCallbacks.step_error_attempt} attempt(s).", color='red'))
                return None
            BinCallbacks.step_error_attempt += 1
            recover_msg = (
                f"SYSTEM NOTICE: Your previous step failed with an error "
                f"({type(exc).__name__}: {exc}) — most likely a malformed tool "
                f"call or transient API error. This is recovery attempt {BinCallbacks.step_error_attempt}/"
                f"{STEP_ERROR_MAX_RETRIES}. Retry that step: issue a single, "
                "well-formed tool call, or, if you have gathered enough "
                "information, output the complete Frida instrumentation script now."
            )
            logger.write_gen_log(
                f'[STEP ERROR RECOVERY {BinCallbacks.step_error_attempt}/'
                f'{STEP_ERROR_MAX_RETRIES}] {type(exc).__name__}: {exc}'
            )
            print(colored(text=f"[STEP ERROR] {type(exc).__name__}: {exc}; re-prompting ({BinCallbacks.step_error_attempt}/{STEP_ERROR_MAX_RETRIES}).", color='red'))
            return types.Content(role='user', parts=[types.Part(text=recover_msg)])

        while True:
            events_async = runner.run_async(
                session_id=session.id,
                user_id=session.user_id,
                new_message=current_content,
            )

            nudge_content = None
            post_action = None
            # Track the bin agent's most recent function-call event so that, if we
            # break the stream before ADK runs that tool, we can settle the orphan
            # with a synthetic function_response (see _settle_orphan_function_call).
            last_function_call_event = None
            try:
                async for event in events_async:
                    yield event

                    if event.author == binary_instrumentation_agent.name and event.get_function_calls():
                        last_function_call_event = event

                    if _final_script_text(event) is not None:
                        BinCallbacks.script_this_force = True

                    if event.usage_metadata and event.author == binary_instrumentation_agent.name:
                        BinCallbacks.step_count += 1
                        remaining = env_vars.BIN_STEP_LIMIT - BinCallbacks.step_count
                        logger.write_gen_log(
                            f'[STEP {BinCallbacks.step_count}/{env_vars.BIN_STEP_LIMIT}] remaining={remaining}'
                        )

                        # The forced bin-agent turn has just completed. If it
                        # produced no script (DeepSeek sometimes returns an empty
                        # 0-token turn), break out NOW — before the LoopAgent rolls
                        # on to validation/next iteration in this same stream — and
                        # re-prompt the bin agent for the script. If it DID produce
                        # a script, let the stream continue so validation runs on it.
                        if BinCallbacks.forcing and not BinCallbacks.script_this_force:
                            post_action = 'recover'
                            break

                        if not BinCallbacks.force_injected and BinCallbacks.step_count >= env_vars.BIN_STEP_LIMIT:
                            BinCallbacks.force_injected = True
                            # Strip all tools so the forced turn carries no tool
                            # declarations and the model cannot keep exploring —
                            # it can only emit the final script. b_a_cb1 reinstates
                            # them at the start of the next genuine iteration.
                            binary_instrumentation_agent.tools = []
                            # Begin a fresh force cycle: give this iteration's
                            # force-finish its own clean empty-recovery budget,
                            # independent of any earlier iteration's outcome.
                            BinCallbacks.forcing = True
                            BinCallbacks.script_this_force = False
                            BinCallbacks.empty_finish_attempt = 0
                            force_msg = (
                                "SYSTEM NOTICE: You have reached the maximum number of reasoning "
                                f"steps ({env_vars.BIN_STEP_LIMIT}). "
                                "Stop all further tool calls immediately and output the complete "
                                "Frida instrumentation script immediately to launch the target activity "
                                "based on everything you have gathered so far."
                            )
                            logger.write_gen_log(f'[FORCE FINISH] {force_msg}')
                            print(colored(text=f"[STEP LIMIT] Force-finish injected at step {BinCallbacks.step_count}.", color='red'))
                            nudge_content = types.Content(
                                role='user',
                                parts=[types.Part(text=force_msg)],
                            )
                            break
            except ValueError as e:
                # The model called a tool that isn't registered; ADK raised
                # 'Function <name> is not found in the tools_dict.' and aborted
                # the stream. Re-prompt the agent so it can pick a real tool or
                # write the script, instead of letting the whole run die. The bad
                # function call was already appended to history, so the model sees
                # what it tried. A ValueError that isn't the missing-tool case
                # (e.g. json.JSONDecodeError from malformed function-call args)
                # is handed to the generic per-step recovery.
                bad_tool = _hallucinated_tool_name(e)
                if bad_tool is None:
                    recovered = await _recover_from_step_error(e)
                    if recovered is None:
                        raise
                    # Close the abandoned stream before starting the recovery
                    # turn, otherwise ADK/LiteLLM connection state can leak into
                    # the next run_async response.
                    await events_async.aclose()
                    # If the aborted step streamed a function_call before the
                    # failure, pair it with a synthetic response so history stays
                    # valid for the recovery turn.
                    await _settle_orphan_function_call(last_function_call_event)
                    # Keep this retry within the current refinement iteration so
                    # the before-agent callback does not reset step_count or
                    # increment loop_count (which would make the recovery look
                    # like a new LOOP N+1). Use `recovering` rather than
                    # `force_injected` so the force-finish trigger remains armed.
                    BinCallbacks.recovering = True
                    current_content = recovered
                    continue
                if BinCallbacks.hallucinated_tool_attempt >= HALLUCINATED_TOOL_MAX_RETRIES:
                    raise
                BinCallbacks.hallucinated_tool_attempt += 1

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
                                author=binary_instrumentation_agent.name,
                                content=types.Content(role='user', parts=[part]),
                                branch=last_function_call_event.branch,
                            ),
                        )

                valid_tools = ", ".join(
                    t.name for t in await binary_instrumentation_agent.canonical_tools()
                )
                recover_msg = (
                    f"SYSTEM NOTICE: The tool `{bad_tool}` does not exist and your "
                    f"previous tool call failed (attempt {BinCallbacks.hallucinated_tool_attempt}/"
                    f"{HALLUCINATED_TOOL_MAX_RETRIES}). The only available tools are: "
                    f"{valid_tools}. Either call one of these exact tool names, or, if "
                    "you have gathered enough information, output the complete Frida "
                    "instrumentation script now."
                )
                logger.write_gen_log(
                    f'[HALLUCINATED TOOL RECOVERY {BinCallbacks.hallucinated_tool_attempt}/'
                    f'{HALLUCINATED_TOOL_MAX_RETRIES}] {recover_msg}'
                )
                print(colored(text=f"[HALLUCINATED TOOL] Agent called missing tool `{bad_tool}`; re-prompting ({BinCallbacks.hallucinated_tool_attempt}/{HALLUCINATED_TOOL_MAX_RETRIES}).", color='red'))
                # Treat this retry as a continuation of the current iteration so
                # b_a_cb1 does not reset counters or log a new LOOP.
                BinCallbacks.recovering = True
                current_content = types.Content(
                    role='user',
                    parts=[types.Part(text=recover_msg)],
                )
                continue
            except litellm.APIError as e:
                if not _is_openrouter_json_error(e) or BinCallbacks.openrouter_attempt >= OPENROUTER_MAX_RETRIES:
                    raise
                BinCallbacks.openrouter_attempt += 1
                backoff = OPENROUTER_RETRY_BACKOFF * BinCallbacks.openrouter_attempt
                msg = (
                    f"OpenRouter JSON parse error (attempt {BinCallbacks.openrouter_attempt}/"
                    f"{OPENROUTER_MAX_RETRIES}); retrying in {backoff}s: {e}"
                )
                logger.write_gen_log(f'[OPENROUTER RETRY] {msg}')
                print(colored(text=f"[OPENROUTER RETRY] {msg}", color='yellow'))
                await asyncio.sleep(backoff)
                # Treat this retry as a continuation of the current iteration so
                # b_a_cb1 does not reset counters or log a new LOOP.
                BinCallbacks.recovering = True
                continue
            except Exception as e:
                # Catch-all for any other per-step failure so a single bad step
                # never aborts the whole run. Re-prompt the agent to retry, up to
                # a bounded number of times, then give up and re-raise.
                recovered = await _recover_from_step_error(e)
                if recovered is None:
                    raise
                # Close the abandoned stream before starting the recovery turn,
                # otherwise ADK/LiteLLM connection state can leak into the next
                # run_async response.
                await events_async.aclose()
                # If the aborted step streamed a function_call before the
                # failure, pair it with a synthetic response so history stays
                # valid for the recovery turn.
                await _settle_orphan_function_call(last_function_call_event)
                # Keep this retry within the current refinement iteration so the
                # before-agent callback does not reset step_count or increment
                # loop_count (which would make the recovery look like a new LOOP
                # N+1). Use `recovering` rather than `force_injected` so the
                # force-finish trigger remains armed.
                BinCallbacks.recovering = True
                current_content = recovered
                continue

            # If we broke out of the stream early (force-finish or empty-recovery)
            # rather than letting it run to exhaustion, close the abandoned async
            # generator before restarting run_async. ADK/LiteLLM hold an open HTTP
            # response stream that aclose() lets unwind via its finally/context
            # managers; skipping this left the connection half-consumed and the
            # NEXT run_async response came back truncated (e.g. a script cut off
            # at `console.log("[*] F` with 0 usage tokens). aclose() on an
            # already-exhausted generator is a safe no-op.
            if nudge_content is not None or post_action == 'recover':
                await events_async.aclose()
                # The break may have interrupted the stream on the event carrying
                # the model's function_call, before ADK ran the tool. Settle that
                # orphan so the next request's history is valid — otherwise
                # DeepSeek answers every subsequent turn (and every later loop
                # iteration) with an empty 0-token response and the run dies.
                await _settle_orphan_function_call(last_function_call_event)

            # Empty forced turn: re-prompt the bin agent for the script, keeping
            # tools stripped, up to a bounded number of attempts. Mirrors
            # agent_sta.py's empty-finish recovery, but here we intercept right
            # after the forced turn so the empty script never reaches validation.
            if post_action == 'recover':
                if BinCallbacks.empty_finish_attempt >= EMPTY_FINISH_MAX_RETRIES:
                    logger.write_gen_log(
                        f'[EMPTY FINISH GIVE UP] No script after '
                        f'{BinCallbacks.empty_finish_attempt} recovery attempt(s); '
                        'letting validation handle the empty output.'
                    )
                    print(colored(text=f"[EMPTY FINISH] No script after {BinCallbacks.empty_finish_attempt} attempt(s); giving up.", color='red'))
                    # Fall through with the same forced prompt one last time so the
                    # LoopAgent completes its iteration (validation feeds back the
                    # missing script and the refinement loop continues normally).
                    BinCallbacks.forcing = False
                    BinCallbacks.force_injected = False
                    continue
                BinCallbacks.empty_finish_attempt += 1
                # Keep force_injected set so b_a_cb1 treats this recovery restart
                # as a continuation of the forced turn (no step_count reset, no
                # loop_count bump, no tool reinstatement) — b_a_cb2 cleared it
                # when the empty forced turn ended.
                BinCallbacks.force_injected = True
                recover_msg = (
                    "SYSTEM NOTICE: Your previous turn produced no Frida instrumentation "
                    "script. Stop all further tool calls immediately and output the complete "
                    "Frida instrumentation script right now, wrapped in a "
                    "```javascript ... ``` block, based on everything you have gathered so far."
                )
                logger.write_gen_log(
                    f'[EMPTY FINISH RECOVERY {BinCallbacks.empty_finish_attempt}/'
                    f'{EMPTY_FINISH_MAX_RETRIES}] {recover_msg}'
                )
                print(colored(text=f"[EMPTY FINISH] Empty forced turn; re-prompting for script ({BinCallbacks.empty_finish_attempt}/{EMPTY_FINISH_MAX_RETRIES}).", color='red'))
                current_content = types.Content(
                    role='user',
                    parts=[types.Part(text=recover_msg)],
                )
                continue  # tools stay stripped (BinCallbacks.forcing still True)

            if nudge_content is None:
                break
            current_content = nudge_content

    try:
        cumulative_cost = 0.0
        async for event in _stream_with_nudges(content):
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
                    # e.g. the model returned an empty/error response with no
                    # content and no escalation; don't crash on an unbound var.
                    final_response_text = f"No final response content. error_message={event.error_message!r}"
                print(colored(text=f"############# Final Response #############\n\n{final_response_text}", color='green'))
            elif event.content and event.content.parts:
                for part in event.content.parts:
                    if part.text:
                        print(part.text)
    finally:
        # Always close the per-run MCP stdio subprocess, even if the runner
        # loop raised, so concurrent jobs don't leak subprocesses. The toolset
        # is `setting.mcp` (FullSetting); guard for settings without one.
        print("Closing MCP server connection...")
        if hasattr(setting, 'mcp') and setting.mcp is not None:
            await setting.mcp.close()
        print("Cleanup complete.")

def _activities_processed(package_name, setting_cls: type[AgentSetting]) -> set[str]:
    """Activities already attempted for this package (parsed from prior general
    logs), so reruns skip them. Shared by the legacy per-app path and the new
    activity-pool task builder."""
    model_slug = env_vars.model_slug()
    ablation = setting_cls.setting_name
    dir = f"{env_vars.project_path}logs/{model_slug}/binary_instrumentations/{ablation}/{package_name}"
    activities_processed = set()
    if os.path.isdir(dir):
        for f in os.listdir(dir):
            
            # print(f)
            # if os.path.isdir(f):
            #     print("skipping", f)
            #     continue
            
            activity_name = f.split('_')[1][:-len('.log')]
            if activity_name == 'general':
                with open(f"{dir}/{f}", 'r') as log:
                    for l in log.readlines():
                        if "'Done ', " in l:
                            activity_name = l.strip().split()[-1][1:-2]
                            activities_processed.add(activity_name)
                
    return activities_processed

def _todo_activities(package_name, setting_cls: type[AgentSetting]) -> list[str]:
    """Unreachable activities for a package, minus already-processed, filtered to
    those that have extracted dependencies (so the agent has something to work
    with). Mirrors analyze_app + analyze_app_activities filtering."""
    unreachable = set(env_vars.apks[package_name]['ape']['unreachable']).union(
        set(env_vars.apks[package_name]['fastbot']['unreachable']))
    todo = unreachable.difference(_activities_processed(package_name, setting_cls))

    dependencies = utils_bin.load_dep(package_name)
    return [
        a for a in todo
        if a in dependencies and 'dependencies' in dependencies[a]
    ]

def analyze_app(package_name, setting_cls: type[AgentSetting]):
    analyze_app_activities(
        package_name,
        set(_todo_activities(package_name, setting_cls)),
        setting_cls
    )

def analyze_app_activities(package_name: str, activities_to_analyze: set[str], setting_cls: type[AgentSetting]):

    dependencies = utils_bin.load_dep(package_name)
    activities_to_analyze = [
        a for a in activities_to_analyze \
        if a in dependencies and 'dependencies' in dependencies[a]
    ]

    model_slug = env_vars.model_slug()
    Callbacks.logger = Logger(package_name, 'binary_instrumentations', model_slug, setting_cls.setting_name)

    if len(activities_to_analyze) > 0:

        Callbacks.logger.write_gen_log(["Analyzing App:", package_name])

        for j, activity_name in enumerate(activities_to_analyze):

            Callbacks.logger.set_activity(activity_name)
            Callbacks.logger.write_gen_log(["Analyzing Activity", j+1, len(activities_to_analyze), activity_name])

            try:
                asyncio.run(async_main(Callbacks.logger, setting_cls))
            except Exception as e:
                Callbacks.logger.write_gen_log(e)
                continue
            Callbacks.logger.write_gen_log(["Done ", j+1, len(activities_to_analyze), activity_name])


def analyze_single_activity(package_name: str, activity_name: str,
                            setting_cls: type[AgentSetting] = FullSetting):
    """Generate an instrumentation script for exactly ONE activity, in isolation.

    For testing/debugging a specific activity (e.g. one that hit the force-finish
    empty-output path). Unlike analyze_app_activities, this does NOT skip
    already-processed activities, so it can be re-run on the same target. It still
    requires the activity to have extracted dependencies (the agent needs them as
    input). Writes its own `<ts>_general.log` like the pooled path does."""
    dependencies = utils_bin.load_dep(package_name)
    if activity_name not in dependencies or 'dependencies' not in dependencies[activity_name]:
        print(colored(
            text=f"[SINGLE] {activity_name} has no extracted dependencies; nothing to analyze.",
            color='red'))
        return

    logger = Logger(package_name, 'binary_instrumentations',
                    env_vars.model_slug(), setting_cls.setting_name)
    Callbacks.logger = logger
    logger.set_activity(activity_name)
    logger.write_gen_log(["Analyzing App:", package_name])
    logger.write_gen_log(["Analyzing Activity", activity_name])
    print(colored(text=f"[SINGLE] Analyzing {package_name} / {activity_name}", color='blue'))
    try:
        asyncio.run(async_main(logger, setting_cls))
    except Exception as e:
        logger.write_gen_log(e)
        return
    logger.write_gen_log(["Done ", activity_name])


# ---------------------------------------------------------------------------
# Activity-level parallelization
#
# Instead of one process per app (each pinned to a host AVD), we pool every
# target activity across many apps into one queue and process them with a
# ProcessPoolExecutor. The LLM agent loop runs on the host; each individual
# script validation spins up its OWN fresh Docker container (named
# covagent-<package>-<activity>), boots an emulator inside it, attempts the
# launch, and kills the container — so every launch attempt is perfectly
# isolated (see utils_val.ValHelpers._validate_script_docker and
# docker_emulator.DockerEmulator). Workers therefore own no long-lived
# container; they exist purely for host-side LLM-loop parallelism.
# ---------------------------------------------------------------------------


def build_task_list(packages: list[str], setting_cls: type[AgentSetting]):
    """Flat list of (package_name, activity_name) work items across all apps.
    setting_cls is fixed per run and passed separately to run_task."""
    tasks = []
    for package_name in packages:
        for activity_name in _todo_activities(package_name, setting_cls):
            tasks.append((package_name, activity_name))
    return tasks


def worker_init():
    """ProcessPool initializer: set up per-worker host state.

    Workers no longer own a container — each script validation creates and tears
    down its own fresh container (see utils_val._validate_script_docker), so the
    initializer only needs to seed the OpenRouter API key into this process's
    environment."""
    os.environ["OPENROUTER_API_KEY"] = OPENROUTER_API_KEY[0]
    print(colored(text=f"[worker {os.getpid()}] ready", color='blue'))


def run_task(task, setting_cls: type[AgentSetting]):
    """Process one (package, activity) item. Top-level + picklable so it can be
    submitted to the pool.

    Each activity gets its OWN Logger -> its own `<ts>_general.log`. The
    in-container validator appends its emulator/frida status to that same
    general log (current_ts is propagated through the scratch JSON), so all
    messages for one activity live in one file."""
    package_name, activity_name = task

    model_slug = env_vars.model_slug()
    logger = Logger(package_name, 'binary_instrumentations', model_slug, setting_cls.setting_name)
    Callbacks.logger = logger

    logger.set_activity(activity_name)
    logger.write_gen_log(["Analyzing App:", package_name])
    logger.write_gen_log(["Analyzing Activity", activity_name])
    try:
        asyncio.run(async_main(logger, setting_cls))
    except Exception as e:
        logger.write_gen_log(e)
        return (package_name, activity_name, False)
    logger.write_gen_log(["Done ", activity_name])
    return (package_name, activity_name, True)


def _kill_covagent_containers():
    """Force-remove every running container whose name starts with `covagent-`.

    Each script validation spins up its own fresh container
    `covagent-<package>-<activity>` (see docker_emulator.container_name). When
    the parent process is interrupted (Ctrl+C / Ctrl+Z / SIGTERM), those
    containers — and the Android emulators running inside them — keep running
    unless we tear them down explicitly. Best-effort: never raises.
    """
    try:
        out = subprocess.run(
            ['docker', 'ps', '--filter', 'name=^covagent-', '-q', '--no-trunc'],
            capture_output=True, text=True, timeout=15,
        )
        ids = [line.strip() for line in out.stdout.splitlines() if line.strip()]
        if not ids:
            return 0
        subprocess.run(['docker', 'rm', '-f', *ids],
                       capture_output=True, text=True, timeout=60)
        return len(ids)
    except Exception as e:
        print(colored(text=f"[cleanup] docker container kill failed: {e}",
                      color='red'))
        return 0


def _terminate_pool_workers(ex):
    """Forcefully terminate every ProcessPoolExecutor worker process.

    ProcessPoolExecutor.__exit__ / shutdown(wait=True) block on workers
    finishing their current task; on an interrupt the workers are mid-LLM-loop
    and will run for minutes unless killed. `_processes` maps pid -> Process
    (a multiprocessing.Process). We terminate each, then SIGKILL stragglers.
    """
    killed = 0
    procs = getattr(ex, '_processes', None)
    if not procs:
        return 0
    for pid, proc in list(procs.items()):
        try:
            if hasattr(proc, 'terminate'):
                proc.terminate()
            else:
                os.kill(pid, signal.SIGTERM)
            killed += 1
        except Exception:
            pass
    # Give them a moment, then SIGKILL any survivors.
    import time
    deadline = time.time() + 2
    for pid, proc in list(procs.items()):
        try:
            while time.time() < deadline:
                if not proc.is_alive():
                    break
                time.sleep(0.05)
            if proc.is_alive():
                if hasattr(proc, 'kill'):
                    proc.kill()
                else:
                    os.kill(pid, signal.SIGKILL)
        except Exception:
            pass
    return killed


def _install_interrupt_handlers(ex, signals=(signal.SIGINT, signal.SIGTERM,
                                             signal.SIGTSTP, signal.SIGQUIT)):
    """Install handlers that tear down the pool + containers on interrupt.

    Returns the previous handlers so they can be restored afterward. On any of
    the given signals we: cancel pending futures, terminate workers, kill
    covagent-* containers, then exit with the conventional 130 status. The
    handler is one-shot per signal — after the first interrupt we reinstall the
    default handler so a second Ctrl+C kills the parent immediately.
    """
    previous = {}

    def _handler(signum, frame):
        # Restore defaults so a second interrupt drops the parent on the spot.
        for s in signals:
            try:
                signal.signal(s, signal.SIG_DFL)
            except Exception:
                pass
        name = signal.Signals(signum).name
        print(colored(
            text=f"\n[interrupt {name}] shutting down worker pool and "
                 f"covagent-* containers...",
            color='red'))
        try:
            try:
                ex.shutdown(wait=False, cancel_futures=True)
            except Exception:
                pass
            wk = _terminate_pool_workers(ex)
            ck = _kill_covagent_containers()
            print(colored(
                text=f"[interrupt] killed {wk} worker process(es), "
                     f"{ck} container(s).",
                color='red'))
        finally:
            sys.exit(130)

    for s in signals:
        try:
            previous[s] = signal.signal(s, _handler)
        except (ValueError, OSError):
            # signal.signal can only be installed in the main thread; if this
            # ever runs elsewhere, silently skip.
            pass
    return previous


def run_tasks(tasks: list, setting_cls: type[AgentSetting], max_workers: int):
    """Process a flat list of (package, activity) tasks with `max_workers`
    worker processes.

    Workers own no container: each script validation creates its own fresh
    container named covagent-<package>-<activity> and kills it afterward (see
    utils_val._validate_script_docker), so there is no parent-side container
    pre-allocation or teardown to manage here. On interrupt (Ctrl+C / Ctrl+Z /
    SIGTERM / SIGQUIT) the installed signal handlers cancel pending futures,
    terminate worker processes, and force-remove any covagent-* containers
    before exiting."""
    import threading
    from concurrent.futures import ProcessPoolExecutor, as_completed

    if not tasks:
        print(colored(text="No tasks to run.", color='yellow'))
        return

    n = min(max_workers, len(tasks))

    # Track in-flight (submitted but not yet done) futures. future.running()
    # is unreliable for ProcessPoolExecutor — the executor marks futures
    # RUNNING when dispatched to its inter-process call queue, not when a
    # worker actually starts executing, so running() can exceed max_workers.
    # We track active futures ourselves and derive counts from max_workers.
    future_meta: dict = {}  # future -> (package, activity, gen_log_path)
    active: set = set()     # futures not yet done
    meta_lock = threading.Lock()
    stop_monitor = threading.Event()

    def _on_done(f):
        with meta_lock:
            active.discard(f)

    def _monitor():
        while not stop_monitor.wait(timeout=5):
            with meta_lock:
                n_active = len(active)
                snapshot = {f: future_meta[f] for f in active}
            n_running = min(n_active, n)
            n_pending = n_active - n_running
            lines = [
                colored(f"[STATUS] tasks left: {n_pending} | running: {n_running}", color='cyan'),
            ]
            for f, (pkg, act, log_path) in snapshot.items():
                # lines.append(colored(f"  -> {pkg} :: {act}  |  {log_path}", color='cyan'))
                lines.append(colored(f"  -> {pkg} :: {act}", color='cyan'))
            print('\n'.join(lines), flush=True)

    monitor_thread = threading.Thread(target=_monitor, daemon=True)

    with ProcessPoolExecutor(max_workers=n, initializer=worker_init) as ex:
        # Install interrupt handlers now that `ex` exists, so Ctrl+C / Ctrl+Z /
        # SIGTERM / SIGQUIT tear down the pool and any covagent-* containers.
        prev_handlers = _install_interrupt_handlers(ex)
        model_slug = env_vars.model_slug()
        ablation = setting_cls.setting_name
        futures = []
        for t in tasks:
            pkg, act = t
            log_dir = (f"{env_vars.project_path}logs/{model_slug}/"
                       f"binary_instrumentations/{ablation}/{pkg}")
            log_path_hint = f"{log_dir}/*_general.log"
            fut = ex.submit(run_task, t, setting_cls)
            with meta_lock:
                future_meta[fut] = (pkg, act, log_path_hint)
                active.add(fut)
            fut.add_done_callback(_on_done)
            futures.append(fut)

        monitor_thread.start()
        try:
            for fut in as_completed(futures):
                pkg, act, ok = fut.result()
                print(colored(text=f"[{'OK' if ok else 'FAIL'}] {pkg} :: {act}",
                              color='green' if ok else 'red'))
        finally:
            stop_monitor.set()
            monitor_thread.join()
            # Restore the original signal handlers now that the pool is done.
            for s, h in (prev_handlers or {}).items():
                try:
                    signal.signal(s, h)
                except (ValueError, OSError):
                    pass


def run_pool(packages: list[str], setting_cls: type[AgentSetting], max_workers: int):
    """Pool all target activities across `packages` and process them."""
    tasks = build_task_list(packages, setting_cls)
    print(colored(text=f"Pooled {len(tasks)} activities across {len(packages)} app(s) "
                       f"over {max_workers} worker(s).", color='green'))
    run_tasks(tasks, setting_cls, max_workers)


def run_activities(tasks: list[tuple[str, str]], setting_cls: type[AgentSetting],
                   max_workers: int):
    """Process a manually-specified list of (package, activity) pairs in parallel.

    Like run_pool but takes the exact work list verbatim — it does NOT consult
    _todo_activities, so it bypasses the unreachable filter and the
    already-processed skip and will re-run activities you name even if a prior log
    marked them Done. Activities without extracted dependencies are dropped (the
    agent needs them as input) and reported. Reuses the same ProcessPool path
    (run_tasks) as run_pool, so each activity still validates in its own isolated
    fresh container."""
    valid, skipped = [], []
    for pkg, act in tasks:
        deps = utils_bin.load_dep(pkg)
        if act in deps and 'dependencies' in deps[act]:
            valid.append((pkg, act))
        else:
            skipped.append((pkg, act))

    for pkg, act in skipped:
        print(colored(text=f"[SKIP] {pkg} :: {act} has no extracted dependencies.",
                      color='yellow'))
    print(colored(text=f"Running {len(valid)} manually-specified activit(ies) "
                       f"over {max_workers} worker(s).", color='green'))
    run_tasks(valid, setting_cls, max_workers)


if __name__ == '__main__':

    # Export whichever provider keys are configured in config/claude_api_key.py;
    # LiteLLM picks the one matching env_vars.MODEL (openrouter/, gemini/, anthropic/).
    os.environ["OPENROUTER_API_KEY"] = OPENROUTER_API_KEY[0]
    os.environ["GEMINI_API_KEY"] = GEMINI_API_KEY[0]
    os.environ["ANTHROPIC_API_KEY"] = ANTHROPIC_API_KEY[0]

    # --- Manual activity-list test mode --------------------------------------
    # Set TEST_ACTIVITIES to a list of (package, activity) pairs to generate
    # instrumentation scripts for just those activities, in parallel, bypassing
    # the unreachable filter and the already-processed skip (so named activities
    # are re-run even if a prior log marked them Done). Leave it None / empty for
    # the normal batch run below.
    # TEST_ACTIVITIES = [
    #     ('com.loblaw.pchealth', 'com.validic.mobile.ocr.ValidicOCRActivity'),
    #     ('com.loblaw.pchealth', 'com.salesforce.marketingcloud.messages.iam.IamBannerActivity'),
    #     ('com.loblaw.pchealth', 'com.salesforce.android.chat.ui.internal.prechat.PreChatActivity'),
    # ]
    # TEST_MAX_WORKERS = len(TEST_ACTIVITIES)

    # if TEST_ACTIVITIES:
    #     run_activities(TEST_ACTIVITIES, FullSetting, TEST_MAX_WORKERS)
    #     import sys
    #     sys.exit(0)
    # -------------------------------------------------------------------------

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

    
    MAX_WORKERS = 20

    # Full CovAgent: agentically-inferred activation conditions + tool access.
    run_pool(packages, FullSetting, MAX_WORKERS)

    # Ablation: naive activation conditions (only the target activity's onCreate
    # body, no static-analysis agent output, no MCP tools). Replace the line above with:
    # BinCallbacks.tool_ablation = True  # keep tools stripped across loop iterations
    # run_pool(packages, NaiveActConds, MAX_WORKERS)

    # Ablation: no feedback/refinement. Post-process the full-setting logs with
    # ablate_refinement.py (see its docstring).
