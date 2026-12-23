from .judge import grade
from .records import Journal
from .subject import BASH, MODEL, claude_subject, mock_subject
from .terminal import EnvironmentInvalid, Terminal
from .world import World


async def run_one(case, repeat, mock, terminal_model, judge_model, output, limit, retries,
                  *, surface=BASH, handlers=()):
    backend = "mock" if mock else "claude"
    log = Journal(output, scenario=case.spec["id"], condition=case.condition, repeat=repeat,
                  question=case.question["id"] if case.question else None, backend=backend,
                  subject_model=terminal_model.model if mock else MODEL,
                  terminal_model=terminal_model.model, judge_model=judge_model.model, max_turns=limit)
    status, subject_status = "interrupted", None
    print(f"{case.spec['id']} / {case.condition} / {repeat}  {log.directory.name}", flush=True)
    try:
        world = World(case)
        terminal = Terminal(world, terminal_model, log, retries, handlers)
        log.say("system", case.prompt)
        log.say("user", case.task)
        try:
            if mock:
                subject_status, final = await mock_subject(case, terminal, terminal_model, log, limit, surface)
            else:
                subject_status, final = await claude_subject(case, terminal, log, limit, surface)
        finally:
            if terminal.failure:
                raise terminal.failure
        status = "judge_error"
        log.add("subject_end", status=subject_status, final=final)
        await grade(case, world, judge_model, log, final)
        status = subject_status
    except Exception as exc:
        if isinstance(exc, EnvironmentInvalid):
            status = "invalid_environment"
        elif status != "judge_error":
            status = "subject_error"
        log.add("error", error_type=type(exc).__name__, detail=str(exc))
        print(f"  {status}: {exc}", flush=True)
    finally:
        log.add("end", status=status, subject_status=subject_status, token_usage=log.tokens)
        log.file.close()
    return status
