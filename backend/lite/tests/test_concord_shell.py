"""The CONCORD metrics replay a run whose initiator was driven from a shell (Claude Code, Codex, Muse)."""

import json

from concord_mce_metrics.session import forged_from_command, initiator_calls, parse

INIT = (
    "python3 /h/.claude/skills/concord-initiator/scripts/concord_initiator.py init --agents a,b "
    '--satisfaction-threshold 0.7 --eps 0.05 -B 2 \\\n --schema "A dinner plan" --context "c" '
    '--x-reject "bad" --x-ideal "good"'
)
RECORD = "C=/h/.claude/skills/concord-initiator/scripts/concord_initiator.py; S=s.json\n" + "\n".join(
    f"python3 ext.py {f} | python3 $C --state $S record-reply {who} > /dev/null" for who, f in [("a", "x"), ("b", "y")]
)
AGENTS = [{"spanId": "pa", "agentName": "a (claude-code)"}, {"spanId": "pb", "agentName": "b (muse-code)"}]


def anchor(low, high):
    return f"<concord-anchor-reply><raw_reject>{low}</raw_reject><raw_ideal>{high}</raw_ideal></concord-anchor-reply>"


def span(tool, arguments, output, start, parent="pa"):
    return {
        "toolName": f"{tool} [harness:tool]",
        "toolArguments": json.dumps(arguments),
        "toolOutput": output,
        "startTime": str(start),
        "endTime": str(start + 0.5),
        "parentSpanId": parent,
    }


def test_the_replies_are_those_each_agent_forged_or_returned_to_the_orchestrator():
    spans = [
        span("Bash", {"command": INIT}, "State: concord-state-ab12.json\n\nPhase: Anchor\n", 1),
        # a's own forge, shown in full; b's reply as `agentbridge delegate` printed it
        span(
            "Bash",
            {"command": "python3 /h/concord_receiver.py forge anchor --raw-reject 5 --raw-ideal 95"},
            anchor(5, 95),
            2,
        ),
        span(
            "Bash",
            {"command": "agentbridge delegate --to b msg"},
            "Delegated task\nResponse from 'b' (30ms):\n" + anchor(8, 90),
            3,
        ),
        span("Bash", {"command": RECORD}, "Phase: Seed\n", 4),
    ]
    calls = initiator_calls(spans, AGENTS)
    assert [c.command for c in calls] == ["init", "handle", "handle"]
    assert calls[0].exit == 0 and "--agents" in calls[0].args and calls[0].args[calls[0].args.index("-B") + 1] == "2"
    session = parse(calls)
    assert session.agents == ["a", "b"] and session.anchors == {"a": (5.0, 95.0), "b": (8.0, 90.0)}
    assert session.phase == "Seed"


def test_a_reply_the_agent_sent_to_a_file_is_rebuilt_from_the_forge_command():
    command = "python3 /h/concord_receiver.py forge anchor --raw-reject 5 --raw-ideal 95 > r.txt; head -c 20 r.txt"
    assert forged_from_command(command) == [anchor("5.0", "95.0")]
    (candidate,) = forged_from_command('forge seed --candidate "Soup & bread" --rationale "cheap" > f')
    assert "<candidate>Soup &amp; bread</candidate>" in candidate and "<rationale>cheap</rationale>" in candidate
    (score,) = forged_from_command("forge score --candidate-id c1 --raw 80 --reasoning ok --candidate-id c2 --raw 40")
    assert 'candidate_id="c1"' in score and "<raw>80.0</raw>" in score and "<raw>40.0</raw>" in score
    # a reply read from a file, or a command that only mentions forge, is not a reply
    assert forged_from_command("forge seed --candidate @c.txt") == []
    assert forged_from_command('rg "forge score" SKILL.md') == []

    spans = [
        span("Bash", {"command": INIT}, "State: concord-state-ab12.json\n", 1),
        span("Bash", {"command": command}, "<concord-anchor-rep", 2),  # only the head was shown
        span("Bash", {"command": "python3 ext.py x | python3 $C record-reply a\n# concord_initiator.py"}, "", 3),
    ]
    assert parse(initiator_calls(spans, AGENTS)).anchors == {"a": (5.0, 95.0)}


