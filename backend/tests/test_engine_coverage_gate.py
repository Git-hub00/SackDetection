"""The counting engine's 100% coverage gate must cover the whole engine.

`ci.yml`'s SAC-9 AC14 step names both halves of the gate by hand: which test files
run, and which modules are measured. Those two hand-maintained lists fail in opposite
ways, and only one of them fails loudly.

Forget a **test file** and coverage drops, so the gate goes red and somebody looks. That
is exactly what happened: `tests/test_preexisting_recount.py` was missing and the gate
sat at 99.23%.

Forget a **module** and nothing goes red at all. The gate simply measures less and still
reports 100%. If `counting_fsm` starts delegating a decision to a new module, the code
that decides the number a mill acts on quietly stops being gated, and the green tick
that used to mean "every branch of the engine is exercised" now means "every branch of
the part we remembered to list".

So the boundary is enforced here instead of restated in a comment. This reads the real
workflow file and the real import graph — not a copy of either, because a check against
a hand-made copy of the thing it is checking is the defect this project keeps producing.
"""

import ast
import pathlib
import re

import pytest
import yaml

REPO = pathlib.Path(__file__).resolve().parents[2]
WORKFLOW = REPO / ".github/workflows/ci.yml"
APP = REPO / "backend/app"

#: The step whose `--cov=` list is the subject. Matched on the AC it implements rather
#: than on its prose, so rewording the step name does not silently disable this test.
GATE_MARKER = "SAC-9 AC14"

#: Where the walk starts: the engine's public entry points. Anything these reach inside
#: `app` is part of the engine whether or not anybody remembered to say so.
ENGINE_ROOTS = ("app.vision.counting_fsm",)


def _gate_step() -> str:
    steps = [
        step
        for job in yaml.safe_load(WORKFLOW.read_text())["jobs"].values()
        for step in job.get("steps", [])
        if GATE_MARKER in (step.get("name") or "")
    ]
    assert len(steps) == 1, f"expected exactly one {GATE_MARKER} step, found {len(steps)}"
    return steps[0]["run"]


def _module_path(module: str) -> pathlib.Path | None:
    rel = module.removeprefix("app.").replace(".", "/")
    for candidate in (APP / f"{rel}.py", APP / rel / "__init__.py"):
        if candidate.exists():
            return candidate
    return None


def _app_imports(module: str) -> set[str]:
    """Every `app.*` module this one imports, relative forms resolved."""
    path = _module_path(module)
    if path is None:
        return set()
    found: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.Import):
            found.update(a.name for a in node.names if a.name.startswith("app"))
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                # `from .geometry import x` inside app.vision.counting_fsm
                base = module.rsplit(".", node.level)[0]
                found.add(f"{base}.{node.module}" if node.module else base)
            elif node.module and node.module.startswith("app"):
                found.add(node.module)
    return found


def _closure() -> set[str]:
    seen: set[str] = set()
    queue = list(ENGINE_ROOTS)
    while queue:
        module = queue.pop()
        if module in seen or _module_path(module) is None:
            continue
        seen.add(module)
        queue.extend(_app_imports(module) - seen)
    return seen


def test_every_module_the_engine_reaches_is_measured_by_the_gate() -> None:
    """The gate's `--cov=` list must be a superset of the engine's import closure.

    A superset rather than an exact match: gating a module the engine no longer reaches
    is harmless, and demanding equality would turn a safe removal into a red build.
    """
    measured = set(re.findall(r"--cov=([\w.]+)", _gate_step()))
    missing = _closure() - measured
    assert not missing, (
        "the counting engine reaches these modules and the SAC-9 AC14 gate does not "
        f"measure them: {sorted(missing)}. Add each to the step's --cov= list in "
        ".github/workflows/ci.yml. Do not instead remove it from the engine's imports "
        "to make this pass — the point is that code deciding the count is gated."
    )


def test_the_closure_walk_would_notice_a_new_import() -> None:
    """The walk itself, checked — otherwise a broken walk reports an empty closure.

    An import graph that comes back empty makes the test above vacuously true, and a
    vacuous gate-check is worse than none: it reads as a guarantee.
    """
    closure = _closure()
    assert "app.vision.counting_fsm" in closure
    # `geometry` is reached only through counting_fsm's own import, so its presence is
    # evidence the walk followed an edge rather than just listing its roots.
    assert "app.vision.geometry" in closure
    assert _app_imports("app.vision.counting_fsm"), (
        "counting_fsm imports nothing from app — either the parser broke or the engine "
        "was restructured, and either way the test above is no longer checking anything"
    )


def test_the_gate_step_is_still_the_one_we_think_it_is() -> None:
    """Pins the other half of the step, so this file notices if the gate is weakened."""
    run = _gate_step()
    assert "--cov-fail-under=100" in run, "the gate no longer demands 100%"
    assert "--cov-branch" in run, "the gate no longer measures branches, only lines"
    for engine_test in ("test_counting_fsm.py", "test_geometry.py", "test_preexisting_recount.py"):
        assert engine_test in run, f"{engine_test} dropped out of the gate's file list"


@pytest.mark.parametrize("root", ENGINE_ROOTS)
def test_each_engine_root_exists(root: str) -> None:
    """A renamed module would otherwise silently shrink the closure to nothing."""
    assert _module_path(root) is not None, f"{root} does not exist"
