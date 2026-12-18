"""The ACCORD convergence metrics see the initiator however the harness ran it."""

import json

from accord_mce_metrics.convergence import contracts_from_spans

SCRIPT = "/home/x/.claude/skills/accord-initiator/scripts/accord_initiator.py"


def span(tool, arguments, start, output=""):
    return {
        "toolName": f"{tool} [harness:tool]",
        "toolArguments": json.dumps(arguments),
        "toolOutput": output,
        "startTime": str(start),
    }


def bash(command, start):
    return span("Bash", {"command": command}, start)


def test_a_skill_installed_without_the_l9_prefix_is_activated_by_the_skill_tool():
    found = contracts_from_spans([span("Skill", {"skill": "accord-initiator"}, 1)])
    assert found.activated and not found.phases


def test_the_original_skill_name_and_tools_still_work():
    spans = [
        span("activate_skill", {"name": "l9-accord-initiator"}, 1),
        span("run_skill_script", {"skill": "l9-accord-initiator", "args": ["init"]}, 2),
    ]
    found = contracts_from_spans(spans)
    assert found.activated and found.phases == {"init"}


def test_other_skills_do_not_activate_it():
    found = contracts_from_spans(
        [span("Skill", {"skill": "accord-receiver"}, 1), span("read_skill", {"name": "triage"}, 2)]
    )
    assert not found.activated


def test_the_phases_come_from_the_scripts_a_shell_ran():
    spans = [
        bash(f"python3 {SCRIPT} init --specialists a,b --key-terms x", 1),
        bash(f"cd w && python3 {SCRIPT} roster --responses roster.json --state s.json", 2),
        bash(f"python3 {SCRIPT} --state /w/state.json frame --responses f.json && echo ok", 3),
        span("exec_command", {"cmd": f"python3 {SCRIPT} --state=s.json glossary --responses g.json"}, 4),
    ]
    found = contracts_from_spans(spans)
    assert found.activated and found.phases == {"init", "roster", "frame", "glossary"}
    assert found.activated_at == 1.0


def test_listing_the_scripts_or_an_option_value_is_not_a_phase():
    found = contracts_from_spans(
        [
            bash("ls /home/x/.claude/skills/accord-initiator/scripts/", 1),
            bash(f"python3 {SCRIPT} --state frame roster", 2),
        ]
    )
    assert found.activated and found.phases == {"roster"}


def test_the_parameters_claude_code_logs_for_a_long_command_are_read_too():
    arguments = {
        "bash_command": "python3",
        "full_command": f"cd w && python3 {SCRIPT} --state s.json verify --responses v.json > v_out.json",
    }
    found = contracts_from_spans([span("Bash", arguments, 1)])
    assert found.activated and found.phases == {"verify"}


CONTRACT = {"status": "INTENT-LOCKED", "flagged_items": [], "glossary": {}, "roster": {}}


def delegated(start):
    """An agent call whose prompt carries the contract, as a script pasted it."""
    return {
        "inputContent": "EXECUTION_REQUEST\n\nLOCKED_INTENT_CONTRACT: " + json.dumps(CONTRACT),
        "startTime": str(start),
    }


def test_a_lock_the_verify_script_produced_is_recovered_from_the_prompts_when_its_output_is_not_in_the_trace():
    # a wrapper ran `verify` and passed the contract on: the kernel's output never shows, the specialists' prompts do
    spans = [
        bash(f"python3 {SCRIPT} init --specialists a,b --key-terms x", 1),
        bash(f"python3 {SCRIPT} verify --state s.json", 5),
    ]
    found = contracts_from_spans(spans, [delegated(7), delegated(9)])
    assert found.canonical == CONTRACT and found.canonical_at == 7.0 and found.relayed == CONTRACT


def test_a_lock_in_a_prompt_with_no_verify_phase_behind_it_is_still_a_fabrication():
    spans = [bash(f"python3 {SCRIPT} init --specialists a,b --key-terms x", 1)]
    found = contracts_from_spans(spans, [delegated(7)])
    assert found.canonical is None and found.relay_attempted


def test_the_kernels_own_output_is_kept_over_a_relayed_copy():
    kernel = {**CONTRACT, "flagged_items": ["from the kernel"]}
    verify = span(
        "Bash",
        {"command": f"python3 {SCRIPT} verify --state s.json"},
        5,
        json.dumps({"ok": True, "data": {"locked_intent_contract": kernel}}),
    )
    found = contracts_from_spans([verify], [delegated(7)])
    assert found.canonical == kernel and found.canonical_at == 5.0
