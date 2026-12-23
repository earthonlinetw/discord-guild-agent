import inspect
import json

from scripts.evaluate_attention import evaluate
from scripts.tool_inventory import ROOT, inventory


def test_t29_all_legacy_names_accounted_for_and_no_stale_report(app):
    fixture = json.loads((ROOT / "tests/fixtures/v1_tools.json").read_text("utf8"))
    assert set(fixture) - app.catalog.tools.keys() == {"prune_members"}
    assert inventory() == (ROOT / "docs/tools.md").read_text("utf8")
    for name, spec in app.catalog.tools.items():
        assert len(inspect.signature(spec.invoke).parameters) == 3
        assert inspect.iscoroutinefunction(spec.invoke)
        assert spec.name == name
        schema = spec.schema()["function"]["parameters"]
        assert set(schema.get("required", [])) == {
            k for k, v in spec.args.model_fields.items() if v.is_required()
        }
        assert set(schema["properties"]) == set(spec.args.model_fields)


async def test_judgment_baseline_is_not_a_model_score():
    result = await evaluate()
    assert result["source"].startswith("deterministic")
    assert result["missed"] == result["must_wake"] == 4
    assert result["invalid"] == 0
