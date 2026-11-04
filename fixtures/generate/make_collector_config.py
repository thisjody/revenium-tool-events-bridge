"""Build the fixture collector config from the shipped recipe.

The recipe's own processors run unchanged. Its exporters are swapped for two
local files: raw.jsonl (no processors: what the app emitted, content and
planted secrets included) and recipe.jsonl (after the recipe's processors).
Neither pipeline batches, so every app export stays one line.
"""

import sys

import yaml

recipe_path, out_path, out_dir = sys.argv[1:4]
cfg = yaml.safe_load(open(recipe_path))
cfg["exporters"] = {
    "file/raw": {"path": f"{out_dir}/raw.jsonl", "format": "json"},
    "file/recipe": {"path": f"{out_dir}/recipe.jsonl", "format": "json"},
}
processors = cfg["service"]["pipelines"]["traces/tool_bridge"]["processors"]
cfg["service"] = {
    "pipelines": {
        "traces/raw": {"receivers": ["otlp"], "processors": [], "exporters": ["file/raw"]},
        "traces/recipe": {"receivers": ["otlp"], "processors": processors, "exporters": ["file/recipe"]},
    },
    "telemetry": {"metrics": {"level": "none"}},
}
yaml.safe_dump(cfg, open(out_path, "w"), sort_keys=False)
