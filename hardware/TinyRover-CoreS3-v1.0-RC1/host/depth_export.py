"""Turn the depth model into the depth.onnx that depth_view.OnnxEyes reads, so a computer without torch can drive.

    python depth_export.py MODEL OUT        (MODEL: the folder with model.safetensors; OUT: folder for depth.onnx)

Needs torch, transformers, onnx and onnxruntime. Downloads nothing. The file gives the depth and what the encoder made of
the lower rows, for eye_learn.py. Refuses to leave a file that differs from the original on made-up pictures.
"""
import os
import sys
from pathlib import Path

os.environ["HF_HUB_OFFLINE"] = "1"
import numpy as np
import torch
from PIL import Image

from depth_view import Eyes, OnnxEyes


class Two(torch.nn.Module):
    def __init__(self, net):
        super().__init__()
        self.net = net

    def forward(self, pixels):
        kept = []
        hook = self.net.backbone.register_forward_hook(lambda m, i, o: kept.append(o.feature_maps[-1]))
        depth = self.net(pixel_values=pixels).predicted_depth
        hook.remove()
        return depth, kept[0][:, -13 * 24:].reshape(1, 13, 24, 384)


def main(model, out):
    eyes, out = Eyes(model), Path(out)
    eyes.net.to("cpu")
    eyes.device = "cpu"
    out.mkdir(parents=True, exist_ok=True)
    try:
        with torch.no_grad():
            torch.onnx.export(Two(eyes.net).eval(), (torch.zeros(1, 3, 252, 336),), str(out / "depth.onnx"),
                              input_names=["pixels"], output_names=["depth", "inner"], opset_version=17, dynamo=False)
        dice, new, worst = np.random.default_rng(1), OnnxEyes(out), 0
        for _ in range(5):
            small = Image.fromarray(dice.integers(0, 255, (12, 16, 3), np.uint8)).resize((320, 240), Image.Resampling.BICUBIC)
            for a, b in zip(eyes.look([small]), new.look([small])):
                worst = max(worst, float(np.abs(a - b).max() / np.abs(a).max()))
        print(f"largest relative difference {worst:.6f}")
        if worst > .002:
            raise ValueError("differs from the original")
    except BaseException:
        (out / "depth.onnx").unlink(missing_ok=True)
        raise


if __name__ == "__main__":
    main(*sys.argv[1:])
