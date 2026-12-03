"""Ask twice. In its phases the move question is put to Claude a second time, unchanged and at the same effort. If the
two answers name the same move, nothing else happens. If they differ, the move proof's search (proof.threats: captures,
checks and mate, material only) looks at both moves: when it proves a threat against exactly one, the other is taken;
otherwise one more call shows Claude the question and both of its answers and it chooses between the two moves. Code
supplies no chess advice and names no move of its own; no engine is used."""
import re, time
import match, proof

ENABLED = False
PHASES = ("opening", "middlegame")   # the phases the second question is asked in

CHOOSE = """{prompt}

-----
The same question was put to you twice and you gave two answers with different moves. Both answers are below, exactly as you wrote them. No engine has looked at either.

ANSWER 1:
{a}

ANSWER 2:
{b}

Compare the two moves with concrete lines from this position and choose between {m1} and {m2}. Reply with one short reason and then <move>{m1}</move> or <move>{m2}</move>."""

def live(phase):   # is the second question asked for a move in this phase?
    return ENABLED and phase in PHASES

def flagged(board, san):   # the points the worst proven threat against this move wins; 0 = none proven
    found, _ = proof.threats(board, board.parse_san(san))
    return proof.worst(found) if found else 0

def settle(board, prompt, first, m1, legal, effort, read):
    """first: Claude's answer with the legal move m1. read(answer, legal) -> the answer's legal move or None.
    Returns {first, second, how, final, reply (the answer the final move comes from), calls, flags, seconds, spent}.
    how: 'agree', 'D1' (the search proved a threat against exactly one move), 'chooser', or 'second unreadable'."""
    start = time.time()
    spent = dict(seconds=0.0, tokens_in=0, tokens_out=0, cost=0.0)
    def ask(text):
        answer = match.ask_claude(text, effort=effort)
        for k in spent:
            spent[k] += match.last_call.get(k, 0)
        return answer
    match.log("\n--- the same question, second answer ---")
    second = ask(prompt)
    match.log(second)
    m2 = read(second, legal)
    out = dict(first=m1, second=m2, how="agree", final=m1, reply=first, calls=1, flags=None)
    if m2 is None:
        out["how"] = "second unreadable"
    elif m2 != m1:
        f1, f2 = flagged(board, m1), flagged(board, m2)
        out["flags"] = [f1, f2]
        if bool(f1) != bool(f2):
            out.update(how="D1", final=m2 if f1 else m1)
        else:
            answer = ask(CHOOSE.format(prompt=prompt, a=first, b=second, m1=m1, m2=m2))
            match.log_file(answer)
            moves = [m.strip(".") for m in re.findall(r"<move>\s*([^<\s]+)\s*</move>", answer or "")]
            out.update(how="chooser", final=moves[-1] if moves and moves[-1] in (m1, m2) else m1, calls=2)
        if out["final"] == m2:
            out["reply"] = second
    out.update(seconds=round(time.time() - start, 2), spent=spent)
    match.log(f"[twice] {m1} / {m2}: {out['how']}" + ("" if out["how"] in ("agree", "second unreadable") else f" -> {out['final']}"))
    return out

def fields(s):   # what a move row records
    return dict(twice_first=s["first"], twice_second=s["second"], twice_how=s["how"], twice_final=s["final"], twice_calls=s["calls"],
                twice_flags=s["flags"], twice_seconds=s["seconds"])
