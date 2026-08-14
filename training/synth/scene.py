"""Synthetic loading-bay renderer — the training set when no mill footage exists.

Real footage cannot leave the mill yet (BRD DR-101), and waiting for it would
leave the product shipping a COCO-pretrained placeholder that detects no sacks at
all. This module renders labelled loading scenes instead, so a detector can be
trained today and retrained on real frames the moment they arrive.

**Why synthetic data is worth anything here.** Sack counting does not need fine
appearance discrimination — it needs to find compact bag-shaped blobs on and
around a vehicle bed, from an arbitrary mounted-camera viewpoint, under whatever
light the shed has. Those are geometric and photometric properties, and they can
be varied far more widely in a renderer than any single mill could ever supply.
The model that comes out is deliberately *broad* rather than tuned to one bay,
which is what makes it usable at the second and third customer.

**Where the scene is defined.** Sacks and vehicles are placed on a flat world
plane in metres, then projected through a randomised pinhole camera. Varying the
camera's height, distance, yaw and pitch produces genuinely different viewpoints —
foreshortening, vanishing lines, sacks occluding each other from below — rather
than the 2D pastiche that scaling sprites on a flat background would give.

**What it cannot do, stated plainly.** Rendered sacks are not photographs. A model
trained only on this will read a real jute sack differently: texture, deformation
on impact, dust, and motion streaks are approximated, not reproduced. Accuracy
measured on held-out synthetic frames is therefore *not* the NFR-204 figure, and
`training/evaluate.py` refuses to report it as such. The value is a working
detector plus a proven training chain, not a validated one.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

import cv2
import numpy as np

# One class map for the whole project (TDD §14 convention).
CLASS_SACK = 0
CLASS_VEHICLE = 1
CLASS_NAMES = ("sack", "vehicle")


@dataclass
class Camera:
    """A randomised pinhole camera looking at the origin of the world plane."""

    width: int
    height: int
    focal: float
    #: Position in metres: x right, y forward, z up.
    eye: tuple[float, float, float]
    #: Where on the ground plane the camera is aimed.
    target: tuple[float, float, float]
    roll: float = 0.0

    def matrix(self) -> np.ndarray:
        eye = np.array(self.eye, dtype=np.float64)
        target = np.array(self.target, dtype=np.float64)
        forward = target - eye
        forward /= np.linalg.norm(forward)
        world_up = np.array([0.0, 0.0, 1.0])
        right = np.cross(forward, world_up)
        if np.linalg.norm(right) < 1e-6:
            right = np.array([1.0, 0.0, 0.0])
        right /= np.linalg.norm(right)
        up = np.cross(right, forward)
        if self.roll:
            cos_r, sin_r = math.cos(self.roll), math.sin(self.roll)
            right, up = right * cos_r + up * sin_r, up * cos_r - right * sin_r
        rotation = np.stack([right, -up, forward])  # image y grows downward
        translation = -rotation @ eye
        extrinsic = np.hstack([rotation, translation.reshape(3, 1)])
        intrinsic = np.array(
            [
                [self.focal, 0.0, self.width / 2],
                [0.0, self.focal, self.height / 2],
                [0, 0, 1.0],
            ]
        )
        return intrinsic @ extrinsic

    def project(self, points: np.ndarray) -> np.ndarray:
        """World points (N,3) → image points (N,2). Behind-camera points get NaN."""
        homogeneous = np.hstack([points, np.ones((len(points), 1))])
        projected = (self.matrix() @ homogeneous.T).T
        depth = projected[:, 2:3]
        with np.errstate(divide="ignore", invalid="ignore"):
            image = projected[:, :2] / depth
        image[depth[:, 0] <= 0.05] = np.nan
        return image


@dataclass
class Box3D:
    """An axis-aligned world box, drawn as a shaded cuboid."""

    centre: tuple[float, float, float]
    size: tuple[float, float, float]
    colour: tuple[int, int, int]
    label: int
    yaw: float = 0.0

    def corners(self) -> np.ndarray:
        cx, cy, cz = self.centre
        sx, sy, sz = (v / 2 for v in self.size)
        local = np.array(
            [
                [-sx, -sy, -sz],
                [sx, -sy, -sz],
                [sx, sy, -sz],
                [-sx, sy, -sz],
                [-sx, -sy, sz],
                [sx, -sy, sz],
                [sx, sy, sz],
                [-sx, sy, sz],
            ]
        )
        cos_y, sin_y = math.cos(self.yaw), math.sin(self.yaw)
        rotation = np.array([[cos_y, -sin_y, 0], [sin_y, cos_y, 0], [0, 0, 1]])
        return (local @ rotation.T) + np.array([cx, cy, cz])

    @property
    def depth_key(self) -> float:
        return self.centre[1]


CUBOID_FACES = (
    (0, 1, 2, 3),  # bottom
    (4, 5, 6, 7),  # top
    (0, 1, 5, 4),
    (1, 2, 6, 5),
    (2, 3, 7, 6),
    (3, 0, 4, 7),
)
FACE_SHADE = (0.55, 1.0, 0.85, 0.7, 0.8, 0.65)


@dataclass
class SceneParams:
    """Everything a scene randomises. Ranges are deliberately wide.

    A model trained on one mill's angle and lighting is a model that has to be
    retrained per customer. These ranges are the difference between a product and
    a bespoke install.
    """

    width: int = 960
    height: int = 540
    #: Camera mounting envelope, in metres.
    eye_height: tuple[float, float] = (2.2, 7.5)
    eye_distance: tuple[float, float] = (5.0, 14.0)
    eye_yaw_deg: tuple[float, float] = (-85.0, 85.0)
    focal_scale: tuple[float, float] = (0.7, 1.9)
    roll_deg: tuple[float, float] = (-7.0, 7.0)
    #: Scene contents.
    sacks_in_bed: tuple[int, int] = (0, 26)
    sacks_on_ground: tuple[int, int] = (0, 9)
    workers: tuple[int, int] = (0, 4)
    clutter: tuple[int, int] = (2, 12)
    #: Photometry.
    brightness: tuple[float, float] = (0.28, 1.35)
    contrast: tuple[float, float] = (0.55, 1.35)
    colour_temp: tuple[float, float] = (-38.0, 38.0)
    backlit_chance: float = 0.35
    motion_blur_chance: float = 0.4
    haze_chance: float = 0.25
    noise_sigma: tuple[float, float] = (0.0, 11.0)
    jpeg_quality: tuple[int, int] = (35, 95)
    night_chance: float = 0.22
    #: Sack geometry, in metres — jute sacks of ~50 kg are roughly this size.
    sack_size: tuple[float, float] = (0.32, 0.62)


@dataclass
class RenderedScene:
    image: np.ndarray
    #: (class_id, x_centre, y_centre, width, height) normalised — YOLO format.
    labels: list[tuple[int, float, float, float, float]] = field(default_factory=list)


def _random_camera(rng: np.random.Generator, params: SceneParams) -> Camera:
    yaw = math.radians(rng.uniform(*params.eye_yaw_deg))
    distance = rng.uniform(*params.eye_distance)
    height = rng.uniform(*params.eye_height)
    eye = (math.sin(yaw) * distance, -math.cos(yaw) * distance, height)
    # Aim somewhere on the bay floor, not always dead centre.
    target = (rng.uniform(-1.6, 1.6), rng.uniform(-1.2, 1.6), rng.uniform(0.2, 1.4))
    focal = params.width * rng.uniform(*params.focal_scale)
    return Camera(
        width=params.width,
        height=params.height,
        focal=focal,
        eye=eye,
        target=target,
        roll=math.radians(rng.uniform(*params.roll_deg)),
    )


def _sack_colour(rng: np.random.Generator) -> tuple[int, int, int]:
    """Jute, white polypropylene, and the dyed sacks mills actually use."""
    family = rng.integers(0, 4)
    if family == 0:  # jute brown
        base = rng.integers(90, 165)
        return (int(base * 0.62), int(base * 0.78), int(base))
    if family == 1:  # white / off-white woven
        base = rng.integers(180, 245)
        return (int(base), int(base), int(base - rng.integers(0, 22)))
    if family == 2:  # grey
        base = rng.integers(95, 175)
        return (int(base), int(base), int(base))
    tint = rng.integers(0, 3)  # dyed
    strong, weak = int(rng.integers(120, 210)), int(rng.integers(40, 110))
    return (
        (strong, weak, weak)
        if tint == 0
        else (weak, strong, weak)
        if tint == 1
        else (weak, weak, strong)
    )


def _build_objects(rng: np.random.Generator, params: SceneParams) -> list[Box3D]:
    objects: list[Box3D] = []

    has_vehicle = rng.random() < 0.9
    bed_top = 0.0
    bed_x = bed_y = 0.0
    bed_half_x = bed_half_y = 0.0
    if has_vehicle:
        # A truck bed: 2.0-2.6 m wide, 3.2-7.0 m long, deck 0.9-1.5 m up.
        bed_w = rng.uniform(2.0, 2.6)
        bed_l = rng.uniform(3.2, 7.0)
        deck = rng.uniform(0.9, 1.5)
        body_h = deck + rng.uniform(0.5, 1.1)
        bed_x = rng.uniform(-0.8, 0.8)
        bed_y = rng.uniform(-0.6, 0.9)
        yaw = math.radians(rng.uniform(-18.0, 18.0))
        grey = int(rng.integers(70, 205))
        objects.append(
            Box3D(
                centre=(bed_x, bed_y, body_h / 2),
                size=(bed_w, bed_l, body_h),
                colour=(grey, int(grey * 0.96), int(grey * 0.92)),
                label=CLASS_VEHICLE,
                yaw=yaw,
            )
        )
        bed_top = deck
        bed_half_x, bed_half_y = bed_w / 2 * 0.82, bed_l / 2 * 0.82

    in_bed = int(rng.integers(*params.sacks_in_bed)) if has_vehicle else 0
    for _ in range(in_bed):
        size = rng.uniform(*params.sack_size)
        objects.append(
            Box3D(
                centre=(
                    bed_x + rng.uniform(-bed_half_x, bed_half_x),
                    bed_y + rng.uniform(-bed_half_y, bed_half_y),
                    bed_top + size * rng.uniform(0.4, 2.4),
                ),
                size=(
                    size * rng.uniform(0.9, 1.5),
                    size,
                    size * rng.uniform(0.45, 0.8),
                ),
                colour=_sack_colour(rng),
                label=CLASS_SACK,
                yaw=math.radians(rng.uniform(-180, 180)),
            )
        )

    for _ in range(int(rng.integers(*params.sacks_on_ground))):
        size = rng.uniform(*params.sack_size)
        objects.append(
            Box3D(
                centre=(rng.uniform(-5.0, 5.0), rng.uniform(-3.5, 3.5), size * 0.35),
                size=(
                    size * rng.uniform(0.9, 1.5),
                    size,
                    size * rng.uniform(0.45, 0.8),
                ),
                colour=_sack_colour(rng),
                label=CLASS_SACK,
                yaw=math.radians(rng.uniform(-180, 180)),
            )
        )

    # Workers and clutter are UNLABELLED on purpose: the detector must learn that a
    # person-shaped or crate-shaped blob is not a sack, and the only way it learns
    # that is from negative examples it is never rewarded for finding.
    for _ in range(int(rng.integers(*params.workers))):
        shade = int(rng.integers(20, 95))
        objects.append(
            Box3D(
                centre=(
                    rng.uniform(-4.5, 4.5),
                    rng.uniform(-3.0, 3.0),
                    rng.uniform(0.8, 0.95),
                ),
                size=(
                    rng.uniform(0.35, 0.55),
                    rng.uniform(0.25, 0.4),
                    rng.uniform(1.5, 1.9),
                ),
                colour=(
                    shade,
                    shade + int(rng.integers(0, 30)),
                    shade + int(rng.integers(0, 40)),
                ),
                label=-1,
                yaw=math.radians(rng.uniform(-180, 180)),
            )
        )
    for _ in range(int(rng.integers(*params.clutter))):
        shade = int(rng.integers(45, 190))
        objects.append(
            Box3D(
                centre=(
                    rng.uniform(-9.0, 9.0),
                    rng.uniform(-6.0, 7.0),
                    rng.uniform(0.1, 1.6),
                ),
                size=(
                    rng.uniform(0.3, 2.4),
                    rng.uniform(0.3, 2.4),
                    rng.uniform(0.2, 2.2),
                ),
                colour=(shade, shade, shade),
                label=-1,
                yaw=math.radians(rng.uniform(-180, 180)),
            )
        )
    return objects


def _draw_ground(image: np.ndarray, camera: Camera, rng: np.random.Generator) -> None:
    """A floor with perspective-correct markings, so the model sees real vanishing lines."""
    floor = int(rng.integers(55, 150))
    image[:] = (
        floor,
        floor + int(rng.integers(0, 14)),
        floor + int(rng.integers(0, 20)),
    )
    horizon = camera.project(np.array([[0.0, 400.0, 0.0]]))
    if not np.isnan(horizon).any():
        y = int(np.clip(horizon[0, 1], 0, camera.height - 1))
        wall = int(rng.integers(60, 190))
        cv2.rectangle(image, (0, 0), (camera.width, y), (wall, wall, wall), -1)
    for offset in np.arange(-10.0, 10.5, rng.uniform(1.0, 2.5)):
        line = camera.project(np.array([[offset, -8.0, 0.0], [offset, 12.0, 0.0]]))
        if np.isnan(line).any():
            continue
        shade = floor + int(rng.integers(10, 45))
        cv2.line(
            image,
            tuple(np.int32(line[0])),
            tuple(np.int32(line[1])),
            (shade, shade, shade),
            max(1, int(rng.integers(1, 3))),
            cv2.LINE_AA,
        )


def _fabric(shape: tuple[int, int], rng: np.random.Generator) -> np.ndarray:
    """Woven-sack texture: a coarse weave plus speckle, as a multiplier around 1.0."""
    h, w = shape
    small = rng.normal(1.0, 0.09, (max(2, h // 4), max(2, w // 4))).astype(np.float32)
    weave = cv2.resize(small, (w, h), interpolation=cv2.INTER_LINEAR)
    period = max(2, int(min(h, w) / rng.uniform(4.0, 12.0)))
    lines = np.ones((h, w), np.float32)
    lines[::period, :] *= rng.uniform(0.88, 0.97)
    lines[:, ::period] *= rng.uniform(0.9, 0.99)
    return np.clip(weave * lines, 0.6, 1.4)


def _shade_gradient(shape: tuple[int, int], rng: np.random.Generator) -> np.ndarray:
    """A soft light falloff so a filled shape reads as a rounded solid, not a decal."""
    h, w = shape
    ys, xs = np.mgrid[0:h, 0:w].astype(np.float32)
    cx, cy = w * rng.uniform(0.25, 0.75), h * rng.uniform(0.2, 0.6)
    radius = max(h, w) * rng.uniform(0.55, 1.2)
    distance = np.sqrt((xs - cx) ** 2 + (ys - cy) ** 2) / radius
    return np.clip(1.18 - 0.55 * distance, 0.42, 1.25)


def _paste(
    image: np.ndarray,
    hull: np.ndarray,
    colour: tuple[int, int, int],
    rng: np.random.Generator,
    *,
    soften: float,
) -> None:
    """Fill a convex hull with a textured, shaded, soft-edged solid."""
    x, y, w, h = cv2.boundingRect(hull)
    x0, y0 = max(0, x), max(0, y)
    x1, y1 = min(image.shape[1], x + w), min(image.shape[0], y + h)
    if x1 - x0 < 2 or y1 - y0 < 2:
        return
    local = hull - np.array([[x0, y0]])
    mask = np.zeros((y1 - y0, x1 - x0), np.uint8)
    cv2.fillConvexPoly(mask, np.int32(local), 255, cv2.LINE_AA)
    if soften > 0:
        blur = max(1, int(min(mask.shape) * soften) | 1)
        mask = cv2.GaussianBlur(mask, (blur, blur), 0)
    alpha = (mask.astype(np.float32) / 255.0)[:, :, None]
    body = np.empty((y1 - y0, x1 - x0, 3), np.float32)
    body[:] = colour
    modulation = (_fabric(mask.shape, rng) * _shade_gradient(mask.shape, rng))[
        :, :, None
    ]
    body = np.clip(body * modulation, 0, 255)
    region = image[y0:y1, x0:x1].astype(np.float32)
    image[y0:y1, x0:x1] = np.clip(region * (1 - alpha) + body * alpha, 0, 255).astype(
        np.uint8
    )


def _shadow(
    image: np.ndarray, camera: Camera, box: Box3D, rng: np.random.Generator
) -> None:
    """A blurred contact shadow. Without one, every object looks pasted on."""
    cx, cy, cz = box.centre
    sx, sy, sz = box.size
    # Cast on the surface the object RESTS on, not on z=0: a sack in a truck bed
    # shadowed onto the floor drew a dark rectangle across the truck's own body.
    base = max(0.01, cz - sz / 2)
    ground = np.array(
        [
            [cx - sx * 0.6, cy - sy * 0.6, base],
            [cx + sx * 0.6, cy - sy * 0.6, base],
            [cx + sx * 0.6, cy + sy * 0.6, base],
            [cx - sx * 0.6, cy + sy * 0.6, base],
        ]
    )
    points = camera.project(ground)
    if np.isnan(points).any():
        return
    hull = cv2.convexHull(np.float32(points))
    x, y, w, h = cv2.boundingRect(hull)
    if w < 3 or h < 3:
        return
    x0, y0 = max(0, x), max(0, y)
    x1, y1 = min(image.shape[1], x + w), min(image.shape[0], y + h)
    if x1 - x0 < 2 or y1 - y0 < 2:
        return
    mask = np.zeros((y1 - y0, x1 - x0), np.uint8)
    cv2.fillConvexPoly(mask, np.int32(hull - np.array([[x0, y0]])), 255, cv2.LINE_AA)
    blur = max(3, int(min(mask.shape) * 0.6) | 1)
    mask = cv2.GaussianBlur(mask, (blur, blur), 0)
    alpha = (mask.astype(np.float32) / 255.0 * rng.uniform(0.12, 0.34))[:, :, None]
    region = image[y0:y1, x0:x1].astype(np.float32)
    image[y0:y1, x0:x1] = np.clip(region * (1 - alpha), 0, 255).astype(np.uint8)


def _draw_box(
    image: np.ndarray, camera: Camera, box: Box3D, rng: np.random.Generator
) -> tuple[float, float, float, float] | None:
    corners = camera.project(box.corners())
    if np.isnan(corners).any():
        return None
    _shadow(image, camera, box, rng)
    if box.label == CLASS_SACK:
        # A sack is a soft bulging solid, so it is drawn as ONE rounded hull rather
        # than six flat faces. Cuboid facets with visible seams were the strongest
        # unrealistic cue in the first version, and a detector trained on them
        # learns to look for straight edges that no real sack has.
        hull = cv2.convexHull(np.float32(corners))
        _paste(image, hull, box.colour, rng, soften=0.16)
    else:
        for face, shade in zip(CUBOID_FACES, FACE_SHADE, strict=True):
            polygon = np.float32([corners[i] for i in face])
            colour = tuple(float(np.clip(c * shade, 0, 255)) for c in box.colour)
            _paste(image, cv2.convexHull(polygon), colour, rng, soften=0.02)
    x1, y1 = corners[:, 0].min(), corners[:, 1].min()
    x2, y2 = corners[:, 0].max(), corners[:, 1].max()
    return float(x1), float(y1), float(x2), float(y2)


def _photometry(
    image: np.ndarray, rng: np.random.Generator, params: SceneParams
) -> np.ndarray:
    out = image.astype(np.float32)
    if rng.random() < params.night_chance:
        out *= rng.uniform(0.16, 0.42)
        # A worklight pool: the bright patch a night shift actually works in.
        overlay = np.zeros_like(out)
        centre = (
            int(rng.uniform(0.2, 0.8) * out.shape[1]),
            int(rng.uniform(0.3, 0.9) * out.shape[0]),
        )
        cv2.circle(
            overlay,
            centre,
            int(rng.uniform(0.18, 0.5) * out.shape[1]),
            (255, 250, 235),
            -1,
        )
        overlay = cv2.GaussianBlur(overlay, (0, 0), out.shape[1] * 0.08)
        out = np.clip(out + overlay * rng.uniform(0.25, 0.7), 0, 255)
    out *= rng.uniform(*params.brightness)
    mean = out.mean()
    out = (out - mean) * rng.uniform(*params.contrast) + mean
    shift = rng.uniform(*params.colour_temp)
    out[:, :, 0] += shift  # blue
    out[:, :, 2] -= shift  # red
    if rng.random() < params.backlit_chance:
        gradient = np.linspace(
            rng.uniform(0.4, 0.9), rng.uniform(1.1, 2.0), out.shape[1]
        )
        if rng.random() < 0.5:
            gradient = gradient[::-1]
        out *= gradient[None, :, None]
    if rng.random() < params.haze_chance:
        haze = rng.uniform(0.08, 0.3)
        out = out * (1 - haze) + 235.0 * haze
    out = np.clip(out, 0, 255)
    if rng.random() < params.motion_blur_chance:
        length = int(rng.integers(3, 15))
        angle = rng.uniform(0, math.pi)
        kernel = np.zeros((length, length), np.float32)
        cv2.line(
            kernel,
            (
                int(length / 2 - math.cos(angle) * length / 2),
                int(length / 2 - math.sin(angle) * length / 2),
            ),
            (
                int(length / 2 + math.cos(angle) * length / 2),
                int(length / 2 + math.sin(angle) * length / 2),
            ),
            1.0,
            1,
        )
        total = kernel.sum()
        if total > 0:
            out = cv2.filter2D(out, -1, kernel / total)
    sigma = rng.uniform(*params.noise_sigma)
    if sigma > 0:
        out += rng.normal(0, sigma, out.shape)
    result = np.clip(out, 0, 255).astype(np.uint8)
    quality = int(rng.integers(*params.jpeg_quality))
    ok, encoded = cv2.imencode(".jpg", result, [int(cv2.IMWRITE_JPEG_QUALITY), quality])
    return cv2.imdecode(encoded, cv2.IMREAD_COLOR) if ok else result


MIN_BOX_PX = 8.0
MIN_VISIBLE_FRACTION = 0.45


def render(seed: int, params: SceneParams | None = None) -> RenderedScene:
    """Render one labelled scene. Deterministic for a given seed."""
    params = params or SceneParams()
    rng = np.random.default_rng(seed)
    camera = _random_camera(rng, params)
    image = np.zeros((params.height, params.width, 3), np.uint8)
    _draw_ground(image, camera, rng)

    objects = sorted(_build_objects(rng, params), key=lambda b: -b.depth_key)
    labels: list[tuple[int, float, float, float, float]] = []
    for box in objects:
        bounds = _draw_box(image, camera, box, rng)
        if bounds is None or box.label < 0:
            continue
        x1, y1, x2, y2 = bounds
        full_area = max(1.0, (x2 - x1) * (y2 - y1))
        cx1, cy1 = max(0.0, x1), max(0.0, y1)
        cx2, cy2 = min(float(params.width), x2), min(float(params.height), y2)
        if cx2 - cx1 < MIN_BOX_PX or cy2 - cy1 < MIN_BOX_PX:
            continue
        # A box mostly outside the frame is not a labelled example: the FSD's own
        # labelling guide skips heavily cut objects, and teaching the model to
        # find a sliver invites false positives at every frame edge.
        if ((cx2 - cx1) * (cy2 - cy1)) / full_area < MIN_VISIBLE_FRACTION:
            continue
        labels.append(
            (
                box.label,
                ((cx1 + cx2) / 2) / params.width,
                ((cy1 + cy2) / 2) / params.height,
                (cx2 - cx1) / params.width,
                (cy2 - cy1) / params.height,
            )
        )

    # Objects are drawn far-to-near, so a nearer sack genuinely occludes a further
    # one. The labels above are the boxes as drawn, which is what the detector
    # should learn: an amodal box for a hidden sack would teach it to hallucinate.
    return RenderedScene(image=_photometry(image, rng, params), labels=labels)
