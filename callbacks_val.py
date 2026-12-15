from google.adk.agents.callback_context import CallbackContext
from google.adk.models import LlmResponse, LlmRequest
from google.adk.tools import ToolContext
from google.adk.tools import BaseTool
from google.genai import types
from typing import Dict, Any
from utils_val import *
import env_vars

class ValCallbacks(Callbacks):

    @staticmethod
    def v_a_cb1(callback_context: CallbackContext):

        agent_name = callback_context.agent_name
        invocation_id = callback_context.invocation_id
        current_state = callback_context.state.to_dict()

        callback_context.state['phase'] = 'Refine'

        ValCallbacks.logger.write_log(f'[BEFORE AGENT]\n{agent_name}: {invocation_id}')
        ValCallbacks.logger.write_log(f'[BEFORE AGENT STATE]\n{current_state}')
        ValCallbacks.logger.write_log(env_vars.delimiter)
        return None

    @staticmethod
    def v_a_cb2(callback_context: CallbackContext):

        agent_name = callback_context.agent_name
        invocation_id = callback_context.invocation_id
        current_state = callback_context.state.to_dict()

        ValCallbacks.logger.write_log(f'[AFTER AGENT]\n{agent_name}: {invocation_id}')
        ValCallbacks.logger.write_log(f'[AFTER AGENT STATE]\n{current_state}')
        ValCallbacks.logger.write_log(env_vars.delimiter)
        return None

    @staticmethod
    def v_m_cb1(callback_context: CallbackContext, llm_request: LlmRequest):

        # The binary instrumentation agent populates `current_code` via its
        # `output_key`, but ADK only writes that key when the agent's final
        # turn produced text content. If the agent exhausted its step budget on
        # tool calls (or otherwise ended a turn without emitting a script), the
        # key is absent and reading it directly raised `KeyError: 'current_code'`,
        # which propagated out of the whole run and aborted the activity. Treat a
        # missing/empty script as a parse failure instead: feed the agent
        # feedback and keep the refinement loop alive for another iteration.
        current_code = callback_context.state.to_dict().get('current_code')
        if not current_code:
            feedback = (
                'No Frida script was produced in the previous turn. Output the '
                'complete Frida instrumentation script wrapped in a '
                '```javascript ... ``` block.'
            )
            callback_context.state['message'] = feedback
            callback_context.state['loop'] = True
            return LlmResponse(
                content=types.Content(
                    role='model',
                    parts=[types.Part(text=feedback)],
                )
            )

        cc_split = current_code.split('\n')

        js_start = None
        js_end = None

        for i, cc in enumerate(cc_split):
            cc = cc.strip()
            # write_gen_log(f'{i}: {cc}')
            if cc == '```javascript':
                js_start = i+1
            if js_start != None and cc == '```':
                js_end = i
                break

        if js_start == None or js_end == None:

            feedback = 'Cannot parse the Frida script provided inside the output from the Binary Instrumentation agent. Please wrap the final Frida script properly using the format ```javascript <instrumentation script> ```.'
            callback_context.state['message'] = feedback
            callback_context.state['loop'] = True

            return LlmResponse(
                content=types.Content(
                    role='model',
                    parts=[types.Part(text=feedback)],
                )
            )

        # trim Java.perform(function(){ ... });
        #
        # The model often emits leading comment/blank lines inside the
        # ```javascript fence before `Java.perform(function() {`, and trailing
        # lines after the closing `});`. The old code assumed the wrapper was on
        # the exact first/last line of the fenced block, so any such padding
        # failed the format check and the whole refinement round was consumed by
        # a parse rejection without ever running a real validation on the
        # emulator. That capped real validations at one fewer than
        # max_iterations (4 instead of 5). Locate the wrapper lines within the
        # block instead so a well-formed-but-padded script still validates.
        perform_idx = None
        for i in range(js_start, js_end):
            if cc_split[i].strip().startswith('Java.perform(function() {'):
                perform_idx = i
                break

        close_idx = None
        if perform_idx is not None:
            for i in range(js_end - 1, perform_idx, -1):
                if cc_split[i].strip().startswith('});'):
                    close_idx = i
                    break

        if perform_idx is None or close_idx is None:
            ValCallbacks.logger.write_gen_log(f'ERROR: Script body start: {cc_split[js_start]}')
            ValCallbacks.logger.write_gen_log(f'ERROR: Script body end: {cc_split[js_end-1]}')

            feedback = 'Cannot parse the Frida script provided inside the output from the Binary Instrumentation agent. Please format the final Frida script with `Java.perform(function() {` in the first line and `});` in the final line of the generated script.'
            callback_context.state['message'] = feedback
            callback_context.state['loop'] = True

            return LlmResponse(
                content=types.Content(
                    role='model',
                    parts=[types.Part(text=feedback)],
                )
            )

        script = '\n'.join(cc_split[perform_idx+1: close_idx])

        callback_context.state['current_code'] = script

        ValCallbacks.logger.write_log(f'[Validation LLM ENTRY] Extracted Frida Instrumentation Script:')
        ValCallbacks.logger.write_log(script)
        ValCallbacks.logger.write_log(env_vars.delimiter)

        success, message = ValHelpers.validate_script(script, callback_context)

        feedback = None
        if not success:

            callback_context.state['message'] = f'{env_vars.delimiter_short}\n\n'.join(message)
            if len(message) > 0:
                callback_context.state['loop'] = True
                ValCallbacks.logger.write_log(f'[Script Validation Error(s)]')
                for m in message:
                    ValCallbacks.logger.write_log(m)
                ValCallbacks.logger.write_log(env_vars.delimiter)

            feedback = 'Errors found when running Frida script. Check state["message"] for the error message.' if callback_context.state.to_dict()['loop'] else ''
        else:
            # Validation succeeded: explicitly stop the refinement loop. The
            # CheckStatusAndEscalate sub-agent escalates (ends the LoopAgent)
            # only when `loop` is False. Relying on the False set by the binary
            # agent's before-agent callback is fragile — any leftover True from
            # an earlier failing iteration would keep the loop running even after
            # a successful launch. Set it here so success is always terminal.
            callback_context.state['loop'] = False
            feedback = "Script Validated Successfully!"
            ValCallbacks.logger.write_log(f'[Script Validated Successfully!]')
            for m in message:
                ValCallbacks.logger.write_log(m)
            ValCallbacks.logger.write_log(env_vars.delimiter)

        # current_state = callback_context.state.to_dict() # debug inspect
        return LlmResponse(
            content=types.Content(
                role='model',
                parts=[types.Part(text=feedback)],
            )
        )

    @staticmethod
    def v_m_cb2(callback_context: CallbackContext, llm_response: LlmResponse):
        # skipped as before_model_callback is already hooked
        pass

    @staticmethod
    def v_t_cb1(tool: BaseTool, args: Dict[str, Any], tool_context: ToolContext):
        # no tools needed
        pass

    @staticmethod
    def v_t_cb2(
            tool: BaseTool,
            args: Dict[str, Any],
            tool_context: ToolContext,
            tool_response: Dict):
        # no tools needed
        pass