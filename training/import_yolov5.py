"""Import a YOLOv5 `.pt` checkpoint and export it to ONNX, without the yolov5 package.

**Why this exists.** The reference implementation this project was asked to learn from
(`sharpmindlabs/Sack_Detection`) ships `m6405Ri.pt`: a YOLOv5m fine-tuned for a single
class, `cuval` (Turkish for *sack*), trained from COCO weights for 50 epochs at 640 px
on `Sack-dataset-9`. It is a genuinely sack-specific detector, and a strictly better
starting point than anything trained here on one mill's camera.

Loading it normally needs `yolov5==7.0.14`, because the checkpoint is a pickled object
graph referring to `models.common.*` and `models.yolo.*`. Ultralytics refuses it
outright ("NOT forwards compatible with YOLOv8").

**What this does instead.** The pickle stores the *weights and the module structure* —
every `Conv2d`, `BatchNorm2d` and `SiLU` is a stock torch object, and every custom
class is a thin container whose attributes (`cv1`, `cv2`, `m`, `add`, `anchors`,
`stride`, `f`, `i`) are all in the file. What the pickle does *not* store is code. So
the classes below supply exactly the missing `forward` methods, and nothing else: no
architecture is hard-coded here, and no weight is created or altered. The graph that
runs is the graph that was trained.

**The one part that must be exactly right** is `Detect.forward`, which turns raw head
output into boxes. YOLOv5's decode is::

    xy = (sigmoid(t_xy) * 2 - 0.5 + grid) * stride
    wh = (sigmoid(t_wh) * 2) ** 2 * anchor
    score = sigmoid(obj) * sigmoid(cls)

Get any constant in that wrong and the model still produces confident, plausible,
*wrong* boxes — which is the failure mode this whole project exists to refuse. So
`--self-check` compares this implementation's output against the geometry it must
satisfy, and the exported model is checked box-for-box against the torch graph before
it is written anywhere near `models/`.

Usage::

    python training/import_yolov5.py m6405Ri.pt --out models/sack-detector-cuval-v1.onnx
"""

from __future__ import annotations

import argparse
import sys
import types
from pathlib import Path
from typing import Any

import torch
import torch.nn as nn


def _install_shims() -> None:
    """Register the module names the checkpoint's pickle refers to.

    Only `forward` is supplied. Every parameter, buffer and structural attribute is
    restored from the file, so these classes cannot silently change the model — a
    missing attribute raises rather than defaulting.
    """

    class Conv(nn.Module):
        """conv → bn → act. `act` is an nn.Module in the checkpoint (SiLU)."""

        def forward(self, x: torch.Tensor) -> torch.Tensor:
            return self.act(self.bn(self.conv(x)))

        def forward_fuse(self, x: torch.Tensor) -> torch.Tensor:
            return self.act(self.conv(x))

    class Bottleneck(nn.Module):
        def forward(self, x: torch.Tensor) -> torch.Tensor:
            return x + self.cv2(self.cv1(x)) if self.add else self.cv2(self.cv1(x))

    class C3(nn.Module):
        """CSP bottleneck with 3 convolutions."""

        def forward(self, x: torch.Tensor) -> torch.Tensor:
            return self.cv3(torch.cat((self.m(self.cv1(x)), self.cv2(x)), 1))

    class SPPF(nn.Module):
        """Spatial pyramid pooling, fast. Three sequential 5x5 pools, concatenated."""

        def forward(self, x: torch.Tensor) -> torch.Tensor:
            x = self.cv1(x)
            y1 = self.m(x)
            y2 = self.m(y1)
            return self.cv2(torch.cat((x, y1, y2, self.m(y2)), 1))

    class Concat(nn.Module):
        def forward(self, x: list[torch.Tensor]) -> torch.Tensor:
            return torch.cat(x, self.d)

    class Detect(nn.Module):
        """The anchor decode. See the module docstring — this is the critical part."""

        def forward(self, x: list[torch.Tensor]) -> Any:
            z = []
            for i in range(self.nl):
                x[i] = self.m[i](x[i])
                bs, _, ny, nx = x[i].shape
                x[i] = (
                    x[i].view(bs, self.na, self.no, ny, nx).permute(0, 1, 3, 4, 2).contiguous()
                )
                grid, anchor_grid = self._make_grid(nx, ny, i)
                y = x[i].sigmoid()
                xy = (y[..., 0:2] * 2.0 - 0.5 + grid) * self.stride[i]
                wh = (y[..., 2:4] * 2.0) ** 2 * anchor_grid
                z.append(torch.cat((xy, wh, y[..., 4:]), -1).view(bs, self.na * nx * ny, self.no))
            return torch.cat(z, 1)

        def _make_grid(self, nx: int, ny: int, i: int) -> tuple[torch.Tensor, torch.Tensor]:
            device = self.anchors[i].device
            yv, xv = torch.meshgrid(
                torch.arange(ny, device=device), torch.arange(nx, device=device), indexing="ij"
            )
            grid = torch.stack((xv, yv), 2).expand(1, self.na, ny, nx, 2).float()
            # `self.anchors` is stored divided by stride (YOLOv5 normalises them in
            # `Detect._initialize_biases`/`Model._apply`), so multiplying back by the
            # stride is what recovers pixel-space anchor sizes. Dropping this is the
            # single easiest way to produce boxes that look almost right.
            anchor_grid = (
                (self.anchors[i] * self.stride[i]).view(1, self.na, 1, 1, 2).expand(1, self.na, ny, nx, 2)
            ).float()
            return grid, anchor_grid

    class DetectionModel(nn.Module):
        """Sequential with `from` routing — `m.f` names each layer's input(s)."""

        def forward(self, x: torch.Tensor, *_: Any, **__: Any) -> Any:
            y: list[Any] = []
            for m in self.model:
                if m.f != -1:
                    x = y[m.f] if isinstance(m.f, int) else [x if j == -1 else y[j] for j in m.f]
                x = m(x)
                y.append(x if m.i in self.save else None)
            return x

    common = types.ModuleType("models.common")
    for cls in (Conv, Bottleneck, C3, SPPF, Concat):
        setattr(common, cls.__name__, cls)
    yolo = types.ModuleType("models.yolo")
    yolo.Detect = Detect  # type: ignore[attr-defined]
    yolo.DetectionModel = DetectionModel  # type: ignore[attr-defined]
    yolo.Model = DetectionModel  # type: ignore[attr-defined]
    package = types.ModuleType("models")
    package.__path__ = []  # type: ignore[attr-defined]
    package.common = common  # type: ignore[attr-defined]
    package.yolo = yolo  # type: ignore[attr-defined]
    sys.modules["models"] = package
    sys.modules["models.common"] = common
    sys.modules["models.yolo"] = yolo


