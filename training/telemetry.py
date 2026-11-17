"""Exact turn and source-size counters; model usage is never estimated from characters."""

from expander.code_metrics import code_statistics


def rollout_statistics(steps):
    actions = [step.get("action") or {} for step in steps]
    program_actions = [action for action in actions if action.get("kind") == "program"]
    programs = [action["code"] for action in program_actions if isinstance(action.get("code"), str)]
    sizes = [code_statistics(source) for source in programs]
    return {
        "action_turns": len(actions),
        "program_turns": len(program_actions),
        "program_turns_without_valid_source": len(program_actions) - len(programs),
        "direct_tool_turns": sum(a.get("kind") == "tool" for a in actions),
        "message_turns": sum(a.get("kind") == "message" for a in actions),
        "finish_turns": sum(a.get("kind") == "finish" for a in actions),
        "program_physical_lines": sum(s["physical_lines"] for s in sizes),
        "program_code_lines": sum(s["nonblank_noncomment_lines"] for s in sizes),
        "program_utf8_bytes": sum(s["utf8_bytes"] for s in sizes),
        "program_python_tokens": sum(s["python_lexical_tokens"] for s in sizes)
        if all(s["python_lexical_tokens"] is not None for s in sizes)
        else None,
        "program_model_tokens": None if programs else 0,
    }
