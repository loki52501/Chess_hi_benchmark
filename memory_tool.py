import os, shutil, sys, time
import yaml
import memory

# python memory_tool.py tree [folder]          the class tree with entry counts and stats
#                       diff <a> <b>           what changed between two memory.yaml files or knowledge folders
#                       rollback <snapshot>    put a snapshot folder back as the knowledge folder (current one saved first)
#                       validate [folder]      check memory.yaml against the contract

def tree(m):   # lines of the class tree, children indented under their parent
    classes, by_class = m["classes"], {}
    for e in memory.entries(m):
        by_class.setdefault(e["class"], []).append(e)
    lines = []
    def walk(name, depth):
        own = by_class.get(name, [])
        cited = sum(e["stats"]["cited"] for e in own)
        helped = sum(e["stats"]["helped"] for e in own)
        info = f"  ({len(own)} entries, cited {cited}, helped {helped})" if own else ""
        prio = classes[name].get("priority")
        lines.append(f"{'  ' * depth}{name}{' [' + prio + ']' if prio else ''}{info}")
        for e in own:
            s = e["stats"]
            lines.append(f"{'  ' * (depth + 1)}- {e['id']} {e.get('name', '')}  conf {s['confidence']:.2f}, retrieved {s['retrieved']}, "
                         f"cited {s['cited']}, helped {s['helped']}")
        for child in sorted(n for n, c in classes.items() if c.get("parent") == name):
            walk(child, depth + 1)
    walk("Concept", 0)
    return lines

def load_any(p):   # a memory.yaml file or a knowledge folder; no validation, so broken files can be compared too
    p = memory.path(p) if os.path.isdir(p) else p
    with open(p, encoding="utf-8") as f:
        return memory.normalize(yaml.safe_load(f))

def diff(a, b):   # lines describing what changed from a to b
    ma, mb = load_any(a), load_any(b)
    ea = {e["id"]: e for e in memory.entries(ma)}
    eb = {e["id"]: e for e in memory.entries(mb)}
    lines = [f"+ {i} ({eb[i]['class']}) {eb[i].get('name', '')}" for i in eb if i not in ea]
    lines += [f"- {i} ({ea[i]['class']}) {ea[i].get('name', '')}" for i in ea if i not in eb]
    for i in ea:
        if i in eb:
            changed = sorted(k for k in set(ea[i]) | set(eb[i]) if ea[i].get(k) != eb[i].get(k))
            if changed:
                lines.append(f"~ {i}: {', '.join(changed)}")
    ca, cb = ma.get("classes", {}), mb.get("classes", {})
    lines += [f"+ class {c} (parent {cb[c].get('parent')})" for c in cb if c not in ca]
    lines += [f"- class {c}" for c in ca if c not in cb]
    lines += [f"~ class {c}" for c in ca if c in cb and ca[c] != cb[c]]
    if ma.get("schema_version") != mb.get("schema_version"):
        lines.append(f"~ schema_version {ma.get('schema_version')} -> {mb.get('schema_version')}")
    return lines or ["no differences"]

def rollback(snapshot, folder=None):   # validate the snapshot, save the current folder aside, then copy the snapshot in
    folder = folder or memory.KNOWLEDGE_DIR
    memory.load(snapshot)   # raises if the snapshot itself is broken
    aside = f"{folder}_before_rollback_{time.strftime('%Y%m%d_%H%M%S')}"
    if os.path.exists(folder):
        shutil.copytree(folder, aside)
        shutil.rmtree(folder)
    shutil.copytree(snapshot, folder)
    return aside

def main(args):
    if not args or args[0] not in ("tree", "diff", "rollback", "validate"):
        return "usage: python memory_tool.py tree [folder] | diff <a> <b> | rollback <snapshot> | validate [folder]"
    cmd, rest = args[0], args[1:]
    if cmd == "tree":
        return "\n".join(tree(memory.load(rest[0] if rest else None)))
    if cmd == "diff":
        return "\n".join(diff(rest[0], rest[1]))
    if cmd == "rollback":
        aside = rollback(rest[0])
        return f"knowledge rolled back to {rest[0]}; the previous version is in {aside}"
    try:
        m = memory.load(rest[0] if rest else None)
        return f"OK: schema {m['schema_version']}, {len(memory.entries(m))} entries, {len(m['classes'])} classes"
    except memory.KnowledgeError as e:
        return str(e)

if __name__ == "__main__":
    print(main(sys.argv[1:]))
