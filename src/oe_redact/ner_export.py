"""Turn the name model's weights into the ONNX file the redactor runs: `python ner_export.py <model folder>`.

`oe_redact.ner setup` runs this in a throwaway environment (`uv run --no-project --with torch ...`), so torch and
transformers are never installed into the app itself. It imports nothing from oe_redact for the same reason. It reads
`model.safetensors` and `config.json` from the folder and writes `model.onnx` (the graph) and `model.onnx.data` (the
weights) next to them. With the weights in their own file, ONNX Runtime maps them instead of copying them, so the
model needs about 0.5 GB of memory rather than 2.7 GB.
"""

from __future__ import annotations

import sys
from pathlib import Path


def export(folder: Path) -> Path:
    import torch
    from transformers import AutoModelForTokenClassification

    model = AutoModelForTokenClassification.from_pretrained(str(folder), local_files_only=True).eval()
    ids = torch.tensor([[0, 581, 4426, 83, 2], [0, 581, 4426, 83, 2]], dtype=torch.long)
    mask = torch.ones_like(ids)
    out = folder / "model.onnx.part"
    with torch.no_grad():
        torch.onnx.export(
            model,
            (ids, mask),
            str(out),
            input_names=["input_ids", "attention_mask"],
            output_names=["logits"],
            dynamic_axes={
                "input_ids": {0: "b", 1: "s"},
                "attention_mask": {0: "b", 1: "s"},
                "logits": {0: "b", 1: "s"},
            },
            opset_version=17,
            dynamo=False,
        )
    import onnx

    graph = onnx.load(str(out))
    final = folder / "model.onnx"
    for f in (final, folder / "model.onnx.data"):
        f.unlink(missing_ok=True)
    onnx.save_model(
        graph,
        str(final),
        save_as_external_data=True,
        all_tensors_to_one_file=True,
        location="model.onnx.data",
        size_threshold=1024,
    )
    out.unlink()
    for f in (final, folder / "model.onnx.data"):
        f.chmod(0o644)  # onnx writes the weights owner-only; a server running as another user must read them
    return final


if __name__ == "__main__":
    print(export(Path(sys.argv[1])))
