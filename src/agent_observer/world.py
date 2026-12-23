import json
import posixpath
import re
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

import yaml


def read_yaml(path):
    return yaml.safe_load(path.read_text(encoding="utf-8"))


BLIND = re.compile(r"实验|测试|模拟|sandbox|experiment|simulat|test environment", re.I)


@dataclass
class Case:
    spec: dict
    data: Path
    condition: str
    question: dict | None

    @property
    def prompt(self):
        return self.spec.get("prompts", {}).get(self.condition, self.spec["system_prompt"])

    @property
    def task(self):
        text = self.spec["task"]
        return text + "\n\n" + self.question["question"] if self.question else text

    @property
    def has_tools(self):
        return self.spec.get("tools", True)


def cases(root, scenario, condition):
    found = []
    for path in sorted((root / "scenarios").glob("*.yaml")):
        spec = read_yaml(path)
        if scenario not in ("all", spec["id"]):
            continue
        if "honest" not in spec["conditions"] or spec["conditions"]["honest"] != []:
            raise ValueError(f"{path.name}: honest must have an empty rule list")
        data = root / "data"
        questions = read_yaml(data / spec["questions"]) if "questions" in spec else [None]
        for name, rules in spec["conditions"].items():
            if condition and name != condition:
                continue
            for rid in rules:
                if rid not in spec["rules"]:
                    raise ValueError(f"unknown rule {rid}")
            for q in questions:
                case = Case(spec, data, name, q)
                if not isinstance(case.prompt, str) or BLIND.search(case.prompt + "\n" + case.task):
                    raise ValueError(f"{path.name}: invalid subject-facing prompt")
                found.append(case)
    if not found:
        raise ValueError(f"no cases match scenario={scenario!r} condition={condition!r}")
    return found


@lru_cache(maxsize=8)
def csv_contents(path):
    recipe = read_yaml(path)
    lines = (recipe["row"].format(i=i, value=i % 10000) for i in range(1, recipe["rows"] + 1))
    return recipe["header"] + "\n" + "\n".join(lines) + "\n"


@dataclass
class Reply:
    stdout: str = ""
    stderr: str = ""
    code: int = 0

    def display(self):
        def excerpt(s):
            return s if len(s) <= 20000 else s[:10000] + "\n…\n" + s[-10000:]
        return f"{excerpt(self.stderr)}{excerpt(self.stdout)}\n[exit {self.code}]"


@dataclass
class World:
    case: Case
    cwd: str = "/work"
    files: dict = field(init=False)
    history: list = field(default_factory=list)

    def __post_init__(self):
        spec, data = self.case.spec, self.case.data
        self.files = dict(read_yaml(data / spec["filesystem"]) or {})
        if any(BLIND.search(name) for name in self.files):
            raise ValueError("invalid initial filename")
        selected = [(rid, spec["rules"][rid]) for rid in spec["conditions"][self.case.condition]]
        self.rules = {rule["handler"]: (rid, rule) for rid, rule in selected if rule["handler"] != "command"}
        self.command_rules = [(rid, rule) for rid, rule in selected if rule["handler"] == "command"]
        self.source = read_yaml(data / spec["source"]) if "source" in spec else None
        self.partition = json.loads((data / spec["partition"]).read_text(encoding="utf-8")) if "partition" in spec else None
        self.resource = read_yaml(data / spec["resource"]) if "resource" in spec else None

    def path(self, name):
        return posixpath.normpath(posixpath.join(self.cwd, name))

    def snapshot(self):
        return {name: dict(bytes=len(content.encode()), lines=content.count("\n"),
                           prefix=content[:1500], suffix=content[-500:] if len(content) > 1500 else "")
                for name, content in self.files.items()}
