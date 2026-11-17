"""Experimental charts; raw exact observations remain authoritative."""
from __future__ import annotations
import hashlib
from pathlib import Path
from b01.data.schemas import Trajectory


def render_track(track: Trajectory, destination: Path) -> dict:
    """Render every observation; missing values disconnect scalar curves."""
    from PIL import Image, ImageDraw
    points = track.sorted_observations
    if not points:
        raise ValueError("empty trajectory")
    if destination.exists():
        raise FileExistsError(destination)
    image = Image.new("RGB", (640, 768), "white")
    draw = ImageDraw.Draw(image)
    draw.text((12, 8), f"{track.context.stage} track {track.identifier}", fill="black")
    draw.text((12, 25), f"UTC start: {track.source_start_time}", fill="black")
    draw.text((12, 42), "Observed samples; display coordinates are approximate", fill="black")
    panels = [
        ("Longitude (deg) / Latitude (deg)", [(p.longitude, p.latitude) for p in points]),
        ("Elapsed seconds / Altitude (m)", [(p.offset_seconds, p.altitude_m) for p in points]),
        ("Elapsed seconds / Speed (m/s)", [(p.offset_seconds, p.speed_mps) for p in points]),
    ]
    for index, (label, samples) in enumerate(panels):
        top = 85 + index * 225
        draw.text((12, top - 20), label, fill="black")
        valid = [(float(x), float(y)) for x, y in samples if y is not None]
        if not valid:
            draw.text((60, top + 50), "No observed values", fill="black")
            continue
        xmin, xmax = min(x for x, _ in valid), max(x for x, _ in valid)
        ymin, ymax = min(y for _, y in valid), max(y for _, y in valid)
        dx, dy = xmax - xmin or 1.0, ymax - ymin or 1.0
        draw.rectangle((90, top, 605, top + 155), outline="gray")
        draw.text((90, top + 160), f"{xmin:.6g}", fill="black")
        draw.text((520, top + 160), f"{xmax:.6g}", fill="black")
        draw.text((5, top), f"{ymax:.6g}", fill="black")
        draw.text((5, top + 140), f"{ymin:.6g}", fill="black")
        previous = None
        for x, y in samples:
            if y is None:
                previous = None
                continue
            xy = (90 + 515 * (float(x) - xmin) / dx,
                  top + 155 - 155 * (float(y) - ymin) / dy)
            if previous is not None:
                draw.line((previous, xy), fill="#2457a7", width=2)
            draw.ellipse((xy[0]-2, xy[1]-2, xy[0]+2, xy[1]+2), fill="#2457a7")
            previous = xy
    image.save(destination)
    return {"track_key": list(track.key), "source": track.source.path,
        "source_line": track.source.line, "observations": len(points),
        "image": destination.name,
        "image_sha256": hashlib.sha256(destination.read_bytes()).hexdigest(),
        "display_only": True, "missing_values_imputed": False,
        "same_time_observations_retained": True,
        "limitations": "Independent axis scales; display segments are not interpolation facts."}
