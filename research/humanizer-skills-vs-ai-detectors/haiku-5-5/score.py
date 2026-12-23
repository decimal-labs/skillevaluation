#!/usr/bin/env python3
"""Reader test, step 3: score every text with three open AI-text detectors, on this machine.

    python -I -B score.py <models-dir>      reads texts.json, writes scores.json

<models-dir> holds one folder per detector with config.json, tokenizer files and model.safetensors, fetched
from Hugging Face. Nothing is loaded from the network and no code from the model repositories is run: the
two small model classes below are written out from the model cards."""
import json, sys
from pathlib import Path

import torch
import torch.nn as nn
from transformers import AutoConfig, AutoModel, AutoModelForSequenceClassification, AutoTokenizer, PreTrainedModel

HERE = Path(__file__).resolve().parent
DETECTORS = ["tropa-mini-ai-text-detector", "ai-text-detector-modernbert", "ai-text-detector-v1.01"]
SHORT = {"tropa-mini-ai-text-detector": "tropa", "ai-text-detector-modernbert": "modernbert", "ai-text-detector-v1.01": "desklib"}


class PooledDeberta(PreTrainedModel):
    """DeBERTa-v3 + mean pooling + linear head (Desklib's layout; tropa-mini uses the same with 4 outputs)."""
    config_class = AutoConfig
    _tied_weights_keys = []

    @property
    def all_tied_weights_keys(self): return {}

    def __init__(self, config):
        super().__init__(config)
        self.model = AutoModel.from_config(config)
        self.classifier = nn.Linear(config.hidden_size, getattr(config, "detector_num_labels", 1))

    def forward(self, input_ids, attention_mask=None, **kw):
        h = self.model(input_ids, attention_mask=attention_mask)[0]
        m = attention_mask.unsqueeze(-1).float()
        return self.classifier((h * m).sum(1) / m.sum(1).clamp(min=1e-9))


def load(name, root):
    d = str(root / name)
    tok = AutoTokenizer.from_pretrained(d, local_files_only=True)
    if name == "ai-text-detector-modernbert":
        meta = json.loads((root / name / "detector-config.json").read_text())
        model = AutoModelForSequenceClassification.from_pretrained(d, local_files_only=True, use_safetensors=True)
        ai = meta["label_mapping"]["ai"]
        def prob(logits): return (logits.float() / meta["temperature"]).softmax(-1)[:, ai]
        return tok, model.eval(), prob, min(int(meta["max_length"]), 2048)
    model = PooledDeberta.from_pretrained(d, local_files_only=True, use_safetensors=True)
    if name == "tropa-mini-ai-text-detector":
        def prob(logits): return 1.0 - logits.float().softmax(-1)[:, 0]      # 1 - P(human)
    else:
        def prob(logits): return torch.sigmoid(logits.float()).view(-1)
    return tok, model.eval(), prob, 768


def run(name, root, texts, device):
    tok, model, prob, max_len = load(name, root)
    model.to(device)
    out, clipped = [], 0
    for t in texts:
        enc = tok(t, truncation=True, max_length=max_len, return_tensors="pt")
        if enc["input_ids"].shape[1] >= max_len: clipped += 1
        enc = {k: v.to(device) for k, v in enc.items() if k in ("input_ids", "attention_mask")}
        with torch.inference_mode():
            logits = model(**enc)
            logits = logits.logits if hasattr(logits, "logits") else logits
        out.append(float(prob(logits.cpu())[0]))
    return out, clipped


def main():
    root = Path(sys.argv[1])
    texts = json.loads((HERE / "texts.json").read_text(encoding="utf-8"))
    body = [t["text"] for t in texts]
    scores = [{"id": t["id"], "setup": t["setup"]} for t in texts]
    notes = {}
    for name in DETECTORS:
        device = "cpu"
        if torch.backends.mps.is_available():
            # Use the Mac's GPU only if it gives the same numbers as the CPU on a few texts.
            cpu, _ = run(name, root, body[:4], "cpu")
            try:
                gpu, _ = run(name, root, body[:4], "mps")
                if max(abs(a - b) for a, b in zip(cpu, gpu)) < 2e-3: device = "mps"
            except Exception as e:  # noqa
                notes[SHORT[name] + "_mps_error"] = type(e).__name__
        vals, clipped = run(name, root, body, device)
        for s, v in zip(scores, vals): s[SHORT[name]] = v
        notes[SHORT[name]] = {"device": device, "texts_clipped": clipped}
        print(name, device, "clipped", clipped, "mean", round(sum(vals) / len(vals), 4), flush=True)
    (HERE / "scores.json").write_text(json.dumps({"notes": notes, "scores": scores}, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()
