"""Pinhole camera projection of 3-D world points to pixel coordinates.

p_cam = R p + t (R, t: the camera pose), then
u = fx * x_cam / z_cam + cx,  v = fy * y_cam / z_cam + cy.
Every point is in front of the camera (z_cam >= 1).
"""

from pathlib import Path

import numpy as np
import yaml

P = yaml.safe_load((Path(__file__).parent / "params.yaml").read_text())


def pose():
    a, b, c = np.radians(P["euler_degrees"])
    rx = np.array([[1, 0, 0], [0, np.cos(a), -np.sin(a)], [0, np.sin(a), np.cos(a)]])
    ry = np.array([[np.cos(b), 0, np.sin(b)], [0, 1, 0], [-np.sin(b), 0, np.cos(b)]])
    rz = np.array([[np.cos(c), -np.sin(c), 0], [np.sin(c), np.cos(c), 0], [0, 0, 1]])
    return rz @ ry @ rx, np.array(P["translation"], float)


def project(p):
    r, t = pose()
    cam = p @ r.T + t
    return np.column_stack([P["fx"] * cam[:, 0] / cam[:, 2] + P["cx"], P["fy"] * cam[:, 1] / cam[:, 2] + P["cy"]])


def generate(samples, rng):
    r, t = pose()
    # points inside the view frustum, 1.5 to 7.5 units in front of the camera
    cam = np.column_stack([rng.uniform(-0.6, 0.6, samples), rng.uniform(-0.45, 0.45, samples), np.ones(samples)])
    cam *= rng.uniform(1.5, 7.5, (samples, 1))
    p = (cam - t) @ r
    return dict(x=p, y=project(p), ready=np.arange(1, samples + 1))
