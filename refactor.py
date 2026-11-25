"""Every 5 games Claude sees its whole class tree with stats and may reshape it: create, merge, split, rename and move
classes, move entries, add fields - each with a written reason. Code applies it, re-validates the contract, re-runs
the retrieval benchmark and keeps the refactor only if recall@budget drops by no more than 5%; otherwise it rolls back."""
import copy, re
import yaml
import benchmark, match, memory, memory_tool, retrieval

EVERY_GAMES = 5
MAX_RECALL_DROP = 0.05       # relative
TIMEOUT = 600
OPS = ("create_class", "rename_class", "move_class", "merge_classes", "split_class", "move_entry", "add_field", "delete_class")

def subclasses(classes, name):
    return [n for n, c in classes.items() if c.get("parent") == name]

def apply(mem, ops):
    """Apply the operations to a copy. Returns (new memory, log lines, problems)."""
    new, lines, problems = copy.deepcopy(mem), [], []
    classes = new["classes"]
    for op in ops or []:
        kind, why = op.get("op"), op.get("reason")
        try:
            if kind not in OPS:
                problems.append(f"unknown op {kind!r}")
                continue
            if not why:
                problems.append(f"{kind}: every change needs a reason")
                continue
            if kind == "create_class":
                if op["name"] in classes:
                    problems.append(f"class {op['name']} already exists"); continue
                classes[op["name"]] = {k: v for k, v in dict(parent=op["parent"], description=op.get("description", ""),
                                                             priority=op.get("priority"), fields=op.get("fields")).items() if v is not None}
            elif kind == "rename_class":
                old, to = op["name"], op["to"]
                if old == "Concept" or to in classes:
                    problems.append(f"cannot rename {old} to {to}"); continue
                classes[to] = classes.pop(old)
                for c in classes.values():
                    if c.get("parent") == old:
                        c["parent"] = to
                for e in memory.entries(new):
                    if e["class"] == old:
                        e["class"] = to
            elif kind == "move_class":
                if op["name"] == "Concept":
                    problems.append("Concept stays the root"); continue
                classes[op["name"]]["parent"] = op["parent"]
            elif kind == "merge_classes":
                src, into = op["name"], op["into"]
                if src == "Concept" or into not in classes:
                    problems.append(f"cannot merge {src} into {into}"); continue
                for e in memory.entries(new):
                    if e["class"] == src:
                        e["class"] = into
                for child in subclasses(classes, src):
                    classes[child]["parent"] = into
                del classes[src]
            elif kind == "split_class":
                child = op["new"]
                if child["name"] in classes:
                    problems.append(f"class {child['name']} already exists"); continue
                classes[child["name"]] = dict(parent=op["name"], description=child.get("description", ""))
                for x in op.get("entries") or []:
                    e = memory.find(new, x)
                    if e is None or e["class"] != op["name"]:
                        problems.append(f"split: {x} is not an entry of {op['name']}"); continue
                    e["class"] = child["name"]
            elif kind == "move_entry":
                e = memory.find(new, op["id"])
                if e is None:
                    problems.append(f"no entry {op['id']}"); continue
                e["class"] = op["to_class"]
            elif kind == "add_field":
                c = classes[op["name"]]
                c["fields"] = list(dict.fromkeys((c.get("fields") or []) + [op["field"]]))
                if "default" in op:
                    c.setdefault("defaults", {})[op["field"]] = op["default"]
            elif kind == "delete_class":
                if subclasses(classes, op["name"]) or any(e["class"] == op["name"] for e in memory.entries(new)):
                    problems.append(f"cannot delete {op['name']}: it still has children or entries"); continue
                del classes[op["name"]]
            lines.append(f"{kind} {', '.join(f'{k}={v}' for k, v in op.items() if k not in ('op', 'reason'))} - because {why}")
        except (KeyError, TypeError) as e:
            problems.append(f"{kind}: malformed ({e})")
    problems += memory.problems(memory.normalize(new))
    return new, lines, problems