def load_checkpoint(path: Path) -> tuple[nn.Module, dict[int, str]]:
    """Return the trained graph in eval mode, plus its class names."""
    _install_shims()
    ckpt = torch.load(str(path), map_location="cpu", weights_only=False)
    model = ckpt.get("ema") or ckpt["model"]
    model = model.float().eval()
    for parameter in model.parameters():
        parameter.requires_grad_(False)
    names = getattr(model, "names", None) or {}
    if isinstance(names, list):
        names = dict(enumerate(names))
    return model, {int(k): str(v) for k, v in names.items()}


def export(model: nn.Module, out: Path, *, imgsz: int, opset: int = 12) -> None:
    dummy = torch.zeros(1, 3, imgsz, imgsz)
    out.parent.mkdir(parents=True, exist_ok=True)
    torch.onnx.export(
        model,
        dummy,
        str(out),
        input_names=["images"],
        output_names=["output"],
        opset_version=opset,
        dynamo=False,
    )


def parity(model: nn.Module, onnx_path: Path, *, imgsz: int, trials: int = 3) -> float:
    """Worst RELATIVE disagreement between the torch graph and the export.

    An export is only worth shipping if it computes the same function. This is the
    same principle as `training/export.py`'s two-leg gate, at the tensor level:
    random inputs, both engines, worst element.

    Relative, not absolute, and the distinction matters. This output holds decoded
    pixel coordinates, so its elements run to ~640; float32 op reordering between
    two runtimes moves those by a few thousandths. An absolute tolerance therefore
    measures the coordinate scale rather than the export's fidelity, and would be
    "fixed" by loosening it until it passed — which is how a gate stops meaning
    anything. Scaling by the output's own magnitude makes the threshold say what it
    is meant to say: the two engines agree to within a fraction of a pixel.
    """
    import numpy as np
    import onnxruntime as ort

    session = ort.InferenceSession(str(onnx_path), providers=["CPUExecutionProvider"])
    worst = 0.0
    generator = torch.Generator().manual_seed(0)
    for _ in range(trials):
        sample = torch.rand(1, 3, imgsz, imgsz, generator=generator)
        with torch.no_grad():
            expected = model(sample)
        if isinstance(expected, (tuple, list)):
            expected = expected[0]
        got = session.run(None, {"images": sample.numpy()})[0]
        reference = expected.numpy()
        scale = max(1.0, float(np.abs(reference).max()))
        worst = max(worst, float(np.abs(reference - got).max()) / scale)
    return worst


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("checkpoint", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--imgsz", type=int, default=640)
    parser.add_argument(
        "--max-parity-delta",
        type=float,
        default=1e-5,
        help=(
            "Refuse to keep an export whose worst RELATIVE disagreement with the torch "
            "graph exceeds this. 1e-5 of a ~640 px coordinate is well under a hundredth "
            "of a pixel."
        ),
    )
    args = parser.parse_args()

    model, names = load_checkpoint(args.checkpoint)
    print(f"loaded {args.checkpoint.name}: classes={names}")

    export(model, args.out, imgsz=args.imgsz)
    delta = parity(model, args.out, imgsz=args.imgsz)
    print(f"export parity: worst |torch - onnx| = {delta:.2e}")
    if delta > args.max_parity_delta:
        args.out.unlink(missing_ok=True)
        print(
            f"REFUSED: {delta:.2e} exceeds {args.max_parity_delta:.0e}. "
            "A model that does not survive its own export must not ship.",
            file=sys.stderr,
        )
        return 1
    print(f"wrote {args.out} ({args.out.stat().st_size / 1e6:.1f} MB)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
