"""Turn the original D-FINE weights into the model.onnx that spotter.dfine reads. Downloads nothing.

    dfine_export.py FOLDER PICTURE      (FOLDER: model.safetensors, config.json; PICTURE: with a clear person)

Needs torch, transformers (with d_fine), onnx and onnxruntime. Refuses to leave a model.onnx that differs
from the original, or that is not sure of the person: a published conversion of older weights was not.
"""
import os
import sys
from pathlib import Path

os.environ["HF_HUB_OFFLINE"] = "1"
import numpy as np
import onnxruntime
import torch
from PIL import Image
from transformers import DFineForObjectDetection


class Two(torch.nn.Module):
    def __init__(self, net):
        super().__init__()
        self.net = net

    def forward(self, pixel_values):
        out = self.net(pixel_values=pixel_values)
        return out.logits, out.pred_boxes


def main(folder, picture):
    net, info = DFineForObjectDetection.from_pretrained(folder, local_files_only=True, output_loading_info=True)
    if any(info.values()):
        raise SystemExit(f"weights do not fit: {info}")
    two = Two(net.eval())
    with Image.open(picture) as im:
        x = np.asarray(im.convert("RGB").resize((640, 640), Image.Resampling.BILINEAR), np.float32) / 255
    x = x.transpose(2, 0, 1)[None]
    new, names = Path(folder, "new.onnx"), ["logits", "pred_boxes"]
    try:
        with torch.no_grad():
            want = [v.numpy() for v in two(torch.from_numpy(x))]
            torch.onnx.export(two, (torch.from_numpy(x),), str(new), input_names=["pixel_values"],
                              output_names=names, opset_version=16, dynamo=False)
        got = onnxruntime.InferenceSession(str(new), providers=["CPUExecutionProvider"]).run(names, {"pixel_values": x})
        off = max(float(np.abs(a - b).max()) for a, b in zip(want, got))
        person = float(1 / (1 + np.exp(-got[0][0, :, 0].max())))
        print(f"largest difference {off:.4f}, person {person:.2f}")
        if off > .05 or person < .8:
            raise SystemExit("not good enough: model.onnx not written")
        new.replace(Path(folder, "model.onnx"))
    finally:
        new.unlink(missing_ok=True)


if __name__ == "__main__":
    main(*sys.argv[1:])