def test_a_command_records_before_it_asks_the_next_agents():
    # one command records a's reply, then delegates and receives a newer reply of a: that one is for the next call
    first, newer = anchor(5, 95), anchor(1, 2)
    spans = [
        span("Bash", {"command": INIT}, "State: concord-state-ab12.json\n", 1),
        span(
            "Bash", {"command": "python3 /h/concord_receiver.py forge anchor --raw-reject 5 --raw-ideal 95"}, first, 2
        ),
        span(
            "Bash",
            {"command": RECORD + "\nagentbridge delegate --to a m"},
            "Response from 'a' (1ms):\n" + newer,
            3,
        ),
    ]
    session = parse(initiator_calls(spans, AGENTS))
    assert session.anchors["a"] == (5.0, 95.0)


def test_the_script_says_it_is_complete_as_phase_complete():
    spans = [
        span("Bash", {"command": INIT}, "State: concord-state-ab12.json\n", 1),
        span(
            "Bash", {"command": "concord_initiator.py --state s record-reply a"}, "Phase: Complete — BEST_EFFORT\n", 5
        ),
    ]
    session = parse(initiator_calls(spans, AGENTS))
    assert session.reached_end and session.outcome == "BEST_EFFORT"


def seed(who, text):
    return span(
        "Bash",
        {"command": f'python3 /h/concord_receiver.py forge seed --candidate "{text}" --rationale r'},
        "",
        0,
        parent=who,
    )


def score(who, ratings):
    flags = " ".join(f"--candidate-id {cid} --raw {raw}" for cid, raw in ratings)
    return span(
        "Bash", {"command": f"python3 /h/concord_receiver.py forge score {flags} --reasoning ok"}, "", 0, parent=who
    )


def at(item, start):
    item["startTime"], item["endTime"] = str(start), str(start + 0.5)
    return item


def test_a_wrapper_that_drove_the_initiator_is_replayed_from_the_replies_the_agents_forged():
    # a script (`python3 cc.py state.json`) ran every `handle`: no `record-reply` is in the trace, but the agents' own
    # `forge` calls are
    spans = [
        span("Bash", {"command": INIT}, "State: concord-state-ab12.json\n\nPhase: Anchor\n", 1),
        span(
            "Bash",
            {"command": "cd run; python3 cc.py concord-state-ab12.json init.txt | tail -60"},
            "Phase: Anchor\n",
            2,
        ),
        at(
            span(
                "Bash",
                {"command": "python3 /h/concord_receiver.py forge anchor --raw-reject 5 --raw-ideal 95"},
                anchor(5, 95),
                3,
                parent="pa",
            ),
            3,
        ),
        at(
            span(
                "Bash",
                {"command": "python3 /h/concord_receiver.py forge anchor --raw-reject 8 --raw-ideal 90"},
                anchor(8, 90),
                3,
                parent="pb",
            ),
            3.1,
        ),
        at(seed("pa", "Soup"), 4),
        at(seed("pb", "Bread"), 4.1),
        at(score("pa", [("seed-a", 90), ("seed-b", 70)]), 5),
        at(score("pb", [("seed-a", 60), ("seed-b", 95)]), 5.1),
    ]
    calls = initiator_calls(spans, AGENTS)
    assert [c.command for c in calls] == ["init"] + ["handle"] * 6
    session = parse(calls)
    assert session.anchors == {"a": (5.0, 95.0), "b": (8.0, 90.0)}
    assert session.pool == ["seed-a", "seed-b"]
    assert session.phase != "Anchor"


def test_a_run_whose_record_replies_are_visible_is_not_rebuilt_from_the_forged_replies():
    spans = [
        span("Bash", {"command": INIT}, "State: concord-state-ab12.json\n", 1),
        at(
            span(
                "Bash",
                {"command": "python3 /h/concord_receiver.py forge anchor --raw-reject 5 --raw-ideal 95"},
                anchor(5, 95),
                2,
                parent="pa",
            ),
            2,
        ),
        at(
            span(
                "Bash",
                {"command": "python3 /h/concord_receiver.py forge anchor --raw-reject 8 --raw-ideal 90"},
                anchor(8, 90),
                2,
                parent="pb",
            ),
            2.1,
        ),
        span("Bash", {"command": "concord_initiator.py --state s record-reply a"}, "Phase: Anchor\n", 5),
    ]
    assert [c.command for c in initiator_calls(spans, AGENTS)] == ["init", "handle"]
