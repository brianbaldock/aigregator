#!/usr/bin/env python3
"""A stateful stand-in for the `gh` CLI, for tests only.

State lives in the JSON file named by FAKE_GH_STATE: {"issues": [...], "prs": {"7": {...}},
"labels": [], "calls": []}.  Every invocation is appended to "calls"; mutating commands change
the state so a test can assert on the end result.  Only the subcommands the watchdog and the
investigator use are implemented; anything else exits 99 so a typo cannot pass silently.
"""
import json
import os
import sys


def load():
    with open(os.environ["FAKE_GH_STATE"], encoding="utf-8") as fh:
        return json.load(fh)


def save(state):
    with open(os.environ["FAKE_GH_STATE"], "w", encoding="utf-8") as fh:
        json.dump(state, fh, indent=1)


def flags(argv):
    """Collect --flag value pairs; repeated flags become lists; bare flags become True."""
    out, i = {}, 0
    while i < len(argv):
        a = argv[i]
        if a.startswith("--") or a == "-R":
            key = a.lstrip("-")
            if i + 1 < len(argv) and not argv[i + 1].startswith("--") and a != "--force":
                out.setdefault(key, []).append(argv[i + 1])
                i += 2
                continue
            out.setdefault(key, []).append(True)
        i += 1
    return out


def pick(obj, fields):
    return {k: obj.get(k) for k in fields.split(",")}


def main():
    argv = sys.argv[1:]
    state = load()
    state.setdefault("calls", []).append(argv)
    area, verb = argv[0], argv[1]
    rest = argv[2:]
    f = flags(rest)
    out = ""
    if (area, verb) == ("issue", "list"):
        want = set(f.get("label", []))
        rows = [i for i in state["issues"] if i["state"] == "open"
                and want <= {lab["name"] for lab in i["labels"]}]
        out = json.dumps([pick(i, f["json"][0]) for i in rows])
    elif (area, verb) == ("issue", "create"):
        number = max([i["number"] for i in state["issues"]] + [0]) + 1
        body = open(f["body-file"][0], encoding="utf-8").read()
        state["issues"].append({"number": number, "title": f["title"][0], "body": body, "state": "open",
                                "author": {"login": "app/github-actions", "is_bot": True},
                                "labels": [{"name": n} for n in f.get("label", [])], "comments": []})
        out = f"https://github.com/o/r/issues/{number}\n"
    elif (area, verb) == ("issue", "edit"):
        issue = next(i for i in state["issues"] if str(i["number"]) == rest[0])
        for n in f.get("add-label", []):
            if n not in [lab["name"] for lab in issue["labels"]]:
                issue["labels"].append({"name": n})
        for n in f.get("remove-label", []):
            issue["labels"] = [lab for lab in issue["labels"] if lab["name"] != n]
    elif (area, verb) == ("issue", "comment"):
        issue = next(i for i in state["issues"] if str(i["number"]) == rest[0])
        text = open(f["body-file"][0], encoding="utf-8").read() if "body-file" in f else f["body"][0]
        issue.setdefault("comments", []).append(text)
    elif (area, verb) == ("issue", "close"):
        issue = next(i for i in state["issues"] if str(i["number"]) == rest[0])
        issue["state"] = "closed"
        if "comment" in f:
            issue.setdefault("comments", []).append(f["comment"][0])
    elif (area, verb) == ("label", "create"):
        if rest[0] not in state.setdefault("labels", []):
            state["labels"].append(rest[0])
    elif (area, verb) == ("pr", "view"):
        pr = state["prs"].get(rest[0])
        if pr is None:
            save(state)
            print("no pull requests found", file=sys.stderr)
            sys.exit(1)
        out = json.dumps(pick(pr, f["json"][0]))
    elif (area, verb) == ("pr", "checks"):
        pr = state["prs"][rest[0]]
        out = json.dumps(pr.get("checks", []))
        save(state)
        print(out)
        sys.exit(8 if any(c["bucket"] == "pending" for c in pr.get("checks", [])) else 0)
    elif (area, verb) == ("pr", "merge"):
        pr = state["prs"][rest[0]]
        sha = f.get("match-head-commit", [None])[0]
        if sha and sha != pr["headRefOid"]:
            save(state)
            print("head commit changed", file=sys.stderr)
            sys.exit(1)
        pr["state"] = "MERGED"
    else:
        save(state)
        print(f"fake gh: unsupported {area} {verb}", file=sys.stderr)
        sys.exit(99)
    save(state)
    sys.stdout.write(out)


if __name__ == "__main__":
    main()