def recall(mem, policy):   # overall recall@budget on the benchmark, or None without enough examples
    examples = benchmark.load()
    if len(examples) < benchmark.MIN_EXAMPLES:
        return None
    return benchmark.evaluate(examples, policy, mem)["all"]["recall"]

def prompt(mem):
    return ("Every 5 games you may reshape the class tree of your chess knowledge. Here it is with every entry and its stats:\n\n"
            + "\n".join(memory_tool.tree(mem)) + "\n\nClass definitions:\n"
            + yaml.safe_dump(mem["classes"], sort_keys=False, width=110)
            + "\nYou may create, merge, split, rename and move classes, move entries between classes and add fields. "
              "Every class must keep a parent chain ending at Concept, at most 4 levels deep. Change only what makes the "
              "knowledge easier to find and use; an empty list is a fine answer.\n"
              "Reply with YAML between <refactor> and </refactor>, a list of operations, each with a reason:\n"
              "<refactor>\n"
              "- {op: create_class, name: ..., parent: ..., description: ..., reason: ...}\n"
              "- {op: rename_class, name: ..., to: ..., reason: ...}\n"
              "- {op: move_class, name: ..., parent: ..., reason: ...}\n"
              "- {op: merge_classes, name: ..., into: ..., reason: ...}\n"
              "- {op: split_class, name: ..., new: {name: ..., description: ...}, entries: [ids], reason: ...}\n"
              "- {op: move_entry, id: ..., to_class: ..., reason: ...}\n"
              "- {op: add_field, name: ..., field: ..., default: ..., reason: ...}\n"
              "- {op: delete_class, name: ..., reason: ...}\n"
              "</refactor>")

def parse(reply):
    block = re.search(r"<refactor>(.*?)</refactor>", reply or "", re.S)
    if not block:
        return None, "no <refactor> block"
    try:
        ops = yaml.safe_load(block.group(1)) or []
    except yaml.YAMLError as e:
        return None, f"the YAML does not parse: {e}"
    return (ops, None) if isinstance(ops, list) else (None, "the block must be a YAML list")

def run(game_i, folder=None):
    """The refactor step after game game_i. Returns a dict: kept / rolled_back / no_change, with the log lines."""
    match.claude_log = open(match.games_file(f"refactor_{game_i}.log"), "w", encoding="utf-8")
    try:
        mem, policy = memory.load(folder), retrieval.load_policy(folder)
        memory.snapshot(match.games_file(f"knowledge_before_refactor_{game_i}"), folder)
        reply = match.ask_claude(prompt(mem), timeout=TIMEOUT)
        match.log_file(reply)
        ops, error = parse(reply)
        if ops is None:
            match.log(f"[!] refactor skipped: {error}")
            return dict(status="no_change", reason=error, lines=[])
        if not ops:
            return dict(status="no_change", reason="Claude kept the tree", lines=[])
        new, lines, problems = apply(mem, ops)
        if problems:
            match.log("[!] refactor rolled back, it breaks the contract:\n  - " + "\n  - ".join(problems))
            return dict(status="rolled_back", reason="; ".join(problems), lines=lines)
        before, after = recall(mem, policy), recall(new, policy)
        if before is not None and after is not None and after < before * (1 - MAX_RECALL_DROP):
            match.log(f"[!] refactor rolled back: recall@budget {before} -> {after} (more than {MAX_RECALL_DROP:.0%} lower)")
            return dict(status="rolled_back", reason=f"recall {before} -> {after}", lines=lines)
        new["schema_version"] = new.get("schema_version", 1) + 1
        memory.save(new, folder, change=f"refactor after game {game_i}: " + "; ".join(lines))
        match.log(f"refactor kept (recall {before} -> {after}):\n  " + "\n  ".join(lines))
        return dict(status="kept", recall_before=before, recall_after=after, lines=lines)
    finally:
        match.claude_log.close()
