"""Small 3D vector, quaternion and 3 x 3 matrix helpers on plain tuples.

Vectors are ``(x, y, z)``, quaternions ``(x, y, z, w)`` (FreeCAD's order), matrices nine numbers
in row order. Everything returns new tuples; nothing here imports FreeCAD.
"""

from __future__ import annotations

import math
from typing import List, Sequence, Tuple

Vec = Tuple[float, float, float]
Quat = Tuple[float, float, float, float]
Mat = Tuple[float, float, float, float, float, float, float, float, float]

ZERO: Vec = (0.0, 0.0, 0.0)
IDENTITY_Q: Quat = (0.0, 0.0, 0.0, 1.0)
IDENTITY_M: Mat = (1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0)


def add(a: Sequence[float], b: Sequence[float]) -> Vec:
    return (a[0] + b[0], a[1] + b[1], a[2] + b[2])


def sub(a: Sequence[float], b: Sequence[float]) -> Vec:
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def scale(a: Sequence[float], s: float) -> Vec:
    return (a[0] * s, a[1] * s, a[2] * s)


def dot(a: Sequence[float], b: Sequence[float]) -> float:
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def cross(a: Sequence[float], b: Sequence[float]) -> Vec:
    return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0])


def norm(a: Sequence[float]) -> float:
    return math.sqrt(a[0] * a[0] + a[1] * a[1] + a[2] * a[2])


def unit(a: Sequence[float]) -> Vec:
    """``a`` scaled to length 1 ((0, 0, 0) stays as it is)."""
    n = math.sqrt(a[0] * a[0] + a[1] * a[1] + a[2] * a[2])
    if n < 1e-300:
        return ZERO
    return (a[0] / n, a[1] / n, a[2] / n)


def perpendicular(a: Sequence[float]) -> Tuple[Vec, Vec]:
    """Two unit vectors that make a right-handed frame (u, v, a) with the unit vector ``a``."""
    ref = (1.0, 0.0, 0.0) if abs(a[0]) < 0.9 else (0.0, 1.0, 0.0)
    u = unit(cross(ref, a))
    return u, cross(a, u)


# ----------------------------------------------------------------------
# quaternions
# ----------------------------------------------------------------------

def q_mul(a: Sequence[float], b: Sequence[float]) -> Quat:
    """The rotation ``b`` followed by ``a``."""
    ax, ay, az, aw = a
    bx, by, bz, bw = b
    return (aw * bx + ax * bw + ay * bz - az * by,
            aw * by - ax * bz + ay * bw + az * bx,
            aw * bz + ax * by - ay * bx + az * bw,
            aw * bw - ax * bx - ay * by - az * bz)


def q_conj(q: Sequence[float]) -> Quat:
    return (-q[0], -q[1], -q[2], q[3])


def q_normalize(q: Sequence[float]) -> Quat:
    n = math.sqrt(q[0] * q[0] + q[1] * q[1] + q[2] * q[2] + q[3] * q[3])
    if n < 1e-300:
        return IDENTITY_Q
    return (q[0] / n, q[1] / n, q[2] / n, q[3] / n)


def q_rotate(q: Sequence[float], v: Sequence[float]) -> Vec:
    return m_vec(q_matrix(q), v)


def q_matrix(q: Sequence[float]) -> Mat:
    x, y, z, w = q
    xx, yy, zz = x * x, y * y, z * z
    xy, xz, yz = x * y, x * z, y * z
    wx, wy, wz = w * x, w * y, w * z
    return (1.0 - 2.0 * (yy + zz), 2.0 * (xy - wz), 2.0 * (xz + wy),
            2.0 * (xy + wz), 1.0 - 2.0 * (xx + zz), 2.0 * (yz - wx),
            2.0 * (xz - wy), 2.0 * (yz + wx), 1.0 - 2.0 * (xx + yy))


def q_from_rotvec(r: Sequence[float]) -> Quat:
    """The rotation about ``r`` by its length (radians)."""
    a = math.sqrt(r[0] * r[0] + r[1] * r[1] + r[2] * r[2])
    if a < 1e-9:
        return q_normalize((0.5 * r[0], 0.5 * r[1], 0.5 * r[2], 1.0))
    s = math.sin(0.5 * a) / a
    return (r[0] * s, r[1] * s, r[2] * s, math.cos(0.5 * a))


def q_rotvec(q: Sequence[float]) -> Vec:
    """The rotation vector (axis times angle, the angle within -pi..pi) of a unit quaternion."""
    x, y, z, w = q
    if w < 0.0:
        x, y, z, w = -x, -y, -z, -w
    s = math.sqrt(x * x + y * y + z * z)
    if s < 1e-9:
        return (2.0 * x, 2.0 * y, 2.0 * z)
    k = 2.0 * math.atan2(s, w) / s
    return (x * k, y * k, z * k)


