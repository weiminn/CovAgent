import time

from google.adk.agents.callback_context import CallbackContext
from google.adk.models import LlmResponse, LlmRequest
from google.adk.tools import ToolContext
from google.adk.tools import BaseTool
from google.genai import types
from typing import Dict, Any
from callbacks import *
import env_vars

class BinCallbacks(Callbacks):

    # Per-iteration step budget state; reset by b_a_cb1 at the start of each
    # binary_instrumentation_agent invocation (i.e. each loop iteration).
    step_count: int = 0
    force_injected: bool = False
    loop_count: int = 0

    # One-shot flag set by agent_bin._stream_with_nudges when an in-loop error
    # recovery (step error, API error, hallucinated tool, etc.) is about to
    # restart the stream. b_a_cb1 consumes it so a recovery turn is not mistaken
    # for a brand-new LOOP iteration, while leaving the force_injected flag free
    # for the force-finish logic.
    recovering: bool = False

    # Recovery counters; b_a_cb1 resets these at the start of each genuine loop
    # iteration so every loop gets its own full retry budget.
    step_error_attempt: int = 0
    hallucinated_tool_attempt: int = 0
    empty_finish_attempt: int = 0
    openrouter_attempt: int = 0

    # Force-finish state for the CURRENT loop iteration. These persist across
    # the force-finish cycle (initial injection + empty-finish recoveries) and
    # are reset at the start of the next genuine loop iteration.
    forcing: bool = False
    script_this_force: bool = False

    # Set by agent_bin.async_main so b_a_cb1 can reinstate the agent's tools at
    # the start of every genuine new loop iteration. On force-finish async_main
    # strips `agent.tools` to stop the model exploring once the step budget is
    # spent; these let the next iteration's first turn explore again. A genuine
    # new iteration can begin either via a fresh run_async or by the LoopAgent
    # advancing within an ongoing forced stream, so reinstating here (rather than
    # only in async_main's outer loop) covers both.
    agent = None
    original_tools = None
    
    tool_ablation = False

    @staticmethod
    def b_a_cb1(callback_context: CallbackContext):

        agent_name = callback_context.agent_name
        invocation_id = callback_context.invocation_id
        current_state = callback_context.state.to_dict()

        callback_context.state['loop'] = False

        # Reset the step budget and all loop-local recovery counters only at the
        # start of a genuine new loop iteration. A recovery turn (recovering=True)
        # or a force-finish nudge turn (force_injected=True) is a continuation
        # of the current iteration, so we leave the counters/state intact.
        if not BinCallbacks.force_injected and not BinCallbacks.recovering:
            BinCallbacks.step_count = 0
            BinCallbacks.loop_count += 1
            BinCallbacks.step_error_attempt = 0
            BinCallbacks.hallucinated_tool_attempt = 0
            BinCallbacks.empty_finish_attempt = 0
            BinCallbacks.openrouter_attempt = 0
            BinCallbacks.forcing = False
            BinCallbacks.script_this_force = False
            BinCallbacks.logger.write_gen_log(f'[LOOP {BinCallbacks.loop_count}] Starting iteration.')
            # Reinstate the toolset for this genuine new iteration. A prior
            # iteration's force-finish may have stripped agent.tools; refinement
            # turns need the tools back to inspect retrieve_tool_call_result.
            if BinCallbacks.agent is not None and BinCallbacks.original_tools is not None:
                if not BinCallbacks.tool_ablation:
                    BinCallbacks.agent.tools = BinCallbacks.original_tools

        # Consume the one-shot recovery flag if it was set for this turn.
        if BinCallbacks.recovering:
            BinCallbacks.recovering = False

        BinCallbacks.logger.write_log(f'[BEFORE AGENT]\n{agent_name}: {invocation_id}')
        BinCallbacks.logger.write_log(f'[BEFORE AGENT STATE]\n{current_state}')
        BinCallbacks.logger.write_log(env_vars.delimiter)

        return None

    @staticmethod
    def b_a_cb2(callback_context: CallbackContext):

        agent_name = callback_context.agent_name
        invocation_id = callback_context.invocation_id
        current_state = callback_context.state.to_dict()

        # The nudge-response turn has just finished.  Clear force_injected so
        # that the next loop iteration's b_a_cb1 can reset step_count cleanly.
        BinCallbacks.force_injected = False

        BinCallbacks.logger.write_log(f'[AFTER AGENT]\n{agent_name}: {invocation_id}')
        BinCallbacks.logger.write_log(f'[AFTER AGENT STATE]\n{current_state}')
        BinCallbacks.logger.write_log(env_vars.delimiter)

        return None

    @staticmethod
    def b_m_cb1(callback_context: CallbackContext, llm_request: LlmRequest):

        BinCallbacks.logger.write_log(f'[Instrumentation LLM ENTRY]\n')

        # Post-force exploration is now prevented by stripping the agent's tools
        # on force-finish (see agent_bin._stream_with_nudges), so the model can
        # no longer make tool calls once the budget is spent. We therefore no
        # longer blank post-force LLM turns here — doing so would silently defeat
        # the empty-finish recovery, which re-prompts the agent for the script on
        # additional forced text turns.

        agent_name = callback_context.agent_name
        if llm_request.contents and llm_request.contents[-1].role == 'user':
            if llm_request.contents[-1].parts:
                if llm_request.contents[-1].parts[0].text:
                    last_user_message = llm_request.contents[-1].parts[0].text
                    BinCallbacks.logger.write_log(f'[LLM PROMPT]\n{last_user_message}')
                    BinCallbacks.logger.write_log(env_vars.delimiter)

        return None

    @staticmethod
    def b_m_cb2(callback_context: CallbackContext, llm_response: LlmResponse):

        agent_name = callback_context.agent_name
        if llm_response.content and llm_response.content.parts:
            # Assuming simple text response for this example
            if llm_response.content.parts[0].text:
                original_text = llm_response.content.parts[0].text
                BinCallbacks.logger.write_log(
                    f"[LLM RESPONSE] Text:\n{original_text}\n"
                )
            elif llm_response.content.parts[0].function_call:
                BinCallbacks.logger.write_log(
                    f"[LLM RESPONSE] Function call:\n'{str(llm_response.content.parts[0].function_call)}'\n"
                )
            BinCallbacks.logger.write_log(env_vars.delimiter)

        # can also censor sensitive information or do reformatting or saving to session state

        return None

    @staticmethod
    def b_t_cb1(tool: BaseTool, args: Dict[str, Any], tool_context: ToolContext):
        BinCallbacks.logger.write_log(f"[MCP TOOL CALL]\nname: {tool.name}\nargs: {args}\n")
        BinCallbacks.logger.write_log(env_vars.delimiter)
        return None

    @staticmethod
    def b_t_cb2(
            tool: BaseTool,
            args: Dict[str, Any],
            tool_context: ToolContext,
            tool_response: Dict):

        BinCallbacks.logger.write_log(f"[MCP TOOL RESPONSE]\n{tool_response.content[0].text}\n")
        BinCallbacks.logger.write_log(env_vars.delimiter)

        return None

    # @staticmethod
    # def exit_loop(tool_context: ToolContext):
    #     """Call this function ONLY when the critique indicates no further changes are needed, signaling the iterative process should end."""
    #     print(f"  [Tool Call] exit_loop triggered by {tool_context.agent_name}")
    #     tool_context.actions.escalate = True
    #     # Return empty dict as tools should typically return JSON-serializable output
    #     return {}