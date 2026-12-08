"""A conservative subset of Node and Python version rules.

An unsupported or ambiguous expression returns None, never a guessed match.
"""
import re

Triple = tuple[int, int, int]
RE_VERSION = re.compile(r"v?([0-9]{1,5}(?:\.[0-9]{1,5}){0,2})")


def parse(text: str) -> tuple[Triple, int] | None:
    m = RE_VERSION.fullmatch(text.strip())
    if not m:
        return None
    parts = tuple(map(int, m[1].split(".")))
    return (parts + (0,) * (3 - len(parts)), len(parts))


def _match(actual: Triple, op: str, target: Triple, length: int, node: bool) -> bool:
    major, minor, patch = target
    if op == ">=":
        return actual >= target
    if op == ">":
        return actual >= _upper(target, length) if node and length < 3 else actual > target
    if op == "<=":
        return actual < _upper(target, length) if node and length < 3 else actual <= target
    if op == "<":
        return actual < target
    if op == "~":
        return target <= actual < _upper(target, min(length, 2))
    if op == "~=":
        return target <= actual < _upper(target, length - 1)
    if op == "^":
        index = 1 if major else 2 if minor or length == 2 else 3 if length == 3 else 1
        return target <= actual < _upper(target, index)
    equal = actual[:length] == target[:length] if node or op.endswith("*") else actual == target
    return not equal if op.startswith("!=") else equal


def _upper(target: Triple, index: int) -> Triple:
    pref = target[:index - 1] + (target[index - 1] + 1,)
    return pref + (0,) * (3 - index)


def match(actual: Triple, spec: str, *, node: bool) -> bool | None:
    if not spec or len(spec) > 180:
        return None
    groups = spec.strip().split("||") if node else [spec]
    answers = []
    for g in groups:
        g = g.strip()
        if not g:
            return None
        if node:
            g = re.sub(r"([<>]=?|[=^~])\s+(?=[v0-9])", r"\1", g)
            tokens = g.split()
        else:
            tokens = [re.sub(r"\s+", "", t) for t in g.split(",")]
        results = []
        for t in tokens:
            if node and t.lower() in ("*", "x"):
                results.append(True)
                continue
            regex = r"(>=|<=|>|<|=|\^|~)?(v?\d+(?:\.\d+){0,2})(\.[xX*])?" if node else r"(>=|<=|==|!=|~=|>|<)(\d+(?:\.\d+){0,2})(\.\*)?"
            m = re.fullmatch(regex, t)
            if not m or not (v := parse(m[2])):
                return None
            target, length = v
            op = m[1] or "="
            if m[3]:
                if length == 3 or op not in ("=", "==", "!="):
                    return None
                op += "*"
            if op == "~=" and length < 2:
                return None
            results.append(_match(actual, op, target, length, node))
        answers.append(all(results))
    return any(answers)