def q_from_axes(x: Sequence[float], y: Sequence[float], z: Sequence[float]) -> Quat:
    """The rotation whose matrix has the orthonormal ``x``, ``y`` and ``z`` as columns."""
    m00, m10, m20 = x
    m01, m11, m21 = y
    m02, m12, m22 = z
    tr = m00 + m11 + m22
    if tr > 0.0:
        s = math.sqrt(tr + 1.0) * 2.0
        q = ((m21 - m12) / s, (m02 - m20) / s, (m10 - m01) / s, 0.25 * s)
    elif m00 > m11 and m00 > m22:
        s = math.sqrt(1.0 + m00 - m11 - m22) * 2.0
        q = (0.25 * s, (m01 + m10) / s, (m02 + m20) / s, (m21 - m12) / s)
    elif m11 > m22:
        s = math.sqrt(1.0 + m11 - m00 - m22) * 2.0
        q = ((m01 + m10) / s, 0.25 * s, (m12 + m21) / s, (m02 - m20) / s)
    else:
        s = math.sqrt(1.0 + m22 - m00 - m11) * 2.0
        q = ((m02 + m20) / s, (m12 + m21) / s, 0.25 * s, (m10 - m01) / s)
    return q_normalize(q)


# ----------------------------------------------------------------------
# 3 x 3 matrices
# ----------------------------------------------------------------------

def m_vec(m: Sequence[float], v: Sequence[float]) -> Vec:
    x, y, z = v
    return (m[0] * x + m[1] * y + m[2] * z, m[3] * x + m[4] * y + m[5] * z, m[6] * x + m[7] * y + m[8] * z)


def mt_vec(m: Sequence[float], v: Sequence[float]) -> Vec:
    """The transpose of ``m`` times ``v``."""
    x, y, z = v
    return (m[0] * x + m[3] * y + m[6] * z, m[1] * x + m[4] * y + m[7] * z, m[2] * x + m[5] * y + m[8] * z)


def m_mul(a: Sequence[float], b: Sequence[float]) -> Mat:
    return (a[0] * b[0] + a[1] * b[3] + a[2] * b[6], a[0] * b[1] + a[1] * b[4] + a[2] * b[7],
            a[0] * b[2] + a[1] * b[5] + a[2] * b[8],
            a[3] * b[0] + a[4] * b[3] + a[5] * b[6], a[3] * b[1] + a[4] * b[4] + a[5] * b[7],
            a[3] * b[2] + a[4] * b[5] + a[5] * b[8],
            a[6] * b[0] + a[7] * b[3] + a[8] * b[6], a[6] * b[1] + a[7] * b[4] + a[8] * b[7],
            a[6] * b[2] + a[7] * b[5] + a[8] * b[8])


def m_transpose(m: Sequence[float]) -> Mat:
    return (m[0], m[3], m[6], m[1], m[4], m[7], m[2], m[5], m[8])


def m_add(a: Sequence[float], b: Sequence[float]) -> Mat:
    return tuple(x + y for x, y in zip(a, b))  # type: ignore[return-value]


def m_inverse(m: Sequence[float]) -> Mat:
    """The inverse of a 3 x 3 matrix (ValueError if it has none)."""
    a, b, c, d, e, f, g, h, i = m
    co0, co1, co2 = e * i - f * h, f * g - d * i, d * h - e * g
    det = a * co0 + b * co1 + c * co2
    size = max(abs(x) for x in m)
    if abs(det) <= 1e-14 * size ** 3 or det != det:
        raise ValueError("singular matrix")
    k = 1.0 / det
    return (co0 * k, (c * h - b * i) * k, (b * f - c * e) * k,
            co1 * k, (a * i - c * g) * k, (c * d - a * f) * k,
            co2 * k, (b * g - a * h) * k, (a * e - b * d) * k)


def rotate_inertia(r: Sequence[float], m: Sequence[float]) -> Mat:
    """R M R^T: a tensor given in a body's axes, in the axes the rotation matrix ``r`` turns them to."""
    return m_mul(m_mul(r, m), m_transpose(r))


def from_rows(rows: Sequence[Sequence[float]]) -> Mat:
    return tuple(float(rows[i][j]) for i in range(3) for j in range(3))  # type: ignore[return-value]


def to_rows(m: Sequence[float]) -> List[List[float]]:
    return [[m[3 * i + j] for j in range(3)] for i in range(3)]


def solve2(a: float, b: float, c: float, d: float, x: float, y: float) -> Tuple[float, float]:
    """The solution of [[a, b], [c, d]] s = (x, y); (0, 0) if the matrix is singular."""
    det = a * d - b * c
    if abs(det) <= 1e-14 * max(abs(a), abs(b), abs(c), abs(d), 1e-300) ** 2:
        return 0.0, 0.0
    return (d * x - b * y) / det, (a * y - c * x) / det
